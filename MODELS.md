# Models

All 40 known GMI Cloud image model ids were checked live against the
request-queue API on 2026-11-27, with the same key used for the TTS
and LLM integrations. The source list was 39 models from the GMI docs
image catalog plus `seedream-5.0-pro`, which worked live but was not
in that docs list.

Totals: 5 working, 7 queued without completion inside the poll
budget, 12 needing an input image, and 16 failed from this key.

## Working

| Model id | Live result 2026-11-27 | Price (docs) |
|---|---|---|
| `seedream-5.0-pro` | Success, sync, `outcome.media_urls`, 2560x1440 | $0.085 per image |
| `gemini-2.5-flash-image` | Success, sync, base64 in `outcome.candidates`, 1024x1024 | $0.0387 per image |
| `gemini-3-pro-image-preview` | Success, sync base64 inline, 1024x1024, 20.1s | Not recorded |
| `gemini-3.1-flash-image-preview` | Success, sync base64 inline, 1024x1024, 9.9s | Not recorded |
| `gpt-image-2-generate` | Success, media URL, 1024x1024 PNG, about 40s | Not recorded |

## Queued, completion not verified

These models accepted the request but did not complete inside the
poll budget. Queued is not claimed as working.

`GLM-Image`, `Qwen-Image-2512`, `Flux2-Dev`, `Flux2-Klein`,
`Z-Image`, `Z-Image-Turbo`, and
`Z-Image-Turbo-Fun-Controlnet-Union-2.1`.

## Needs an input image

These edit models rejected a text-only prompt because an input image
or related field is required. They were not tested with an input
image in this probe.

`bria-eraser`, `bria-fibo-image-blend`, `bria-fibo-recolor`,
`bria-fibo-relight`, `bria-fibo-reseason`, `bria-fibo-restore`,
`bria-fibo-restyle`, `bria-fibo-sketch-to-image`, `bria-genfill`,
`gpt-image-2-edit`, `hunyuan-image-to-image`, and
`seededit-3-0-i2i-250628`.

## Failed from this key

`bria-fibo`, `bria-fibo-edit`, `flux-kontext-pro`,
`seedream-5.0-lite`, `seedream-4-0-250828`,
`seedream-3-0-t2i-250415`, `wan2.7-image`, `wan2.7-image-pro`,
`gpt-image-1.5`, `gpt-image-2`, `reve-create-20250915`,
`reve-edit-20250915`, `reve-edit-fast-20251030`,
`reve-remix-20250915`, `reve-remix-fast-20251030`, and
`Gemini-batch-inference`.

Failures included inactive models, backend 400 or 403 responses, an
IP whitelist block, and one batch API that is not a text-to-image
model. These may work from another key or account, or after GMI
enables them. The service does not special-case them: any model id
can be set, and a failure yields an `ErrorFrame` with the API
message.

## Notes

- Image models are addressed by id from the docs catalog. They are
  not returned by the text model list.
- Prices are from the GMI Cloud model docs where stated, not from
  live billing. Check the model library before budgeting.
- Media URLs must be downloaded without sending the GMI API key to
  the storage host.
