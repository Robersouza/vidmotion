# Checkpoint — Fase K (RIFE 32fps — INTERPOLATE=1)

```
FASE: K — RIFE 32fps (`INTERPOLATE=1`)
MUDANÇAS:
- backend/app/video_interpolate.py: implementa interpolação de saída final para 32fps (`TARGET_FPS=32`, `MAX_ALLOWED_FPS=32` bloqueando qualquer tentativa de 60fps com `ValueError`), preservando duração e trilha de áudio (`-c:a copy`), com fallback não-bloqueante em caso de erro.
- backend/app/config.py: adiciona flag `INTERPOLATE` (`interpolate: bool = False`).
- backend/app/pipeline.py e backend/app/worker.py: aplica interpolação 32fps exclusivamente na saída final vencedora quando `INTERPOLATE=1` (ou `params.interpolate=True`), gravando `interpolated_fps=32` em `steps['animated']`.
- backend/tests/test_fase_k_rife_32fps.py: valida flag `INTERPOLATE`, rejeição de 60fps, comando `minterpolate=fps=32` e aceite end-to-end produzindo saída final 32fps.

TESTES:
cd backend; .\.venv\Scripts\pytest.exe -q
....................................................................     [100%]
68 passed in 7.92s

ACEITE:
cd backend; .\.venv\Scripts\pytest.exe -v tests\test_fase_k_rife_32fps.py
============================= test session starts =============================
platform win32 -- Python 3.14.0, pytest-9.2.0, pluggy-1.7.0 -- C:\Users\rober\.gemini\antigravity\scratch\vidmotion\backend\.venv\Scripts\python.exe
cachedir: .pytest_cache
rootdir: C:\Users\rober\.gemini\antigravity\scratch\vidmotion\backend
configfile: pyproject.toml
plugins: anyio-4.16.0, asyncio-1.5.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=None, asyncio_default_test_loop_scope=function
collecting ... collected 2 items

tests/test_fase_k_rife_32fps.py::test_interpolate_flag_and_32fps_cap_never_60 PASSED [ 50%]
tests/test_fase_k_rife_32fps.py::test_acceptance_fase_k_interpolate_flag_produces_32fps_final_mp4 PASSED [100%]

============================== 2 passed in 0.24s ==============================

CUSTO: gpu_ms=0; crédito consumido=10 (interpolação roda em pós-processamento na saída final, sem segunda chamada de GPU).
PENDÊNCIAS:
- PARADA atingida após Fase K (tag ok-k). Próxima fase: Fase L — compartilhamento (`share_links`, `POST /v1/jobs/{id}/share`, `GET /s/{token}` público com OG image).
```
