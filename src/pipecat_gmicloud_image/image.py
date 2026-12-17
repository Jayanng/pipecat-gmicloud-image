#
# Copyright (c) 2026, Jayanng
#
# SPDX-License-Identifier: BSD-2-Clause
#

"""GMI Cloud image generation service implementations.

This module provides a Pipecat image generation integration for GMI
Cloud's request-queue API (https://console.gmicloud.ai). GMI Cloud
hosts image models behind a single queue endpoint, and this service
submits a prompt, polls queued requests until they succeed, and
yields each generated image as a Pipecat frame.

Live checks on 2026-11-27 found five working text-to-image models.
``seedream-5.0-pro`` and ``gpt-image-2-generate`` returned media URLs
synchronously, while the Gemini image models returned base64 image
data inline synchronously. Queued polling is covered by unit tests;
no queued model completed live in that check. MODELS.md records the
full 40-model check, including queued, input-image, and failed
models.
"""

import asyncio
import base64
import binascii
import copy
import io
import math
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

import aiohttp
from loguru import logger
from PIL import Image, UnidentifiedImageError
from pipecat.frames.frames import ErrorFrame, Frame, URLImageRawFrame
from pipecat.services.image_service import ImageGenService
from pipecat.services.settings import ImageGenSettings
from pipecat.utils.types import NOT_GIVEN, NotGiven

DEFAULT_URL = "https://console.gmicloud.ai"
QUEUE_PATH = "/api/v1/ie/requestqueue/apikey/requests"

# Default model: verified live 2026-11-27, synchronous success with a
# media URL. Docs list price $0.085 per image.
DEFAULT_MODEL = "seedream-5.0-pro"

# Payload defaults proven against the live API for the default model.
DEFAULT_SIZE = "2560x1440"
DEFAULT_OUTPUT_FORMAT = "png"

# Generated images are downloaded from provider media hosts. Cap the
# download so a wrong or hostile URL cannot exhaust memory. The
# verified demo image is about 6 MB; 25 MiB leaves ample headroom.
MAX_IMAGE_BYTES = 25 * 1024 * 1024
_DOWNLOAD_CHUNK_BYTES = 64 * 1024
_TERMINAL_POLL_HTTP_STATUSES = frozenset({401, 403, 404})


@dataclass
class GmicloudImageGenSettings(ImageGenSettings):
    """Settings for :class:`GmicloudImageGenService`.

    Parameters:
        size: Output size. The default model accepts a ``WxH`` size
            (default ``2560x1440``) or a ``2K`` / ``3K`` preset.
            Other models use their own size values; pass them through
            ``extra_payload`` when they differ.
        output_format: Output image format for the default model
            (``png`` or ``jpeg``). Other models may ignore it.
        max_images: Number of images to request from the default
            model. Every image the API returns is yielded as its own
            frame. Default 1.
        watermark: Whether the model adds an "AI Generated"
            watermark. Default False.
        extra_payload: Provider-specific payload fields merged into
            the request (for example a model-specific
            ``aspect_ratio`` or ``negative_prompt``). The mapping is
            copied, so later mutation by the caller does not change
            requests already configured.
    """

    size: str | NotGiven = field(default_factory=lambda: NOT_GIVEN)
    output_format: str | NotGiven = field(default_factory=lambda: NOT_GIVEN)
    max_images: int | NotGiven = field(default_factory=lambda: NOT_GIVEN)
    watermark: bool | NotGiven = field(default_factory=lambda: NOT_GIVEN)
    extra_payload: dict[str, Any] | NotGiven = field(default_factory=lambda: NOT_GIVEN)


