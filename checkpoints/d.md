# Checkpoint — Fase D (limites de upload de vídeo)

```
FASE: D — limites de upload de vídeo
MUDANÇAS:
- backend/app/video_probe.py: implementa `probe_and_validate_video` com `ffprobe` (timeout de 10s), rejeitando vídeos > 50 MB, > 30s, sem trilha de vídeo ou resolução > 1080p, retornando motivo claro em pt-BR (HTTP 422).
- backend/app/config.py: atualiza `upload_video_max_bytes` para 50 MB e adiciona `upload_video_max_duration_s=30.0` e `upload_video_probe_timeout_s=10.0`.
- backend/app/deps.py e backend/app/routers/uploads.py: integra `probe_and_validate_video` em `POST /v1/uploads/video`.
- backend/Dockerfile: inclui `ffmpeg` (`ffprobe`) na base `runtime-base` para estar disponível também no container `api`.
- backend/tests/test_fase_d_video_limits.py: testa defaults (50 MB / 30s / 10s), timeout 10s no `ffprobe`, e aceite completo (webm 45s -> 422, webm 10s -> 201, áudio puro -> 422, 4K -> 422, > limite bytes -> 422).

TESTES:
cd backend; .\.venv\Scripts\pytest.exe -q
......................................................                   [100%]
54 passed in 6.10s

ACEITE:
cd backend; .\.venv\Scripts\pytest.exe -v tests\test_fase_d_video_limits.py
============================= test session starts =============================
platform win32 -- Python 3.14.0, pytest-9.2.0, pluggy-1.7.0 -- C:\Users\rober\.gemini\antigravity\scratch\vidmotion\backend\.venv\Scripts\python.exe
cachedir: .pytest_cache
rootdir: C:\Users\rober\.gemini\antigravity\scratch\vidmotion\backend
configfile: pyproject.toml
plugins: anyio-4.16.0, asyncio-1.5.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=None, asyncio_default_test_loop_scope=function
collecting ... collected 3 items

tests/test_fase_d_video_limits.py::test_video_upload_limit_defaults_50mb_30s_10s PASSED [ 33%]
tests/test_fase_d_video_limits.py::test_ffprobe_timeout_raises_pt_br_error PASSED [ 66%]
tests/test_fase_d_video_limits.py::test_acceptance_fase_d_ffprobe_video_limits PASSED [100%]

============================== 3 passed in 0.17s ==============================

CUSTO: gpu_ms=0; crédito consumido=0.
PENDÊNCIAS:
- PARADA atingida após Fase D (tag ok-d). Próxima fase: Fase E — observabilidade (Sentry scrub, job_metrics, /v1/admin/metrics, alerta por e-mail).
```
