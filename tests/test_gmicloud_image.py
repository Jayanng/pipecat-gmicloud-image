#
# Copyright (c) 2026, Jayanng
#
# SPDX-License-Identifier: BSD-2-Clause
#

"""Unit tests for GmicloudImageGenService (no live API calls)."""

import base64
import io

import pytest
from PIL import Image
from pipecat.frames.frames import ErrorFrame, URLImageRawFrame

from pipecat_gmicloud_image import GmicloudImageGenService


def _png_bytes(width=4, height=3, color=(10, 20, 30)):
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buffer, format="PNG")
    return buffer.getvalue()


class _FakeResponse:
    def __init__(
        self,
        status=200,
        json_data=None,
        body=b"",
        content_type="image/png",
        headers=None,
    ):
        self.status = status
        self._json = json_data
        self._body = body
        self.headers = {"Content-Type": content_type}
        if headers:
            self.headers.update(headers)
        self.content = self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def json(self):
        return self._json

    async def text(self):
        return self._body.decode(errors="replace")

    async def read(self):
        return self._body

    async def iter_chunked(self, size):
        for start in range(0, len(self._body), size):
            yield self._body[start : start + size]


class _FakeSession:
    """Fake aiohttp stand-in: post/get return canned responses in order."""

    def __init__(self, responses):
        self._responses = list(responses)
        self.requests = []

    def post(self, url, json=None, headers=None):
        self.requests.append(("POST", url, json))
        return self._responses.pop(0)

    def get(self, url, headers=None):
        self.requests.append(("GET", url, None))
        return self._responses.pop(0)


def _service(session, **overrides):
    settings = overrides.pop("settings", None)
    if "model" in overrides:
        settings = GmicloudImageGenService.Settings(model=overrides.pop("model"))
    service = GmicloudImageGenService(
        api_key="test-key",
        aiohttp_session=session,
        poll_interval_secs=0,
        settings=settings,
        **overrides,
    )
    return service


async def _run(service, prompt="a red sailboat"):
    frames = []
    async for frame in service.run_image_gen(prompt):
        frames.append(frame)
    return frames


def test_default_model_and_payload():
    service = _service(_FakeSession([]))
    assert service._settings.model == "seedream-5.0-pro"
    payload = service._build_payload("a red sailboat")
    assert payload["prompt"] == "a red sailboat"
    assert payload["size"] == "2560x1440"
    assert payload["output_format"] == "png"
    assert payload["max_images"] == 1
    assert payload["watermark"] is False


def test_extra_payload_passthrough():
    service = _service(
        _FakeSession([]),
        settings=GmicloudImageGenService.Settings(
            extra_payload={"aspect_ratio": "16:9"},
        ),
    )
    assert service._build_payload("x")["aspect_ratio"] == "16:9"


def test_extract_media_url():
    data = {
        "outcome": {"media_urls": [{"id": "0", "url": "https://example.com/a.png"}]}
    }
    assert (
        GmicloudImageGenService._extract_media_url(data) == "https://example.com/a.png"
    )
    assert GmicloudImageGenService._extract_media_url({"outcome": {}}) is None
    assert GmicloudImageGenService._extract_media_url({}) is None


def test_extract_inline_image():
    encoded = base64.b64encode(_png_bytes()).decode()
    data = {
        "outcome": {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"inlineData": {"mimeType": "image/png", "data": encoded}}
                        ]
                    }
                }
            ]
        }
    }
    raw = GmicloudImageGenService._extract_inline_image(data)
    assert raw == _png_bytes()
    assert GmicloudImageGenService._extract_inline_image({"outcome": {}}) is None


@pytest.mark.asyncio
async def test_sync_media_url_yields_url_frame():
    png = _png_bytes(4, 3)
    session = _FakeSession(
        [
            _FakeResponse(
                200,
                {
                    "request_id": "r1",
                    "status": "success",
                    "outcome": {"media_urls": [{"url": "https://example.com/a.png"}]},
                },
            ),
            _FakeResponse(200, body=png),
        ]
    )
    service = _service(session)
    frames = await _run(service)
    assert len(frames) == 1
    frame = frames[0]
    assert isinstance(frame, URLImageRawFrame)
    assert frame.url == "https://example.com/a.png"
    assert frame.size == (4, 3)
    assert frame.format == "RGB"
    assert len(frame.image) == 4 * 3 * 3


