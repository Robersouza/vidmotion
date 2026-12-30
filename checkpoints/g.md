# Checkpoint — Fase G (preview antes do débito)

```
FASE: G — preview antes do débito
MUDANÇAS:
- backend/alembic/versions/20261230_0010_frame_approval_status.py: nova revisão adicionando `jobs.frame_reject_count` e os status `awaiting_frame_approval` e `cancelled` em `jobs_status_check`.
- backend/app/models.py, backend/app/schemas.py e backend/app/config.py: adiciona `frame_reject_count`, novos status e flag `FRAME_APPROVAL_REQUIRED` (default `false` para compatibilidade; ativável globalmente por env ou por job).
- backend/app/pipeline.py: quando aprovação está ativa, pausa após `edit_frame` em `awaiting_frame_approval` e emite evento SSE com o preview sem disparar `animated`.
- backend/app/routers/jobs.py: remove débito no enfileiramento quando `require_frame_approval=True` e adiciona `POST /v1/jobs/{id}/approve` (debita uma única vez e enfileira `animated`), `POST /v1/jobs/{id}/reject` (regenera grátis até 2x; 3ª retorna 422) e `POST /v1/jobs/{id}/cancel` (libera sem débito).
- frontend/src/lib/api.ts e frontend/src/components/job-list.tsx: suporte aos novos status e botões **Aprovar e gerar vídeo**, **Gerar outro (grátis)** e **Cancelar (sem débito)** na UI.
- backend/tests/test_fase_g_preview_approval.py: teste de aceite validando pausa sem débito, 2 rejects grátis + 3º 422, approve debitando uma única vez e cancel liberando sem débito.

TESTES:
cd backend; .\.venv\Scripts\pytest.exe -q
...........................................................              [100%]
59 passed in 6.62s

cd frontend; npx tsc --noEmit; npm run build
✓ Compiled successfully in 3.3s
├ ƒ /dashboard                           22.7 kB         138 kB

ACEITE:
cd backend; .\.venv\Scripts\pytest.exe -v tests\test_fase_g_preview_approval.py
============================= test session starts =============================
platform win32 -- Python 3.14.0, pytest-9.2.0, pluggy-1.7.0 -- C:\Users\rober\.gemini\antigravity\scratch\vidmotion\backend\.venv\Scripts\python.exe
cachedir: .pytest_cache
rootdir: C:\Users\rober\.gemini\antigravity\scratch\vidmotion\backend
configfile: pyproject.toml
plugins: anyio-4.16.0, asyncio-1.5.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=None, asyncio_default_test_loop_scope=function
collecting ... collected 1 item

tests/test_fase_g_preview_approval.py::test_acceptance_fase_g_preview_before_debit_approve_reject_and_cancel PASSED [100%]

============================== 1 passed in 0.28s ==============================

CUSTO: gpu_ms=0; crédito consumido=10 (debitado somente no /approve; 0 nos /reject e 0 no /cancel).
PENDÊNCIAS:
- Para ativar preview obrigatório antes do débito em produção, definir `FRAME_APPROVAL_REQUIRED=true` no Coolify.
- PARADA atingida após Fase G (tag ok-g).
```
