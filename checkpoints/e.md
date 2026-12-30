# Checkpoint — Fase E (observabilidade)

```
FASE: E — observabilidade
MUDANÇAS:
- backend/app/sentry_config.py: adiciona hook `before_send=scrub_signed_urls_from_event` removendo recursivamente query strings de URLs assinadas (S3/B2, tokens, assinaturas) antes de enviar eventos ao Sentry.
- backend/alembic/versions/20261230_0009_job_metrics.py: nova revisão criando tabela `job_metrics (id, job_id, phase, cold_start_ms, gpu_ms, provider, outcome, created_at)` com índices em `created_at DESC` e `job_id`.
- backend/app/models.py e backend/app/config.py: adiciona ORM model `JobMetric` e variável `ALERT_EMAIL`.
- backend/app/providers/video.py e backend/app/pipeline.py: captura `delayTime` (`cold_start_ms`) e `executionTime` (`gpu_ms`) do RunPod e grava linha em `job_metrics` em cada execução de fase.
- backend/app/services/metrics.py e backend/app/services/email.py: agrega `cold_start_p50_ms`, `cold_start_p95_ms`, `gpu_ms_avg`, `gpu_ms_p95`, taxa de falha por fase, custo estimado por clipe e dispara `send_failure_alert_email` se taxa de falha em 15 min > 25%.
- backend/app/routers/admin.py e backend/app/main.py: expõe `GET /v1/admin/metrics` (restrito a `role=admin`).
- backend/app/worker.py: registra cron `worker_check_failure_alert` a cada 5 minutos.
- backend/tests/test_fase_e_observability.py: testa scrub do Sentry `before_send`, 10 jobs gerando 10 linhas em `job_metrics`, `GET /v1/admin/metrics` e disparo de alerta > 25%.

TESTES:
cd backend; .\.venv\Scripts\pytest.exe -q
........................................................                 [100%]
56 passed in 19.18s

ACEITE:
cd backend; .\.venv\Scripts\pytest.exe -v tests\test_fase_e_observability.py
============================= test session starts =============================
platform win32 -- Python 3.14.0, pytest-9.2.0, pluggy-1.7.0 -- C:\Users\rober\.gemini\antigravity\scratch\vidmotion\backend\.venv\Scripts\python.exe
cachedir: .pytest_cache
rootdir: C:\Users\rober\.gemini\antigravity\scratch\vidmotion\backend
configfile: pyproject.toml
plugins: anyio-4.16.0, asyncio-1.5.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=None, asyncio_default_test_loop_scope=function
collecting ... collected 2 items

tests/test_fase_e_observability.py::test_sentry_before_send_scrubs_signed_url_query_strings PASSED [ 50%]
tests/test_fase_e_observability.py::test_acceptance_fase_e_ten_jobs_metrics_admin_endpoint_and_alert PASSED [100%]

============================== 2 passed in 0.97s ==============================

CUSTO: gpu_ms=0 (double de teste); crédito consumido=0.
PENDÊNCIAS:
- Configurar `ALERT_EMAIL` e `SMTP_*` (e opcionalmente `SENTRY_DSN`) no Coolify para receber alertas operacionais por e-mail.
- PARADA atingida após Fase E (tag ok-e). Próxima fase: Fase F — backup (pg_dump + age + restore.sh + DEPLOY.md).
```
