# pipecat-gmicloud-image

A [Pipecat](https://github.com/pipecat-ai/pipecat) image generation service for
[GMI Cloud](https://www.gmicloud.ai)'s request-queue API.
Community-maintained by [@Jayanng](https://github.com/Jayanng) (GMI Cloud
Ambassador). This is not an official GMI Cloud or Pipecat project.

Drop it into any Pipecat pipeline as the image generator, next to the
[`pipecat-gmicloud`](https://github.com/Jayanng/pipecat-gmicloud) TTS
service and the
[`pipecat-gmicloud-llm`](https://github.com/Jayanng/pipecat-gmicloud-llm)
LLM service, for a voice agent that runs entirely on GMI Cloud.

![Generated demo image](https://raw.githubusercontent.com/Jayanng/pipecat-gmicloud-image/Master/assets/demo.png)

**Live verification (2026-11-27, Pipecat 1.17.0):** the default model
`seedream-5.0-pro` and `gemini-2.5-flash-image` were both run end to end
in a Pipecat pipeline against the live GMI Cloud API. See [Live verification](#live-verification)
for the exact sizes, times and costs.

## Models

GMI Cloud image models live on the request-queue API
(`https://console.gmicloud.ai/api/v1/ie/requestqueue/apikey/requests`),
not on the text model list.
The full live-checked list is in [MODELS.md](MODELS.md). Working models:

| Model id | What it is | Live result 2026-11-27 |
|---|---|---|
| `seedream-5.0-pro` (default) | BytePlus Seedream 5.0 Pro | Success, sync, media URL |
| `gemini-2.5-flash-image` | Gemini 2.5 Flash Image | Success, sync, base64 inline |
| `gemini-3-pro-image-preview` | Gemini 3 Pro Image Preview | Success, sync, base64 inline |
| `gemini-3.1-flash-image-preview` | Gemini 3.1 Flash Image Preview | Success, sync, base64 inline |
| `gpt-image-2-generate` | GPT Image 2 Generate | Success, media URL |

All 40 known image model ids were checked live on 2026-11-27.
MODELS.md records the full result: 5 working, 7 queued without
verified completion, 12 needing an input image, and 16 failed from
this key. Queued models are not claimed as working.

Default-model pricing, from the GMI Cloud model docs: `seedream-5.0-pro`
$0.085 per image. Prices change; check the model library before budgeting.

## Installation

```bash
uv add pipecat-gmicloud-image
```

Using pip:

```bash
pip install pipecat-gmicloud-image
```

Requires Python 3.11 or newer and a GMI Cloud API key
([get one here](https://console.gmicloud.ai/)). Set it as
`GMI_CLOUD_API_KEY` in your environment. Never commit the key.

## Usage

```python
import os

from pipecat_gmicloud_image import GmicloudImageGenService

image = GmicloudImageGenService(
    api_key=os.getenv("GMI_CLOUD_API_KEY"),
    aiohttp_session=session,
    settings=GmicloudImageGenService.Settings(
        model="seedream-5.0-pro",
    ),
)

# Drop into any Pipecat pipeline: a TextFrame prompt becomes an image.
# Pipeline([image, transport.output()])
```

Switching models is one setting:

```python
settings=GmicloudImageGenService.Settings(
    model="gemini-2.5-flash-image",
)
```

### Constructor parameters

| Parameter | Default | Description |
|---|---|---|
| `api_key` | required | GMI Cloud API key |
| `aiohttp_session` | required | Shared aiohttp session |
| `url` | `https://console.gmicloud.ai` | GMI Cloud console API base URL |
| `poll_interval_secs` | `10.0` | Seconds between status polls |
| `poll_attempts` | `60` | Maximum status polls (about 10 minutes) |
| `settings` | `None` | Runtime-updatable settings, including `model` |

### Settings

| Setting | Default | Description |
|---|---|---|
| `model` | `seedream-5.0-pro` | GMI Cloud image model id |
| `size` | `2560x1440` | Default model only: output size (`WxH`, or `2K` / `3K`) |
| `output_format` | `png` | Default model only: `png` or `jpeg` |
| `max_images` | `1` | Default model only: number of images to request; every returned image is yielded as its own frame |
| `watermark` | `False` | Default model only: add an "AI Generated" watermark |
| `extra_payload` | `{}` | Model-specific fields passed through unchanged |

Seedream defaults are not sent to other models. For another model, pass
its own fields through `extra_payload`.

## How it works

1. The service submits `{"model": ..., "payload": {"prompt": ..., ...}}`
   to `POST /api/v1/ie/requestqueue/apikey/requests`.
2. Some models answer synchronously with `outcome.media_urls`
   (Seedream) or base64 image data in `outcome.candidates`
   (Gemini image). Those two shapes were verified live. Queued
   requests are resolved by polling
   `GET /api/v1/ie/requestqueue/apikey/requests/{request_id}`; the
   polling path is covered by unit tests, because no queued model
   completed live in the 40-model check. An image is accepted only
   when the request status is `success`.
3. Each returned image is downloaded without sending the API key to
   the media host, or decoded from base64, then yielded as its own
   `URLImageRawFrame`. Inline images use `url=None`. Downloads must
   use HTTP or HTTPS, carry an image content type, and stay within
   25 MiB. Failures yield exactly one `ErrorFrame`.

## Live verification

Run on 2026-11-27, Pipecat 1.17.0, prompt "A small red sailboat on a
calm blue sea at sunrise, simple flat illustration":

| Model | Result | Time | Size | Cost (docs list price) |
|---|---|---|---|---|
| `seedream-5.0-pro` (default) | `URLImageRawFrame`, media URL | 55 s in pipeline, 54.5 s in `scripts/verify_live.py` | 2560x1440 RGB | $0.085 per image |
| `gemini-2.5-flash-image` | `URLImageRawFrame` with `url=None`, base64 inline | 7.5 s in pipeline | 1024x1024 RGB | $0.0387 per image |

The default-model output is saved at `assets/demo.png` (2560x1440,
6,239,122 bytes, verified PNG). The two pipeline models above passed
live tests on 2026-11-27. The other three working models were verified
through the GMI request-queue API in the 40-model check recorded in
MODELS.md. Queued models are not claimed as working.

Tested with Pipecat 1.17.0 live and Pipecat 1.18.0 in unit tests.

## Example

```bash
export GMI_CLOUD_API_KEY=<your key>
python3 examples/generate-one-image-gmicloud.py
```

This spends one live image generation and saves `generated.png`.

## Notes

- This package is community-maintained. It is not an official GMI Cloud
  or Pipecat project.
- Image models are billed per image, not per token. The default model
  costs $0.085 per image at the documented list price.
