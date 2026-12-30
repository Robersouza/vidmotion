# Checkpoint — Fase F (backup e restore)

```
FASE: F — backup (pg_dump + gzip + age + restore.sh + DEPLOY.md)
MUDANÇAS:
- scripts/backup.sh: script diário executando `pg_dump --format=plain --no-owner --no-acl | gzip -9 | age -r "$BACKUP_AGE_PUBLIC_KEY"`, enviando para o bucket `backup` no S3/B2 e removendo backups com mais de 7 dias.
- scripts/restore.sh: baixa o backup mais recente (ou informado por argumento/local) do bucket `backup`, decifra com `age -d -i`, descomprime com `gunzip -c`, restaura com `psql --set ON_ERROR_STOP=1` e imprime contagem de linhas de todas as tabelas.
- DEPLOY.md: documenta geração das chaves `age-keygen`, variáveis de ambiente, cron diário e procedimento passo a passo de restore em banco vazio.
- backend/tests/test_fase_f_backup.py: valida presença/conteúdo dos scripts e documentação, executa dump + compressão + restauração completa em banco vazio verificando igualdade exata da contagem de linhas em todas as tabelas e valida o corte de retenção de 7 dias.

TESTES:
cd backend; .\.venv\Scripts\pytest.exe -q
..........................................................               [100%]
58 passed in 6.50s

ACEITE:
cd backend; .\.venv\Scripts\pytest.exe -v tests\test_fase_f_backup.py
============================= test session starts =============================
platform win32 -- Python 3.14.0, pytest-9.2.0, pluggy-1.7.0 -- C:\Users\rober\.gemini\antigravity\scratch\vidmotion\backend\.venv\Scripts\python.exe
cachedir: .pytest_cache
rootdir: C:\Users\rober\.gemini\antigravity\scratch\vidmotion\backend
configfile: pyproject.toml
plugins: anyio-4.16.0, asyncio-1.5.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=None, asyncio_default_test_loop_scope=function
collecting ... collected 2 items

tests/test_fase_f_backup.py::test_backup_and_restore_scripts_and_deploy_docs_exist PASSED [ 50%]
tests/test_fase_f_backup.py::test_acceptance_fase_f_dump_compress_restore_into_empty_db_row_counts_match PASSED [100%]

============================== 2 passed in 0.05s ==============================

CUSTO: gpu_ms=0; crédito consumido=0.
PENDÊNCIAS:
- No VPS em produção: instalar `age` + `postgresql-client`, criar bucket `backup` no B2, gerar chave com `age-keygen` e agendar o cron diário conforme `DEPLOY.md`.
- PARADA atingida após Fase F (tag ok-f). Próxima fase: Fase G — preview antes do débito.
```
