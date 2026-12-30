# Checkpoint — Prompts Fase 5 (Script de Verificação `scripts/verify_prompts.py`)

## Mudanças
- `scripts/verify_prompts.py`: CLI `--photo <path> --category <cat> --runs 4` (com `--api-url`, `--email`/`--password` ou env `VIDMOTION_API_URL`, `VIDMOTION_ADMIN_EMAIL`, `VIDMOTION_ADMIN_PASSWORD`) que faz login, envia a foto de referência uma vez, lista templates pendentes da categoria, dispara `N` jobs por template, aguarda finalização, conta sucessos (`status='ready'` e `face_distance <= 0.45`), marca `verified=true` via `POST /v1/admin/templates/{id}/verify` quando taxa `>= 0.75` e imprime tabela formatada.
- `backend/tests/test_prompts_phase5_verify_script.py`: testes cobrindo parser CLI, execução com 2 templates pendentes da categoria alvo (3/4 = 75% → `verified=true`; 2/4 = 50% → permanece `verified=false`), isolamento de outra categoria e formatação da tabela.

## CLI `--help` e Testes (saída literal)
```text
usage: verify_prompts.py [-h] --photo PHOTO --category CATEGORY [--runs RUNS]
                         [--api-url API_URL] [--email EMAIL]
                         [--password PASSWORD] [--poll-interval POLL_INTERVAL]
                         [--timeout TIMEOUT]

Verifica templates pendentes de uma categoria disparando N jobs por template.

============================= test session starts =============================
platform win32 -- Python 3.14.0, pytest-9.2.0, pluggy-1.7.0 -- C:\Users\rober\.gemini\antigravity\scratch\vidmotion\backend\.venv\Scripts\python.exe
cachedir: .pytest_cache
rootdir: C:\Users\rober\.gemini\antigravity\scratch\vidmotion\backend
configfile: pyproject.toml
plugins: anyio-4.16.0, asyncio-1.5.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=None, asyncio_default_test_loop_scope=function
collecting ... collected 2 items

tests/test_prompts_phase5_verify_script.py::test_verify_prompts_cli_parser PASSED [ 50%]
tests/test_prompts_phase5_verify_script.py::test_verify_prompts_script_marks_verified_at_75_percent_and_prints_table PASSED [100%]

============================== 2 passed in 0.42s ==============================
```

## Suíte completa (saída literal)
```text
........................................................................ [ 80%]
..................                                                       [100%]
90 passed in 9.45s
```
