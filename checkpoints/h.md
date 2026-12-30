# Checkpoint — Fase H (checklist de frame e QC bloqueante)

```
FASE: H — checklist de frame e QC bloqueante
MUDANÇAS:
- backend/alembic/versions/20261230_0011_qc_face_distance.py: nova revisão adicionando coluna `jobs.face_distance`.
- backend/app/models.py, backend/app/schemas.py, backend/app/config.py e backend/app/routers/jobs.py: expõe `face_distance` no `Job` e adiciona flag `QC_ENABLED`.
- backend/app/ml/frame_checklist.py: implementa `frame_checklist` validando cosseno < 0.40, Laplaciano > 120, lado menor >= 768px e margem CLIP > 0.08.
- backend/app/ml/qc.py: implementa `evaluate_video_qc` amostrando frames 10/40/70 contra o embedding de referência (`> 0.45` falha QC).
- backend/app/ml/__init__.py: exporta utilitários de checklist e QC.
- backend/app/pipeline.py: integra `frame_checker` (regenera até 2x; 3ª falha -> `needs_review` + estorno) e `video_qc` (falha > 0.45 -> retenta `animated` uma vez com seed nova; 2ª falha -> `needs_review` + estorno + grava `face_distance`).
- backend/tests/test_fase_h_qc.py: testes unitários dos limiares + aceite com 3 jobs forçados a falhar terminando em `needs_review` com crédito devolvido e `face_distance` gravado.

TESTES:
cd backend; .\.venv\Scripts\pytest.exe -q
..............................................................           [100%]
62 passed in 19.55s

ACEITE:
cd backend; .\.venv\Scripts\pytest.exe -v tests\test_fase_h_qc.py
============================= test session starts =============================
platform win32 -- Python 3.14.0, pytest-9.2.0, pluggy-1.7.0 -- C:\Users\rober\.gemini\antigravity\scratch\vidmotion\backend\.venv\Scripts\python.exe
cachedir: .pytest_cache
rootdir: C:\Users\rober\.gemini\antigravity\scratch\vidmotion\backend
configfile: pyproject.toml
plugins: anyio-4.16.0, asyncio-1.5.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=None, asyncio_default_test_loop_scope=function
collecting ... collected 3 items

tests/test_fase_h_qc.py::test_frame_checklist_thresholds PASSED          [ 33%]
tests/test_fase_h_qc.py::test_video_qc_samples_frames_10_40_70 PASSED    [ 66%]
tests/test_fase_h_qc.py::test_acceptance_fase_h_three_qc_failing_jobs_end_in_needs_review_with_refund PASSED [100%]

============================== 3 passed in 1.01s ==============================

CUSTO: gpu_ms=0; crédito consumido=0 (os 3 jobs que falharam no QC tiveram estorno integral; saldo líquido no credit_ledger = 0).
PENDÊNCIAS:
- PARADA atingida após Fase H (tag ok-h). Próxima fase: Fase I — áudio (`audio_beds`, upload admin, mix no worker com `-shortest` e fade 0.5s).
```