@pytest.mark.asyncio
async def test_inline_base64_yields_image_frame():
    encoded = base64.b64encode(_png_bytes(2, 2)).decode()
    session = _FakeSession(
        [
            _FakeResponse(
                200,
                {
                    "request_id": "r2",
                    "status": "success",
                    "outcome": {
                        "candidates": [
                            {
                                "content": {
                                    "parts": [
                                        {
                                            "inlineData": {
                                                "mimeType": "image/png",
                                                "data": encoded,
                                            }
                                        }
                                    ]
                                }
                            }
                        ]
                    },
                },
            )
        ]
    )
    service = _service(session)
    frames = await _run(service)
    assert len(frames) == 1
    assert isinstance(frames[0], URLImageRawFrame)
    assert frames[0].url is None
    assert frames[0].size == (2, 2)


@pytest.mark.asyncio
async def test_queued_resolves_by_polling():
    png = _png_bytes(4, 3)
    session = _FakeSession(
        [
            _FakeResponse(200, {"request_id": "r3", "status": "queued"}),
            _FakeResponse(200, {"request_id": "r3", "status": "processing"}),
            _FakeResponse(
                200,
                {
                    "request_id": "r3",
                    "status": "success",
                    "outcome": {"media_urls": [{"url": "https://example.com/b.png"}]},
                },
            ),
            _FakeResponse(200, body=png),
        ]
    )
    service = _service(session)
    frames = await _run(service)
    assert len(frames) == 1
    assert isinstance(frames[0], URLImageRawFrame)
    assert frames[0].url == "https://example.com/b.png"


@pytest.mark.asyncio
async def test_http_error_yields_error_frame():
    session = _FakeSession(
        [_FakeResponse(500, body=b"Backend error (400). Please try again.")]
    )
    service = _service(session)
    frames = await _run(service)
    assert len(frames) == 1
    assert isinstance(frames[0], ErrorFrame)
    assert "500" in frames[0].error


@pytest.mark.asyncio
async def test_failed_status_yields_error_frame():
    session = _FakeSession(
        [_FakeResponse(200, {"request_id": "r4", "status": "failed"})]
    )
    service = _service(session)
    frames = await _run(service)
    assert len(frames) == 1
    assert isinstance(frames[0], ErrorFrame)
    assert "failed" in frames[0].error


def test_non_default_model_payload_has_no_seedream_defaults():
    service = _service(_FakeSession([]), model="gemini-2.5-flash-image")
    assert service._build_payload("a red sailboat") == {"prompt": "a red sailboat"}


def test_extra_payload_cannot_override_prompt():
    service = _service(
        _FakeSession([]),
        settings=GmicloudImageGenService.Settings(
            extra_payload={"prompt": "wrong", "aspect_ratio": "16:9"}
        ),
    )
    payload = service._build_payload("right")
    assert payload["prompt"] == "right"
    assert payload["aspect_ratio"] == "16:9"


@pytest.mark.asyncio
async def test_queued_timeout_yields_error_frame():
    session = _FakeSession(
        [
            _FakeResponse(200, {"request_id": "r5", "status": "queued"}),
            _FakeResponse(200, {"request_id": "r5", "status": "queued"}),
        ]
    )
    service = _service(session, poll_attempts=1)
    frames = await _run(service)
    assert len(frames) == 1
    assert isinstance(frames[0], ErrorFrame)
    assert "timed out" in frames[0].error


@pytest.mark.asyncio
async def test_download_error_yields_error_frame():
    session = _FakeSession(
        [
            _FakeResponse(
                200,
                {
                    "request_id": "r6",
                    "status": "success",
                    "outcome": {"media_urls": [{"url": "https://example.com/a.png"}]},
                },
            ),
            _FakeResponse(404, body=b"not found"),
        ]
    )
    service = _service(session)
    frames = await _run(service)
    assert len(frames) == 1
    assert isinstance(frames[0], ErrorFrame)
    assert "download error" in frames[0].error


def _success_urls(*urls):
    return {
        "request_id": "r-edge",
        "status": "success",
        "outcome": {"media_urls": [{"url": url} for url in urls]},
    }


@pytest.mark.asyncio
async def test_error_yields_exactly_one_frame():
    session = _FakeSession([_FakeResponse(500, body=b"boom")])
    frames = await _run(_service(session))
    assert len(frames) == 1
    assert isinstance(frames[0], ErrorFrame)


@pytest.mark.asyncio
async def test_processing_with_image_is_not_accepted_until_success():
    png = _png_bytes()
    session = _FakeSession(
        [
            _FakeResponse(
                200,
                {
                    "request_id": "r7",
                    "status": "processing",
                    "outcome": {"media_urls": [{"url": "https://example.com/a.png"}]},
                },
            ),
            _FakeResponse(200, _success_urls("https://example.com/a.png")),
            _FakeResponse(200, body=png),
        ]
    )
    frames = await _run(_service(session))
    assert len(frames) == 1
    assert isinstance(frames[0], URLImageRawFrame)
    assert [r[0] for r in session.requests] == ["POST", "GET", "GET"]


