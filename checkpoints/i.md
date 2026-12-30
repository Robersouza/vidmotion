# Checkpoint — Fase I (áudio — audio_beds + mix no worker)

```
FASE: I — áudio (`audio_beds`, upload admin, mix no worker com `-shortest` e fade 0.5s)
MUDANÇAS:
- backend/alembic/versions/20261230_0012_audio_beds.py e backend/app/models.py: cria tabela `audio_beds (id, template_id, key, is_active)` e ORM model `AudioBed`.
- backend/app/audio_mix.py: implementa `build_audio_mix_command` (`-stream_loop -1`, `afade=t=in:st=0:d=0.50,afade=t=out:st=...,d=0.50`, `-shortest`) e `mix_audio_bed_nonblocking` (em caso de erro, loga aviso e devolve o vídeo original sem bloquear o job).
- backend/app/routers/admin.py: adiciona `POST /v1/admin/templates/{template_id}/audio-bed` (upload MP3/WAV/M4A/OGG no B2) e `GET /v1/admin/audio-beds`.
- backend/app/pipeline.py: aplica mix não-bloqueante quando o template do job possui um `AudioBed` ativo.
- backend/tests/test_fase_i_audio.py: testa comando ffmpeg (loop, `-shortest`, fade 0.5s), aceite com 3 clipes mixados + 1 job com falha no mixer entregando o vídeo original sem bloquear.

TESTES:
cd backend; .\.venv\Scripts\pytest.exe -q
................................................................         [100%]
64 passed in 20.96s

ACEITE:
cd backend; .\.venv\Scripts\pytest.exe -v tests\test_fase_i_audio.py
============================= test session starts =============================
platform win32 -- Python 3.14.0, pytest-9.2.0, pluggy-1.7.0 -- C:\Users\rober\.gemini\antigravity\scratch\vidmotion\backend\.venv\Scripts\python.exe
cachedir: .pytest_cache
rootdir: C:\Users\rober\.gemini\antigravity\scratch\vidmotion\backend
configfile: pyproject.toml
plugins: anyio-4.16.0, asyncio-1.5.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=None, asyncio_default_test_loop_scope=function
collecting ... collected 2 items

tests/test_fase_i_audio.py::test_build_audio_mix_command_has_loop_shortest_and_half_second_fades PASSED [ 50%]
tests/test_fase_i_audio.py::test_acceptance_fase_i_three_clips_with_audio_bed_and_nonblocking_failure PASSED [100%]

============================== 2 passed in 1.09s ==============================

CUSTO: gpu_ms=0; crédito consumido=40 (4 jobs de template no teste; mix de áudio roda em CPU no worker sem custo extra de GPU).
PENDÊNCIAS:
- PARADA atingida após Fase I (tag ok-i). Próxima fase: Fase J — multi-seed (`SEED_COUNT`, `discarded_key`).
```
