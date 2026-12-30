# Checkpoint — Fase C (retenção e expurgo)

```
FASE: C — retenção e expurgo
MUDANÇAS:
- backend/alembic/versions/20261230_0008_retention_and_purge.py: nova revisão adicionando `jobs.retention_at` (90 dias), `user_uploads.expires_at` (30 dias), `user_uploads.expired_at`, status `expired` em `jobs_status_check`, colunas `source_key`/`object_key` anuláveis para zeragem no expurgo e backfill dos registros existentes.
- backend/app/models.py e backend/app/schemas.py: adiciona `retention_at`, `expires_at`, `expired_at` e status `expired`.
- backend/app/retention.py: implementa `purge_expired_media` (apaga objetos expirados no B2, zera chaves, marca `expired` / `expired_at`, limpa cache Redis) e helpers `default_upload_expires_at` (30d) e `default_job_retention_at` (90d).
- backend/app/worker.py: registra cron diário `worker_purge_expired_media` (03:15 UTC).
- backend/app/routers/uploads.py: grava `expires_at` (30d) nos uploads, filtra uploads expirados na galeria e adiciona `DELETE /v1/uploads/{id}` (apaga `src` no B2 imediatamente e retorna 204).
- backend/app/routers/jobs.py: grava `retention_at` (90d) na criação/reanimação de jobs e trata `source_key` zerado com segurança.
- frontend/src/app/privacidade/page.tsx: página pública `/privacidade` documentando prazos (`src` 30 dias, `out` 90 dias, expurgo diário e exclusão imediata).
- backend/tests/test_fase_c_retention.py: teste de aceite validando cron de expurgo e `DELETE /v1/uploads/{id}`.

TESTES:
cd backend; .\.venv\Scripts\pytest.exe -q
...................................................                      [100%]
51 passed in 6.07s

cd frontend; npx tsc --noEmit; npm run build
✓ Compiled successfully in 16.1s
├ ƒ /privacidade                           162 B         106 kB

ACEITE:
cd backend; .\.venv\Scripts\pytest.exe -v tests\test_fase_c_retention.py
============================= test session starts =============================
platform win32 -- Python 3.14.0, pytest-9.2.0, pluggy-1.7.0 -- C:\Users\rober\.gemini\antigravity\scratch\vidmotion\backend\.venv\Scripts\python.exe
cachedir: .pytest_cache
rootdir: C:\Users\rober\.gemini\antigravity\scratch\vidmotion\backend
configfile: pyproject.toml
plugins: anyio-4.16.0, asyncio-1.5.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=None, asyncio_default_test_loop_scope=function
collecting ... collected 1 item

tests/test_fase_c_retention.py::test_acceptance_fase_c_cron_purges_expired_and_delete_upload_removes_immediately PASSED [100%]

============================== 1 passed in 0.23s ==============================

CUSTO: gpu_ms=0; crédito consumido=0.
PENDÊNCIAS:
- PARADA atingida após Fase C (tag ok-c). Próxima fase: Fase D — limites de upload de vídeo (ffprobe).
```