@pytest.mark.asyncio
async def test_missing_status_with_image_polls_for_success():
    png = _png_bytes()
    session = _FakeSession(
        [
            _FakeResponse(
                200,
                {
                    "request_id": "r8",
                    "outcome": {"media_urls": [{"url": "https://example.com/a.png"}]},
                },
            ),
            _FakeResponse(200, _success_urls("https://example.com/a.png")),
            _FakeResponse(200, body=png),
        ]
    )
    frames = await _run(_service(session))
    assert len(frames) == 1
    assert isinstance(frames[0], URLImageRawFrame)


@pytest.mark.asyncio
async def test_success_without_image_is_terminal_error():
    session = _FakeSession(
        [_FakeResponse(200, {"request_id": "r9", "status": "success", "outcome": {}})]
    )
    frames = await _run(_service(session))
    assert len(frames) == 1
    assert isinstance(frames[0], ErrorFrame)
    assert "without an image" in frames[0].error
    assert len(session.requests) == 1


def test_defensive_extraction_skips_bad_shapes():
    assert (
        GmicloudImageGenService._extract_media_urls(
            {"outcome": {"media_urls": "https://example.com/a.png"}}
        )
        == []
    )
    assert GmicloudImageGenService._extract_media_urls(
        {
            "outcome": {
                "media_urls": [
                    None,
                    7,
                    {"url": 9},
                    {"url": "  "},
                    "https://example.com/ok.png",
                ]
            }
        }
    ) == ["https://example.com/ok.png"]
    assert (
        GmicloudImageGenService._extract_inline_images(
            {"outcome": {"candidates": "nope"}}
        )
        == []
    )
    assert (
        GmicloudImageGenService._extract_inline_images(
            {
                "outcome": {
                    "candidates": [None, {"content": []}, {"content": {"parts": {}}}]
                }
            }
        )
        == []
    )


def test_invalid_base64_and_non_image_parts_are_skipped():
    good = base64.b64encode(_png_bytes(2, 2)).decode()
    not_image = base64.b64encode(b"not an image").decode()
    data = {
        "outcome": {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"inlineData": {"data": "!!!not-base64!!!"}},
                            {"inlineData": {"data": not_image}},
                            {"inlineData": {"data": 42}},
                            "junk",
                            {"inlineData": {"data": good}},
                        ]
                    }
                }
            ]
        }
    }
    assert GmicloudImageGenService._extract_inline_images(data) == [_png_bytes(2, 2)]


@pytest.mark.asyncio
async def test_poll_http_error_then_success_recovers():
    png = _png_bytes()
    session = _FakeSession(
        [
            _FakeResponse(200, {"request_id": "r10", "status": "queued"}),
            _FakeResponse(502, body=b"bad gateway"),
            _FakeResponse(200, _success_urls("https://example.com/a.png")),
            _FakeResponse(200, body=png),
        ]
    )
    frames = await _run(_service(session))
    assert len(frames) == 1
    assert isinstance(frames[0], URLImageRawFrame)


@pytest.mark.asyncio
async def test_poll_http_errors_preserved_in_final_error():
    session = _FakeSession(
        [
            _FakeResponse(200, {"request_id": "r11", "status": "queued"}),
            _FakeResponse(502, body=b"bad gateway detail"),
            _FakeResponse(503, body=b"still down detail"),
        ]
    )
    frames = await _run(_service(session, poll_attempts=2))
    assert len(frames) == 1
    assert isinstance(frames[0], ErrorFrame)
    assert "503" in frames[0].error
    assert "still down detail" in frames[0].error


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 403, 404])
async def test_poll_terminal_http_status_fails_fast(status):
    session = _FakeSession(
        [
            _FakeResponse(200, {"request_id": "r12", "status": "queued"}),
            _FakeResponse(status, body=b"terminal detail"),
        ]
    )
    frames = await _run(_service(session, poll_attempts=60))
    assert len(frames) == 1
    assert isinstance(frames[0], ErrorFrame)
    assert str(status) in frames[0].error
    assert "terminal detail" in frames[0].error
    assert len(session.requests) == 2


@pytest.mark.asyncio
async def test_multiple_media_urls_each_yield_a_frame():
    session = _FakeSession(
        [
            _FakeResponse(
                200,
                _success_urls("https://example.com/a.png", "https://example.com/b.png"),
            ),
            _FakeResponse(200, body=_png_bytes(2, 2)),
            _FakeResponse(200, body=_png_bytes(3, 3)),
        ]
    )
    frames = await _run(_service(session))
    assert len(frames) == 2
    assert [f.size for f in frames] == [(2, 2), (3, 3)]


