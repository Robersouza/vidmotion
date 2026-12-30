# Checkpoint — Fase A (gate local de idade)

```
FASE: A — gate local de idade
MUDANÇAS:
- backend/app/ml/__init__.py: exporta AgeEstimate, estimate_age e constantes de limiar.
- backend/app/ml/age_gate.py: implementa estimate_age(image_bytes) -> AgeEstimate usando InsightFace buffalo_l (módulos detection + genderage), timeout (30s) e semáforo de concorrência, aplicando age < 22 -> PermanentError("underage"), face_px < 160 -> PermanentError("bad_image") e score < 0.5 -> PermanentError("bad_image"), sem logar imagem ou base64.
- backend/app/config.py: adiciona EDIT_PROVIDER (default "runpod"), AGE_GATE_ENABLED e AGE_GATE_TIMEOUT_SECONDS.
- backend/app/redis_client.py: adiciona mark_age_gate_rejected / get_age_gate_rejected por sha256 para nunca retentar input já rejeitado.
- backend/app/deps.py e backend/app/main.py: injeta dependência get_age_gate no app FastAPI.
- backend/app/routers/jobs.py: executa age_gate antes de reservar crédito, grava estimated_age no Job e falha imediatamente (failed/underage ou failed/bad_image) com 0 créditos retidos e sem enfileirar no arq; bloqueia reenvios do mesmo hash sem rechamar o detector.
- backend/tests/conftest.py: desabilita age_gate_enabled nos testes legados de JPEG sintético sem rosto.
- backend/tests/test_fase_a_age_gate.py: cobre as 5 fixtures (3 idades conhecidas: 11, 21.5, 29; 1 face pequena 120px; 1 score baixo 0.35), default EDIT_PROVIDER=runpod e o teste de aceite completo.

TESTES:
cd backend; .\.venv\Scripts\pytest.exe -q
...............................................                          [100%]
47 passed in 21.26s

ACEITE:
cd backend; .\.venv\Scripts\pytest.exe -v tests\test_fase_a_age_gate.py
============================= test session starts =============================
platform win32 -- Python 3.14.0, pytest-9.2.0, pluggy-1.7.0 -- C:\Users\rober\.gemini\antigravity\scratch\vidmotion\backend\.venv\Scripts\python.exe
cachedir: .pytest_cache
rootdir: C:\Users\rober\.gemini\antigravity\scratch\vidmotion\backend
configfile: pyproject.toml
plugins: anyio-4.16.0, asyncio-1.5.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=None, asyncio_default_test_loop_scope=function
collecting ... collected 3 items

tests/test_fase_a_age_gate.py::test_edit_provider_defaults_to_runpod PASSED [ 33%]
tests/test_fase_a_age_gate.py::test_age_gate_unit_fixtures PASSED        [ 66%]
tests/test_fase_a_age_gate.py::test_acceptance_child_photo_fails_underage_without_holding_credits_or_retrying PASSED [100%]

============================== 3 passed in 1.27s ==============================

CUSTO: gpu_ms=0 (execução local/CPU em teste unitário); crédito consumido=0 (job underage morreu em failed/underage com credits_held=0 e saldo intacto em 20).
PENDÊNCIAS:
- Em produção no container `api`, instalar `insightface` + `onnxruntime` (ou executar o gate em worker com buffalo_l/genderage pré-baixado) se `AGE_GATE_ENABLED=true` rodar fora da imagem GPU.
- PARADA atingida conforme regra 2. Aguardando instrução para próximos passos.
```
