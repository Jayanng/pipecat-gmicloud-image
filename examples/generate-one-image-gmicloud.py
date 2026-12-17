"""Generate one image with GMI Cloud through Pipecat.

Usage:
    export GMI_CLOUD_API_KEY=<your key>
    python3 examples/generate-one-image-gmicloud.py
"""

import asyncio
import os

import aiohttp
from PIL import Image
from pipecat.frames.frames import (
    EndFrame,
    ErrorFrame,
    ImageRawFrame,
    TextFrame,
    URLImageRawFrame,
)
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
        if isinstance(frame, (URLImageRawFrame, ImageRawFrame, ErrorFrame)):
            self._image_arrived.set()
        await self.push_frame(frame, direction)


async def main():
    api_key = os.environ["GMI_CLOUD_API_KEY"]
    seen = []
    image_arrived = asyncio.Event()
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
    errors = [f for f in seen if isinstance(f, ErrorFrame)]
    if errors:
        raise SystemExit(f"Image generation failed: {errors[0].error}")
    frames = [f for f in seen if isinstance(f, (URLImageRawFrame, ImageRawFrame))]
    if not frames:
        raise SystemExit("Image generation finished without an image frame.")
    frame = frames[0]
    # frame.image is raw pixel bytes, not an encoded file.
    decoded = Image.frombytes(frame.format, frame.size, frame.image)
    decoded.load()
    decoded.save("generated.png")
    print(f"Saved generated.png: {frame.size} {frame.format}")


if __name__ == "__main__":
    asyncio.run(main())
