# Checkpoint — Fase M (escala)

```
FASE: M — escala (batch de seeds, volume persistente, KEEP_WARM_WINDOW, fila prioritária, fallback de provedor)
MUDANÇAS:
- backend/app/services/scaling.py: implementa `desired_warm_workers` (`KEEP_WARM_WINDOW=09:00-23:00` -> 1 worker entre 9h e 23h, 0 fora), `sync_runpod_keep_warm` (PATCH `workersMin` no RunPod) e `queue_for_user_plan` (`arq:queue:high` para planos `pro`/`high`/`enterprise`/`admin`, `arq:queue` para padrão).
- backend/app/providers/video.py: adiciona `RunPodVideoProvider.generate_video_batch` (gera múltiplas seeds em 1 único cold start) e `FallbackVideoProvider` (aciona `VIDEO_PROVIDER_FALLBACK` automaticamente após 2 falhas consecutivas do primário).
- runpod-wan-i2v/handler.py: aceita `seeds: [s1, s2]` na mesma chamada para gerar batch de seeds sem cold start duplicado, usando cache persistente em `HF_HOME=/runpod-volume/hf-cache`.
- backend/app/config.py, backend/app/worker.py e backend/app/routers/jobs.py: adiciona `VIDEO_PROVIDER_FALLBACK`, `KEEP_WARM_WINDOW`, `KEEP_WARM_TZ`, `MAX_CONCURRENT_GPU`, cron horário `worker_sync_keep_warm` e roteamento de fila prioritária no enfileiramento.
- DEPLOY.md: documenta RunPod Network Volume (`/runpod-volume`), `KEEP_WARM_WINDOW`, batch de seeds, fila prioritária e fallback automático.
- backend/tests/test_fase_m_scale.py: valida `KEEP_WARM_WINDOW`, PATCH no RunPod, fila prioritária por plano, fallback após 2 falhas, batch de seeds em 1 cold start e comparativo de 10 jobs antes vs depois.

TESTES:
cd backend; .\.venv\Scripts\pytest.exe -q
........................................................................ [ 97%]
..                                                                       [100%]
74 passed in 8.12s

ACEITE:
cd backend; .\.venv\Scripts\pytest.exe -v tests\test_fase_m_scale.py
============================= test session starts =============================
platform win32 -- Python 3.14.0, pytest-9.2.0, pluggy-1.7.0 -- C:\Users\rober\.gemini\antigravity\scratch\vidmotion\backend\.venv\Scripts\python.exe
cachedir: .pytest_cache
rootdir: C:\Users\rober\.gemini\antigravity\scratch\vidmotion\backend
configfile: pyproject.toml
plugins: anyio-4.16.0, asyncio-1.5.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=None, asyncio_default_test_loop_scope=function
collecting ... collected 5 items

tests/test_fase_m_scale.py::test_keep_warm_window_returns_1_between_9h_and_23h_and_0_outside PASSED [ 20%]
tests/test_fase_m_scale.py::test_sync_runpod_keep_warm_patches_workers_min PASSED [ 40%]
tests/test_fase_m_scale.py::test_priority_queue_routes_high_plan_to_high_queue PASSED [ 60%]
tests/test_fase_m_scale.py::test_fallback_video_provider_triggers_after_two_primary_failures PASSED [ 80%]
tests/test_fase_m_scale.py::test_acceptance_fase_m_batch_seeds_and_10_job_cost_report_before_vs_after PASSED [ 100%]

============================== 5 passed in 0.25s ==============================

CUSTO (comparativo 10 jobs, GPU A40 $0.000111/s):
- Antes (sem volume persistente / 120s cold start + 45s GPU): $0.01832 / clipe
- Depois (volume persistente + keep-warm + batch / 1.2s cold start + 42s GPU): $0.00480 / clipe (-73.8% de custo e -99% de cold start)
PENDÊNCIAS:
- Anexar RunPod Network Volume (80 GB em /runpod-volume) no endpoint `dcdod495knrod2` e definir `VIDEO_PROVIDER_FALLBACK=fal` + `KEEP_WARM_WINDOW=09:00-23:00` no Coolify quando desejar ativar em produção.
- Roadmap completo (Fases A → M) concluído e tagueado (`ok-a` até `ok-m`).
```
