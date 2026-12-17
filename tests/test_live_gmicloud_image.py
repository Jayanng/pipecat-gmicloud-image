#
# Copyright (c) 2026, Jayanng
#
# SPDX-License-Identifier: BSD-2-Clause
#

"""Live tests for GmicloudImageGenService against the real GMI Cloud API.

Runs only when ``GMI_CLOUD_LIVE=1`` is set. Each test spends one image
generation on the live API: the default model costs $0.085 per image
at the documented list price. The key is resolved by
``tests/live_key.py`` and is never printed.

Note: Pipecat's ``run_test`` helper queues an EndFrame immediately
after the prompt, which ends the pipeline before a ~50s image
generation finishes. These tests therefore drive a real pipeline
directly (the same pattern as the LLM tool-call live test) and wait
for the image frame before ending the pipeline.
"""

import asyncio
import os

import aiohttp
import pytest
from PIL import Image
from pipecat.frames.frames import (
    EndFrame,
    ImageRawFrame,
    TextFrame,
    URLImageRawFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.workers.runner import WorkerRunner

from pipecat_gmicloud_image import GmicloudImageGenService
from tests.live_key import resolve_live_api_key

pytestmark = pytest.mark.skipif(
    os.environ.get("GMI_CLOUD_LIVE") != "1",
    reason="live tests need GMI_CLOUD_LIVE=1",
)

PROMPT = "A small red sailboat on a calm blue sea at sunrise, simple flat illustration"


class _CollectSink(FrameProcessor):
    def __init__(self, seen, image_arrived):
        super().__init__()
        self._seen = seen
        self._image_arrived = image_arrived

    async def process_frame(self, frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        self._seen.append(frame)
        if isinstance(frame, (URLImageRawFrame, ImageRawFrame)):
            self._image_arrived.set()
        await self.push_frame(frame, direction)


async def _run_live_pipeline(api_key, model=None):
    seen = []
    image_arrived = asyncio.Event()
    async with aiohttp.ClientSession(trust_env=True) as session:
        settings = GmicloudImageGenService.Settings(model=model) if model else None
        image = GmicloudImageGenService(
            api_key=api_key, aiohttp_session=session, settings=settings
        )
        worker = PipelineWorker(
            Pipeline([image, _CollectSink(seen, image_arrived)]),
            cancel_on_idle_timeout=False,
        )
        runner = WorkerRunner()
        await runner.add_workers(worker)
        started = asyncio.Event()

        @worker.event_handler("on_pipeline_started")
        async def _on_pipeline_started(worker, frame):
            started.set()

        async def drive():
            await started.wait()
            try:
                await worker.queue_frame(TextFrame(PROMPT))
                await asyncio.wait_for(image_arrived.wait(), timeout=600)
            finally:
                await worker.queue_frame(EndFrame())

        task = asyncio.create_task(drive())
        await runner.run()
        await asyncio.wait_for(task, timeout=660)
    return seen


def _image_frames(seen):
    return [f for f in seen if isinstance(f, (URLImageRawFrame, ImageRawFrame))]


@pytest.mark.asyncio
async def test_live_default_model_generates_image():
    """Default model returns a real image frame through a Pipecat pipeline."""
    api_key = resolve_live_api_key()
    assert api_key, "no live GMI Cloud key available"
    seen = await _run_live_pipeline(api_key)
    frames = _image_frames(seen)
    assert frames, "no image frame arrived from the live model"
    frame = frames[0]
    assert frame.size[0] > 0 and frame.size[1] > 0
    assert len(frame.image) > 0
    # frame.image is raw pixel bytes, not an encoded file.
    decoded = Image.frombytes(frame.format, frame.size, frame.image)
    decoded.load()
    print(
        f"\nLIVE default-model image: size={frame.size} format={frame.format} "
        f"url={getattr(frame, 'url', None)}"
    )


@pytest.mark.asyncio
async def test_live_second_model_generates_image():
    """A second verified model also returns a real image (inline base64 path)."""
    api_key = resolve_live_api_key()
    assert api_key, "no live GMI Cloud key available"
    seen = await _run_live_pipeline(api_key, model="gemini-2.5-flash-image")
    frames = _image_frames(seen)
    assert frames, "no image frame arrived from the live second model"
    frame = frames[0]
    assert frame.size[0] > 0 and frame.size[1] > 0
    print(
        f"\nLIVE second-model image: model=gemini-2.5-flash-image size={frame.size} "
        f"format={frame.format}"
    )