class GmicloudImageGenService(ImageGenService):
    """GMI Cloud image generation service.

    Generates images through GMI Cloud's request-queue API
    (``POST /api/v1/ie/requestqueue/apikey/requests``), polling
    ``GET /api/v1/ie/requestqueue/apikey/requests/{request_id}``
    until a queued request succeeds, then yielding every returned
    image as a ``URLImageRawFrame`` (with ``url=None`` when the model
    returns base64 image data inline). An image is accepted only
    when the request status is ``success``.

    Example::

        image = GmicloudImageGenService(
            api_key=os.getenv("GMI_CLOUD_API_KEY"),
            aiohttp_session=session,
            settings=GmicloudImageGenService.Settings(
                model="seedream-5.0-pro",
            ),
        )

    """

    Settings = GmicloudImageGenSettings

    def __init__(
        self,
        *,
        api_key: str,
        aiohttp_session: aiohttp.ClientSession,
        url: str = DEFAULT_URL,
        poll_interval_secs: float = 10.0,
        poll_attempts: int = 60,
        settings: Settings | None = None,
        **kwargs,
    ):
        """Initialize the GMI Cloud image generation service.

        Args:
            api_key: GMI Cloud API key for authentication. Must be a
                non-empty string.
            aiohttp_session: Shared aiohttp session for HTTP requests.
            url: Base URL for the GMI Cloud console API. Must use
                HTTP or HTTPS.
            poll_interval_secs: Seconds between status polls for
                queued generations. Must be finite and at least 0.
                Defaults to 10.0. Queued models have been observed
                sitting in queue for over 3 minutes, so the default
                allows about 10 minutes.
            poll_attempts: Maximum status polls before giving up.
                Must be an integer of at least 0. Defaults to 60
                (about 10 minutes).
            settings: Runtime-updatable settings.
            **kwargs: Additional arguments passed to the parent
                ImageGenService.

        Raises:
            ValueError: If ``api_key``, ``url``,
                ``poll_interval_secs``, ``poll_attempts``, or a
                numeric setting is invalid.
            TypeError: If ``aiohttp_session`` is None or
                ``extra_payload`` is not a mapping.
        """
        if not isinstance(api_key, str) or not api_key.strip():
            raise ValueError("api_key must be a non-empty string")
        if aiohttp_session is None:
            raise TypeError("aiohttp_session is required")
        if not isinstance(url, str) or urlparse(url).scheme not in ("http", "https"):
            raise ValueError("url must be an HTTP or HTTPS URL")
        if (
            isinstance(poll_interval_secs, bool)
            or not isinstance(poll_interval_secs, (int, float))
            or not math.isfinite(poll_interval_secs)
            or poll_interval_secs < 0
        ):
            raise ValueError("poll_interval_secs must be finite and at least 0")
        if (
            isinstance(poll_attempts, bool)
            or not isinstance(poll_attempts, int)
            or poll_attempts < 0
        ):
            raise ValueError("poll_attempts must be an integer of at least 0")

        default_settings = self.Settings(
            model=DEFAULT_MODEL,
            size=DEFAULT_SIZE,
            output_format=DEFAULT_OUTPUT_FORMAT,
            max_images=1,
            watermark=False,
            extra_payload={},
        )

        if settings is not None:
            default_settings.apply_update(settings)

        max_images = default_settings.max_images
        if (
            max_images is not NOT_GIVEN
            and max_images is not None
            and (
                isinstance(max_images, bool)
                or not isinstance(max_images, int)
                or max_images < 1
            )
        ):
            raise ValueError("max_images must be a positive integer")

        extra_payload = default_settings.extra_payload
        if extra_payload is NOT_GIVEN or extra_payload is None:
            default_settings.extra_payload = {}
        elif not isinstance(extra_payload, dict):
            raise TypeError("extra_payload must be a dict")
        else:
            default_settings.extra_payload = copy.deepcopy(extra_payload)

        super().__init__(settings=default_settings, **kwargs)

        self._api_key = api_key
        self._session = aiohttp_session
        self._base_url = url.rstrip("/")
        self._poll_interval_secs = float(poll_interval_secs)
        self._poll_attempts = poll_attempts

    def can_generate_metrics(self) -> bool:
        """Return True, as this service can generate processing metrics."""
        return True

    def _build_payload(self, prompt: str) -> dict[str, Any]:
        """Build the request payload for the configured model.

        Seedream-specific defaults are sent only for the default model.
        Other models receive the prompt plus any fields the caller set
        explicitly through ``extra_payload``, so switching models does
        not leak one model's parameters into another model's request.
        The returned mapping is a fresh copy on every call.
        """
        payload: dict[str, Any] = {}
        extra = self._settings.extra_payload
        if isinstance(extra, dict):
            payload.update(copy.deepcopy(extra))
        if self._settings.model == DEFAULT_MODEL:
            defaults = {
                "size": self._settings.size,
                "output_format": self._settings.output_format,
                "max_images": self._settings.max_images,
                "watermark": self._settings.watermark,
            }
            for key, value in defaults.items():
                if key not in payload and value is not NOT_GIVEN and value is not None:
                    payload[key] = value
        payload["prompt"] = prompt
        return payload

    @staticmethod
    def _outcome(data: Any) -> dict[str, Any]:
        if not isinstance(data, dict):
            return {}
        outcome = data.get("outcome")
        return outcome if isinstance(outcome, dict) else {}

    @classmethod
    def _extract_media_urls(cls, data: Any) -> list[str]:
        """Extract every valid image URL from a queue response outcome."""
        media_urls = cls._outcome(data).get("media_urls")
        if not isinstance(media_urls, list):
            return []
        urls: list[str] = []
        for item in media_urls:
            candidate: Any = None
            if isinstance(item, dict):
                candidate = item.get("url")
            elif isinstance(item, str):
                candidate = item
            if isinstance(candidate, str) and candidate.strip():
                urls.append(candidate.strip())
        return urls

    @classmethod
    def _extract_media_url(cls, data: Any) -> str | None:
        """Extract the first image URL from a queue response outcome."""
        urls = cls._extract_media_urls(data)
        return urls[0] if urls else None

    @staticmethod
    def _is_valid_image(encoded: bytes) -> bool:
        if not encoded or len(encoded) > MAX_IMAGE_BYTES:
            return False
        try:
            with Image.open(io.BytesIO(encoded)) as image:
                image.verify()
        except (UnidentifiedImageError, OSError, ValueError):
            return False
        return True

    @classmethod
    def _extract_inline_images(cls, data: Any) -> list[bytes]:
        """Extract every valid base64 image from a Gemini-style outcome.

        Gemini image models return
        ``outcome.candidates[].content.parts[].inlineData.data``.
        Malformed candidates, parts, base64, and non-image payloads
        are skipped so a later valid part can still be used.
        """
        candidates = cls._outcome(data).get("candidates")
        if not isinstance(candidates, list):
            return []
        images: list[bytes] = []
        for candidate in candidates:
            if not isinstance(candidate, dict):
                continue
            content = candidate.get("content")
            if not isinstance(content, dict):
                continue
            parts = content.get("parts")
            if not isinstance(parts, list):
                continue
            for part in parts:
                if not isinstance(part, dict):
                    continue
                inline = part.get("inlineData")
                if not isinstance(inline, dict):
                    continue
                encoded = inline.get("data")
                if not isinstance(encoded, str) or not encoded.strip():
                    continue
                try:
                    decoded = base64.b64decode(encoded.strip(), validate=True)
                except (binascii.Error, ValueError):
                    continue
                if cls._is_valid_image(decoded):
                    images.append(decoded)
        return images

    @classmethod
    def _extract_inline_image(cls, data: Any) -> bytes | None:
        """Extract the first valid base64 image from an outcome."""
        images = cls._extract_inline_images(data)
        return images[0] if images else None

    async def _resolve_result(
        self, data: Any
    ) -> tuple[dict[str, Any], list[str], list[bytes], str | None]:
        """Resolve a response that may be synchronous or queued.

        Returns the final response dict, image URLs, inline image
        bytes, and a polling error message when polling itself
        failed. Images are returned only for ``status == "success"``.
        A successful response with no image is terminal. Polling
        HTTP errors keep the last status and body for the final
        error; 401, 403, and 404 stop polling at once because
        retrying cannot fix credentials, permission, or a missing
        request.
        """
        if not isinstance(data, dict):
            return {}, [], [], "GMI Cloud API returned a non-object response"

        poll_error: str | None = None
        last_poll_http: tuple[int, str] | None = None

        while data.get("status") != "success":
            status = data.get("status")
            if status == "failed":
                break
            request_id = data.get("request_id")
            if not request_id or self._poll_attempts == 0:
                break

            terminal = False
            for _ in range(self._poll_attempts):
                await asyncio.sleep(self._poll_interval_secs)
                async with self._session.get(
                    f"{self._base_url}{QUEUE_PATH}/{request_id}",
                    headers={"Authorization": f"Bearer {self._api_key}"},
                ) as response:
                    if response.status != 200:
                        body = await response.text()
                        last_poll_http = (response.status, body)
                        if response.status in _TERMINAL_POLL_HTTP_STATUSES:
                            terminal = True
                            break
                        continue
                    polled = await response.json()
                if not isinstance(polled, dict):
                    last_poll_http = (200, "non-object JSON response")
                    continue
                data = polled
                if data.get("status") in ("success", "failed"):
                    break
            else:
                # Poll budget spent without a terminal status.
                if last_poll_http is not None:
                    poll_error = (
                        "GMI Cloud image generation polling failed: "
                        f"last HTTP {last_poll_http[0]} - {last_poll_http[1]}, "
                        f"request_id={request_id!r}"
                    )
                break

            if terminal:
                assert last_poll_http is not None
                poll_error = (
                    "GMI Cloud image generation polling failed: "
                    f"HTTP {last_poll_http[0]} - {last_poll_http[1]}, "
                    f"request_id={request_id!r}"
                )
                break
            if data.get("status") in ("success", "failed"):
                break
            # A polled response without a terminal status and without
            # a request id cannot be polled further.
            if not data.get("request_id"):
                break
            # Otherwise the outer loop re-checks with the fresh data.
            # Guard against an unbounded loop when poll_attempts is
            # spent: the for/else above already breaks in that case,
            # so reaching here means a terminal status was seen.
            break

        if poll_error is not None:
            return data, [], [], poll_error
        if data.get("status") != "success":
            if last_poll_http is not None and data.get("status") in (
                "queued",
                "processing",
                None,
            ):
                poll_error = (
                    "GMI Cloud image generation polling failed: "
                    f"last HTTP {last_poll_http[0]} - {last_poll_http[1]}, "
                    f"request_id={data.get('request_id')!r}"
                )
                return data, [], [], poll_error
            return data, [], [], None

        urls = self._extract_media_urls(data)
        inline_images = [] if urls else self._extract_inline_images(data)
        return data, urls, inline_images, None

    @staticmethod
    def _decode_image(encoded: bytes) -> tuple[bytes, tuple[int, int], str]:
        """Decode image bytes with PIL, returning raw bytes, size, mode.

        Palette images with transparency, and any image with an
        alpha band, decode to RGBA so transparency is preserved.
        """
        if len(encoded) > MAX_IMAGE_BYTES:
            raise ValueError(f"image exceeds the {MAX_IMAGE_BYTES}-byte download limit")
        buffer = io.BytesIO(encoded)
        with Image.open(buffer) as opened:
            opened.load()
            has_alpha = (
                "A" in opened.getbands()
                or opened.mode in ("LA", "PA")
                or (opened.mode == "P" and "transparency" in opened.info)
            )
            image = opened.convert("RGBA" if has_alpha else "RGB")
            return (image.tobytes(), image.size, image.mode)

    async def _download_image(self, image_url: str) -> bytes:
        """Download one generated image with scheme, type, size guards.

        The API key is never sent to the media host.
        """
        parsed = urlparse(image_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError(f"refusing non-HTTP image URL: {image_url!r}")

        async with self._session.get(image_url) as response:
            if response.status != 200:
                error_text = await response.text()
                raise ValueError(
                    "GMI Cloud image download error: "
                    f"HTTP {response.status} - {error_text}"
                )
            content_type = (
                response.headers.get("Content-Type", "").split(";")[0].strip().lower()
            )
            if content_type and not (
                content_type.startswith("image/")
                or content_type == "application/octet-stream"
            ):
                raise ValueError(
                    "GMI Cloud image download error: "
                    f"unexpected Content-Type {content_type!r}"
                )
            content_length = response.headers.get("Content-Length")
            if content_length is not None:
                try:
                    declared = int(content_length)
                except ValueError:
                    declared = None
                if declared is not None and declared > MAX_IMAGE_BYTES:
                    raise ValueError(
                        "GMI Cloud image download error: "
                        f"declared size {declared} exceeds the "
                        f"{MAX_IMAGE_BYTES}-byte limit"
                    )
            chunks: list[bytes] = []
            total = 0
            async for chunk in response.content.iter_chunked(_DOWNLOAD_CHUNK_BYTES):
                total += len(chunk)
                if total > MAX_IMAGE_BYTES:
                    raise ValueError(
                        "GMI Cloud image download error: "
                        f"image exceeds the {MAX_IMAGE_BYTES}-byte limit"
                    )
                chunks.append(chunk)
            return b"".join(chunks)

    async def run_image_gen(self, prompt: str) -> AsyncGenerator[Frame, None]:
        """Generate images from a text prompt using GMI Cloud.

        Args:
            prompt: The text prompt to generate images from.

        Yields:
            URLImageRawFrame: One frame per returned image, with its
                source URL (``url`` is None when the model returns
                the image inline as base64).
            ErrorFrame: If image generation fails. Exactly one error
                frame is yielded for a failure.
        """
        url = f"{self._base_url}{QUEUE_PATH}"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        body = {"model": self._settings.model, "payload": self._build_payload(prompt)}

        logger.debug(f"Generating image from prompt: {prompt!r}")

        try:
            async with self._session.post(url, json=body, headers=headers) as response:
                if response.status != 200:
                    error_text = await response.text()
                    yield ErrorFrame(
                        error=(
                            f"GMI Cloud API error: HTTP {response.status} "
                            f"- {error_text}"
                        )
                    )
                    return
                data = await response.json()

            data, image_urls, inline_images, poll_error = await self._resolve_result(
                data
            )

            if poll_error is not None:
                yield ErrorFrame(error=poll_error)
                return

            if data.get("status") != "success":
                if data.get("status") in ("queued", "processing"):
                    message = (
                        "GMI Cloud image generation timed out while polling: "
                        f"status={data.get('status')!r}, "
                        f"request_id={data.get('request_id')!r}"
                    )
                else:
                    message = (
                        "GMI Cloud image generation failed: "
                        f"status={data.get('status')!r}, "
                        f"request_id={data.get('request_id')!r}"
                    )
                yield ErrorFrame(error=message)
                return

            if not image_urls and not inline_images:
                yield ErrorFrame(
                    error=(
                        "GMI Cloud image generation succeeded without an "
                        f"image: request_id={data.get('request_id')!r}"
                    )
                )
                return

            for inline in inline_images:
                image_bytes, size, mode = await asyncio.to_thread(
                    self._decode_image, inline
                )
                yield URLImageRawFrame(
                    url=None, image=image_bytes, size=size, format=mode
                )

            for image_url in image_urls:
                encoded_image = await self._download_image(image_url)
                image_bytes, size, mode = await asyncio.to_thread(
                    self._decode_image, encoded_image
                )
                yield URLImageRawFrame(
                    url=image_url, image=image_bytes, size=size, format=mode
                )
        except Exception as e:  # noqa: BLE001 - service boundary yields ErrorFrame
            yield ErrorFrame(error=f"GMI Cloud image generation error: {e}")


# Short aliases kept for convenience.
GmicloudImageService = GmicloudImageGenService
GmicloudImageSettings = GmicloudImageGenSettings
