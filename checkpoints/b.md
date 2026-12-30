# Checkpoint — Fase B (pagamento — Mercado Pago Pix & Cartão)

```
FASE: B — pagamento (Mercado Pago Pix & Cartão)
MUDANÇAS:
- backend/alembic/versions/20261230_0007_payments_packages.py: nova migração Alembic criando tabelas `packages` e `payments` (check constraint em status, unique em provider_payment_id e idempotency_key, índice em user_id + created_at DESC) + seed idempotente de 3 pacotes de créditos em centavos.
- backend/app/models.py: adiciona ORM models `Package` e `Payment` (valores inteiros em centavos).
- backend/app/seeds.py e backend/tests/conftest.py: adiciona `seed_packages` idempotente.
- backend/app/config.py: adiciona `MERCADOPAGO_ACCESS_TOKEN`, `MERCADOPAGO_WEBHOOK_SECRET`, `MERCADOPAGO_BASE_URL` e variáveis SMTP (`SMTP_HOST/PORT/USER/PASSWORD/FROM`).
- backend/app/providers/mercadopago.py: cliente async Mercado Pago Pix + Cartão (sem aritmética float; usa `Decimal` a partir de `amount_cents: int`), verificador HMAC-SHA256 `verify_mercadopago_signature` em tempo constante.
- backend/app/services/email.py e backend/app/services/__init__.py: envio de recibo por e-mail em `approved` (best-effort via SMTP em thread).
- backend/app/schemas.py, backend/app/deps.py, backend/app/main.py e backend/app/routers/payments.py: endpoints `GET /v1/packages`, `POST /v1/payments` (Pix com QR/copia-e-cola e Cartão, idempotente por `idempotency_key`), `GET /v1/payments` (histórico) e `POST /v1/webhooks/mercadopago` (HMAC 401 se inválido, idempotente por `provider_payment_id`, credita em `approved` com `credit_ledger.reason='purchase'` + recibo por e-mail, debita em `refunded` até zero sem ficar negativo).
- backend/tests/test_fase_b_payments.py: testes unitários de centavos/serialização HTTP + aceite completo em sandbox.

TESTES:
cd backend; .\.venv\Scripts\pytest.exe -q
..................................................                       [100%]
50 passed in 16.42s

ACEITE:
cd backend; .\.venv\Scripts\pytest.exe -v tests\test_fase_b_payments.py
============================= test session starts =============================
platform win32 -- Python 3.14.0, pytest-9.2.0, pluggy-1.7.0 -- C:\Users\rober\.gemini\antigravity\scratch\vidmotion\backend\.venv\Scripts\python.exe
cachedir: .pytest_cache
rootdir: C:\Users\rober\.gemini\antigravity\scratch\vidmotion\backend
configfile: pyproject.toml
plugins: anyio-4.16.0, asyncio-1.5.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=None, asyncio_default_test_loop_scope=function
collecting ... collected 3 items

tests/test_fase_b_payments.py::test_cents_to_decimal_str_never_uses_float PASSED [ 33%]
tests/test_fase_b_payments.py::test_mercadopago_http_client_serializes_exact_cents_and_parses_pix PASSED [ 66%]
tests/test_fase_b_payments.py::test_acceptance_fase_b_pix_webhook_idempotency_hmac_and_refund_floor_zero PASSED [100%]

============================== 3 passed in 0.58s ==============================

CUSTO: gpu_ms=0; crédito consumido=0 (sandbox: Pix aprovado creditou +50, duplicado +0, estorno debitou 20 -> saldo 0 nunca negativo, cartão aprovado +50).
PENDÊNCIAS:
- Configurar no Coolify quando for ativar cobrança real: `MERCADOPAGO_ACCESS_TOKEN`, `MERCADOPAGO_WEBHOOK_SECRET` e variáveis `SMTP_*` para recibos por e-mail.
- PARADA atingida após Fase B (tag ok-b). Próxima fase: Fase C — retenção e expurgo.
```