@pytest.mark.asyncio
async def test_multiple_inline_images_each_yield_a_frame():
    parts = [
        {"inlineData": {"data": base64.b64encode(_png_bytes(2, 2)).decode()}},
        {"inlineData": {"data": base64.b64encode(_png_bytes(3, 3)).decode()}},
    ]
    session = _FakeSession(
        [
            _FakeResponse(
                200,
                {
                    "request_id": "r13",
                    "status": "success",
                    "outcome": {"candidates": [{"content": {"parts": parts}}]},
                },
            )
        ]
    )
    frames = await _run(_service(session))
    assert len(frames) == 2
    assert [f.size for f in frames] == [(2, 2), (3, 3)]


@pytest.mark.asyncio
async def test_download_rejects_non_http_url():
    session = _FakeSession([_FakeResponse(200, _success_urls("file:///etc/passwd"))])
    frames = await _run(_service(session))
    assert len(frames) == 1
    assert isinstance(frames[0], ErrorFrame)
    assert "non-HTTP" in frames[0].error
    assert len(session.requests) == 1


@pytest.mark.asyncio
async def test_download_rejects_wrong_content_type():
    session = _FakeSession(
        [
            _FakeResponse(200, _success_urls("https://example.com/a.png")),
            _FakeResponse(200, body=b"<html></html>", content_type="text/html"),
        ]
    )
    frames = await _run(_service(session))
    assert len(frames) == 1
    assert isinstance(frames[0], ErrorFrame)
    assert "Content-Type" in frames[0].error


@pytest.mark.asyncio
async def test_download_rejects_declared_oversize():
    session = _FakeSession(
        [
            _FakeResponse(200, _success_urls("https://example.com/a.png")),
            _FakeResponse(
                200,
                body=_png_bytes(),
                headers={"Content-Length": str(26 * 1024 * 1024)},
            ),
        ]
    )
    frames = await _run(_service(session))
    assert len(frames) == 1
    assert isinstance(frames[0], ErrorFrame)
    assert "exceeds" in frames[0].error


@pytest.mark.asyncio
async def test_download_rejects_streamed_oversize(monkeypatch):
    import pipecat_gmicloud_image.image as image_module

    monkeypatch.setattr(image_module, "MAX_IMAGE_BYTES", 8)
    session = _FakeSession(
        [
            _FakeResponse(200, _success_urls("https://example.com/a.png")),
            _FakeResponse(200, body=_png_bytes(20, 20)),
        ]
    )
    frames = await _run(_service(session))
    assert len(frames) == 1
    assert isinstance(frames[0], ErrorFrame)
    assert "exceeds" in frames[0].error


def test_palette_transparency_decodes_to_rgba():
    image = Image.new("P", (2, 2))
    image.info["transparency"] = 0
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    raw, size, mode = GmicloudImageGenService._decode_image(buffer.getvalue())
    assert mode == "RGBA"
    assert size == (2, 2)
    assert len(raw) == 2 * 2 * 4


@pytest.mark.parametrize(
    "kwargs",
    [
        {"api_key": ""},
        {"api_key": "   "},
        {"api_key": None},
        {"poll_interval_secs": -1},
        {"poll_interval_secs": float("nan")},
        {"poll_interval_secs": float("inf")},
        {"poll_attempts": -1},
        {"poll_attempts": 1.5},
        {"poll_attempts": True},
        {"url": "ftp://example.com"},
    ],
)
def test_constructor_validation(kwargs):
    kwargs.setdefault("api_key", "test-key")
    with pytest.raises((ValueError, TypeError)):
        GmicloudImageGenService(aiohttp_session=_FakeSession([]), **kwargs)


def test_settings_validation():
    with pytest.raises(ValueError):
        _service(
            _FakeSession([]),
            settings=GmicloudImageGenService.Settings(max_images=0),
        )
    with pytest.raises(TypeError):
        _service(
            _FakeSession([]),
            settings=GmicloudImageGenService.Settings(extra_payload=["nope"]),
        )


def test_extra_payload_is_copied():
    extra = {"aspect_ratio": "16:9", "nested": {"a": 1}}
    service = _service(
        _FakeSession([]),
        settings=GmicloudImageGenService.Settings(extra_payload=extra),
    )
    extra["aspect_ratio"] = "1:1"
    extra["nested"]["a"] = 2
    payload = service._build_payload("x")
    assert payload["aspect_ratio"] == "16:9"
    assert payload["nested"] == {"a": 1}
    payload["nested"]["a"] = 99
    assert service._build_payload("x")["nested"] == {"a": 1}
