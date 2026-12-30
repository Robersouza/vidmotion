# Checkpoint — Fase L (compartilhamento)

```
FASE: L — compartilhamento (`share_links`, `POST /v1/jobs/{id}/share`, `GET /s/{token}`)
MUDANÇAS:
- backend/alembic/versions/20261230_0014_share_links.py e backend/app/models.py: cria tabela `share_links (token, job_id, expires_at, created_at)` e model `ShareLink`.
- backend/app/routers/share.py e backend/app/main.py: implementa `POST /v1/jobs/{id}/share` (gera token URL-safe com expiração de 30 dias), `GET /v1/share/{token}` (JSON público, 404 se expirado) e `GET /s/{token}` (página HTML pública sem login com `og:image` da thumb, player e CTA `/register`, 404 se expirado).
- frontend/src/app/s/[token]/page.tsx: rota Next.js pública `/s/[token]` com `generateMetadata` (OpenGraph `og:image`), player de vídeo e CTA.
- backend/tests/test_fase_l_share.py: aceite validando criação do token, abertura anônima sem login, renderização de `og:image` + CTA e retorno 404 quando expirado.

TESTES:
cd backend; .\.venv\Scripts\pytest.exe -q
.....................................................................    [100%]
69 passed in 8.09s

cd frontend; npx tsc --noEmit; npm run build
✓ Compiled successfully in 2.6s
└ ƒ /s/[token]                             165 B         106 kB

ACEITE:
cd backend; .\.venv\Scripts\pytest.exe -v tests\test_fase_l_share.py
============================= test session starts =============================
platform win32 -- Python 3.14.0, pytest-9.2.0, pluggy-1.7.0 -- C:\Users\rober\.gemini\antigravity\scratch\vidmotion\backend\.venv\Scripts\python.exe
cachedir: .pytest_cache
rootdir: C:\Users\rober\.gemini\antigravity\scratch\vidmotion\backend
configfile: pyproject.toml
plugins: anyio-4.16.0, asyncio-1.5.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=None, asyncio_default_test_loop_scope=function
collecting ... collected 1 item

tests/test_fase_l_share.py::test_acceptance_fase_l_public_share_link_og_and_404_when_expired PASSED [100%]

============================== 1 passed in 0.22s ==============================

CUSTO: gpu_ms=0; crédito consumido=0.
PENDÊNCIAS:
- PARADA atingida após Fase L (tag ok-l). Próxima (e última) fase: Fase M — escala.
```
