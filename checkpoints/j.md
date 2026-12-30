# Checkpoint — Fase J (multi-seed)

```
FASE: J — multi-seed (`SEED_COUNT`, `discarded_key`, plano alto)
MUDANÇAS:
- backend/alembic/versions/20261230_0013_multiseed_and_plan.py: nova revisão adicionando `jobs.discarded_key` e `users.plan` (default `'free'`).
- backend/app/models.py, backend/app/schemas.py, backend/app/routers/jobs.py e backend/app/config.py: adiciona `discarded_key`, `plan` e env `SEED_COUNT` (default `1`, máx. `2`).
- backend/app/pipeline.py e backend/app/worker.py: quando `SEED_COUNT=2` e o usuário está em plano alto (`pro`/`high`/`enterprise` ou `admin`), gera 2 saídas com seeds distintas, seleciona pelo QC a de menor `face_distance`, salva apenas o vencedor em `result_video_key` e registra `discarded_key` (plano `free` permanece em 1 seed).
- backend/tests/test_fase_j_multiseed.py: valida default `SEED_COUNT=1`, restrição a plano alto, seleção pelo menor `face_distance` e gravação de `discarded_key`.

TESTES:
cd backend; .\.venv\Scripts\pytest.exe -q
..................................................................       [100%]
66 passed in 7.51s

ACEITE:
cd backend; .\.venv\Scripts\pytest.exe -v tests\test_fase_j_multiseed.py
============================= test session starts =============================
platform win32 -- Python 3.14.0, pytest-9.2.0, pluggy-1.7.0 -- C:\Users\rober\.gemini\antigravity\scratch\vidmotion\backend\.venv\Scripts\python.exe
cachedir: .pytest_cache
rootdir: C:\Users\rober\.gemini\antigravity\scratch\vidmotion\backend
configfile: pyproject.toml
plugins: anyio-4.16.0, asyncio-1.5.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=None, asyncio_default_test_loop_scope=function
collecting ... collected 2 items

tests/test_fase_j_multiseed.py::test_seed_count_defaults_to_1 PASSED     [ 50%]
tests/test_fase_j_multiseed.py::test_acceptance_fase_j_multiseed_high_plan_picks_best_qc_and_records_discarded_key PASSED [100%]

============================== 2 passed in 0.26s ==============================

CUSTO: gpu_ms=0 (double de teste); crédito consumido=20 (10 no plano free com 1 seed + 10 no plano pro com 2 seeds geradas e 1 resultado final).
PENDÊNCIAS:
- PARADA atingida após Fase J (tag ok-j). Próxima fase: Fase K — RIFE 32fps (`INTERPOLATE=1`).
```
