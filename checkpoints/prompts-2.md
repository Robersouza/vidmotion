# Checkpoint — Prompts Fase 2 (Admin CRUD e Import em lote)

## Mudanças
- `backend/app/services/template_import.py`: parser determinístico de blocos `### slug: <slug>` (`name`, `category`, `tags`, `duration`, `credit`, `bloco1`..`bloco5`, `negativo`, `negativo_extra`) com validação completa via `validate_blocks` e aborto atômico se qualquer item falhar.
- `backend/app/routers/admin.py`: endpoints sob `role='admin'` com validação e 422 detalhado por campo:
  - `GET /v1/admin/templates?verified=`
  - `POST /v1/admin/templates` (nasce `verified=false`)
  - `PATCH /v1/admin/templates/{id}`
  - `POST /v1/admin/templates/{id}/duplicate` (slug `-copia`, `verified=false`)
  - `POST /v1/admin/templates/{id}/verify` (`verified=true`, `verified_at`)
  - `POST /v1/admin/templates/{id}/unpublish` (`verified=false`)
  - `DELETE /v1/admin/templates/{id}` (soft delete `is_active=false`)
  - `POST /v1/admin/templates/import` (atômico, retorna `{"created": n, "errors": [...]}`)
- `backend/app/routers/templates.py`: remoção das rotas duplicadas `POST /admin/templates` e `DELETE /admin/templates/{id}` para delegar de forma única a `routers/admin.py` mantendo compatibilidade com os testes existentes.
- `backend/app/main.py`: liberação do método `PATCH` no CORS.
- `backend/tests/test_prompts_phase2_admin_crud_import.py`: testes com strings neutras cobrindo bloqueio 403 para não-admin, ciclo completo CRUD/verify/unpublish/duplicate/soft-delete, 422 por campo e import em lote com 3 válidos + 1 inválido (nada gravado, 1 erro listado) seguido de 3 válidos.

## Testes (saída literal)
```text
============================= test session starts =============================
platform win32 -- Python 3.14.0, pytest-9.2.0, pluggy-1.7.0 -- C:\Users\rober\.gemini\antigravity\scratch\vidmotion\backend\.venv\Scripts\python.exe
cachedir: .pytest_cache
rootdir: C:\Users\rober\.gemini\antigravity\scratch\vidmotion\backend
configfile: pyproject.toml
plugins: anyio-4.16.0, asyncio-1.5.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=None, asyncio_default_test_loop_scope=function
collecting ... collected 3 items

tests/test_prompts_phase2_admin_crud_import.py::test_non_admin_is_forbidden_on_admin_templates PASSED [ 33%]
tests/test_prompts_phase2_admin_crud_import.py::test_admin_crud_lifecycle_verify_unpublish_duplicate_soft_delete PASSED [ 66%]
tests/test_prompts_phase2_admin_crud_import.py::test_bulk_import_atomic_rollback_on_one_invalid_item_then_succeeds_when_all_valid PASSED [100%]

============================== 3 passed in 0.54s ==============================
```

## Suíte completa (saída literal)
```text
........................................................................ [ 83%]
..............                                                           [100%]
86 passed in 8.82s
```
