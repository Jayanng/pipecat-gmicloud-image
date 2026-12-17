#
# Copyright (c) 2026, Jayanng
#
# SPDX-License-Identifier: BSD-2-Clause
#

"""Verify pipecat-gmicloud-image live: one real generation in a real
Pipecat pipeline, saving the output image to assets/demo.png.

Usage: GMI_CLOUD_LIVE=1 python3 scripts/verify_live.py
"""

import asyncio
import os
import sys
import time

import aiohttp
from PIL import Image

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tests"))

from live_key import resolve_live_api_key
from pipecat.frames.frames import EndFrame, ImageRawFrame, TextFrame, URLImageRawFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.workers.runner import WorkerRunner

from pipecat_gmicloud_image import GmicloudImageGenService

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


async def main():
    api_key = resolve_live_api_key()
    assert api_key, "no live GMI Cloud key available"
    seen = []
    image_arrived = asyncio.Event()
    t0 = time.time()
    async with aiohttp.ClientSession(trust_env=True) as session:
        image = GmicloudImageGenService(api_key=api_key, aiohttp_session=session)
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
    elapsed = time.time() - t0
    frames = [f for f in seen if isinstance(f, (URLImageRawFrame, ImageRawFrame))]
    assert frames, "no image frame arrived"
    frame = frames[0]
    # frame.image is raw pixel bytes, not an encoded file.
    decoded = Image.frombytes(frame.format, frame.size, frame.image)
    decoded.load()
    out = os.path.join(os.path.dirname(__file__), "..", "assets", "demo.png")
    decoded.save(out)
    print(
        f"OK: size={frame.size} format={frame.format} url={getattr(frame, 'url', None)}"
    )
    print(f"OK: {elapsed:.1f}s, saved {out} ({os.path.getsize(out)} bytes)")
    print(f"OK: decoded {decoded.format} {decoded.size} {decoded.mode}")


if __name__ == "__main__":
    asyncio.run(main())
