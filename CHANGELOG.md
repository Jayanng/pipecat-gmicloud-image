# Changelog

## 0.1.0

- Initial release: `GmicloudImageGenService` (Pipecat `ImageGenService`)
  for GMI Cloud's request-queue image API.
- Default model `seedream-5.0-pro`, verified live 2026-11-27.
- Handles the two response shapes verified live on 2026-11-27:
  synchronous `media_urls` and synchronous base64 `candidates`.
  Queued requests are resolved by polling; that path is covered by
  unit tests, because no queued model completed live in the
  40-model check.
- Five text-to-image models verified working live on 2026-11-27.
  MODELS.md records the full 40-model check.
