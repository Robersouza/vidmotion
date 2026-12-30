# Checkpoint — Prompts Fase 3 (Catálogo Público e Taxa de Sucesso)

## Mudanças
- `backend/app/services/template_metrics.py`: atualização em SQL (`update_template_success_metrics`) incrementando `generation_count` e recalculando `success_rate` sobre os últimos 50 jobs fechados do template (`status='ready'` e `face_distance <= 0.45`).
- `backend/app/pipeline.py`: gancho no fechamento de job com `template_id` em `advance()` chamando `update_template_success_metrics` sempre que o job entra em estado terminal (`ready`, `failed`, `needs_review`).
- `backend/app/routers/templates.py`: `GET /v1/templates/public?category=&tag=&sort=&favorites=` filtrando estritamente `is_active AND verified`, suportando `sort=success_rate` (default, DESC NULLS LAST) e `sort=recent`, filtros por `category`, `tag` e `favorites` (via `template_interactions`), retornando `category`, `success_rate`, `generation_count`, `duration_s`, `credit_cost`.
- `backend/app/schemas.py` e `backend/app/seeds.py`: exposição de `category`, `verified`, `generation_count`, `success_rate` em `TemplateItem` e compatibilidade dos 5 fixtures de teste legados em `seeds.py`.
- `backend/tests/test_prompts_phase3_public_catalog_and_metrics.py`: testes com banco limpo (sem seeds) validando catálogo vazio `[]`, invisibilidade de `verified=false`, visibilidade após `verify`, remoção imediata após `unpublish`, filtros (`category`, `tag`, `favorites`), ordenações (`success_rate`, `recent`), janela SQL dos últimos 50 jobs e gancho end-to-end no `advance()`.

## Testes (saída literal)
```text
============================= test session starts =============================
platform win32 -- Python 3.14.0, pytest-9.2.0, pluggy-1.7.0 -- C:\Users\rober\.gemini\antigravity\scratch\vidmotion\backend\.venv\Scripts\python.exe
cachedir: .pytest_cache
rootdir: C:\Users\rober\.gemini\antigravity\scratch\vidmotion\backend
configfile: pyproject.toml
plugins: anyio-4.16.0, asyncio-1.5.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=None, asyncio_default_test_loop_scope=function
collecting ... collected 2 items

tests/test_prompts_phase3_public_catalog_and_metrics.py::test_public_catalog_empty_then_verify_unpublish_filters_sort_and_favorites PASSED [ 50%]
tests/test_prompts_phase3_public_catalog_and_metrics.py::test_sql_success_rate_window_50_and_pipeline_hook PASSED [100%]

============================== 2 passed in 0.46s ==============================
```

## Suíte completa (saída literal)
```text
........................................................................ [ 81%]
................                                                         [100%]
88 passed in 8.91s
```
