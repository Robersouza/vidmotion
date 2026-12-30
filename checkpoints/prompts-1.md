# Checkpoint — Prompts Fase 1 (Modelo e Compilador)

## Mudanças
- `backend/alembic/versions/20261230_0015_template_blocks_and_verification.py`: nova revisão Alembic adicionando `category`, `block_1`..`block_5`, `negative`, `negative_extra`, `verified` (default `false`), `verified_at`, `generation_count`, `success_rate`, `created_at` e índice parcial `templates_public_idx` (`WHERE is_active AND verified`). Nenhum seed inserido.
- `backend/app/models.py`: atualização do ORM `Template` com os 5 blocos ordenados, negativos, campos de verificação/métricas e índice parcial `templates_public_idx`.
- `backend/app/ml/compiler.py`: `SeedError`, `validate_blocks(t: dict)` e `compile_prompt(t, body_desc) -> tuple[str, str]` com ordem preservada, interpolação `{body_desc}` e corte por bloco inteiro respeitando os limites de 2500 chars (positivo) e 1000 chars (negativo).
- `backend/tests/test_prompts_phase1_compiler.py`: 9 testes com strings neutras cobrindo ordem, interpolação, truncamento por bloco inteiro, 6 casos inválidos em `validate_blocks` e tabela vazia + `verified=false`.

## Testes (saída literal)
```text
============================= test session starts =============================
platform win32 -- Python 3.14.0, pytest-9.2.0, pluggy-1.7.0 -- C:\Users\rober\.gemini\antigravity\scratch\vidmotion\backend\.venv\Scripts\python.exe
cachedir: .pytest_cache
rootdir: C:\Users\rober\.gemini\antigravity\scratch\vidmotion\backend
configfile: pyproject.toml
plugins: anyio-4.16.0, asyncio-1.5.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=None, asyncio_default_test_loop_scope=function
collecting ... collected 9 items

tests/test_prompts_phase1_compiler.py::test_compile_prompt_preserves_order_and_interpolates_body_desc PASSED [ 11%]
tests/test_prompts_phase1_compiler.py::test_compile_prompt_caps_by_whole_block_never_mid_block PASSED [ 22%]
tests/test_prompts_phase1_compiler.py::test_validate_blocks_rejects_six_invalid_cases[<lambda>-block_1] PASSED [ 33%]
tests/test_prompts_phase1_compiler.py::test_validate_blocks_rejects_six_invalid_cases[<lambda>-block_5] PASSED [ 44%]
tests/test_prompts_phase1_compiler.py::test_validate_blocks_rejects_six_invalid_cases[<lambda>-slug] PASSED [ 55%]
tests/test_prompts_phase1_compiler.py::test_validate_blocks_rejects_six_invalid_cases[<lambda>-duration_s0] PASSED [ 66%]
tests/test_prompts_phase1_compiler.py::test_validate_blocks_rejects_six_invalid_cases[<lambda>-duration_s1] PASSED [ 77%]
tests/test_prompts_phase1_compiler.py::test_validate_blocks_rejects_six_invalid_cases[<lambda>-credit_cost] PASSED [ 88%]
tests/test_prompts_phase1_compiler.py::test_fresh_templates_table_starts_empty_and_defaults_verified_false PASSED [ 100%]

============================== 9 passed in 0.08s ==============================
```

## Suíte completa (saída literal)
```text
........................................................................ [ 86%]
...........                                                              [100%]
83 passed in 8.23s
```
