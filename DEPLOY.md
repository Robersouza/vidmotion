# DEPLOY.md — Produção, Backup e Restore (VidMotion)

## 1. Infraestrutura de Produção
- **VPS / Orquestração:** Coolify (`docker-compose.coolify.yml`) com 5 containers (`api`, `worker`, `web`, `postgres`, `redis`).
- **Storage de Mídia:** Backblaze B2 (`S3_BUCKET`, retenção automática `src` 30 dias / `out` 90 dias via cron diário no `worker`).
- **GPU Serverless:** RunPod Serverless (`VIDEO_PROVIDER=runpod`, `EDIT_PROVIDER=runpod`, escala para zero).

---

## 2. Backup Diário do PostgreSQL (`pg_dump` + `gzip` + `age`)

Os backups diários são comprimidos com `gzip`, cifrados assimetricamente com **`age`** e enviados ao bucket dedicado **`backup`** no Backblaze B2 com **retenção de 7 dias**.

### 2.1 Gerar o par de chaves `age` (uma única vez)
```bash
age-keygen -o vidmotion-backup.key
```
- Guarde o arquivo privado `vidmotion-backup.key` em cofre seguro (fora do servidor de produção).
- Copie a chave pública (`age1...`) para a variável de ambiente `BACKUP_AGE_PUBLIC_KEY`.

### 2.2 Variáveis de ambiente necessárias
```bash
DATABASE_URL=postgresql://vidmotion:<senha>@postgres:5432/vidmotion
BACKUP_AGE_PUBLIC_KEY=age1...
BACKUP_S3_BUCKET=backup
BACKUP_RETENTION_DAYS=7
S3_ENDPOINT_URL=https://s3.us-west-004.backblazeb2.com
S3_REGION=us-west-004
S3_ACCESS_KEY_ID=<key_id>
S3_SECRET_ACCESS_KEY=<app_key>
```

### 2.3 Agendamento diário (cron no VPS)
Execute diariamente às `04:00 UTC`:
```cron
0 4 * * * /opt/vidmotion/scripts/backup.sh >> /var/log/vidmotion-backup.log 2>&1
```
O script [`scripts/backup.sh`](scripts/backup.sh) executa:
1. `pg_dump --format=plain --no-owner --no-acl`
2. Compressão `gzip -9`
3. Cifragem `age -r "$BACKUP_AGE_PUBLIC_KEY"`
4. Upload para `backup/pg/vidmotion-YYYYMMDD-HHMMSS.sql.gz.age`
5. Expurgo automático de arquivos com mais de **7 dias**.

---

## 3. Procedimento de Restore (`scripts/restore.sh`)

Para restaurar o backup mais recente (ou um arquivo específico) em um banco **vazio**:

```bash
# 1. Criar banco vazio de destino
createdb -h localhost -U vidmotion vidmotion_restore

# 2. Restaurar o backup mais recente do bucket `backup`
export TARGET_DATABASE_URL="postgresql://vidmotion:<senha>@localhost:5432/vidmotion_restore"
export BACKUP_AGE_IDENTITY_FILE="/caminho/seguro/vidmotion-backup.key"
export BACKUP_S3_BUCKET="backup"
export S3_ENDPOINT_URL="https://s3.us-west-004.backblazeb2.com"
export S3_ACCESS_KEY_ID="<key_id>"
export S3_SECRET_ACCESS_KEY="<app_key>"

./scripts/restore.sh

# Ou restaurar um arquivo específico do bucket / local:
./scripts/restore.sh pg/vidmotion-20261230-040000.sql.gz.age
```

Ao final, `scripts/restore.sh` imprime a contagem de linhas de todas as tabelas do schema `public` para validação direta contra o banco de origem.

---

## 4. Escala e Redução de Custo no RunPod (Fase M)

- **Volume Persistente (Cache de Modelos):** anexe um **RunPod Network Volume** (80 GB) em `/runpod-volume` no endpoint Serverless (`HF_HOME=/runpod-volume/hf-cache`). Elimina o re-download de ~30 GB a cada cold start.
- **Keep-Warm Window (`KEEP_WARM_WINDOW=09:00-23:00`):** o cron horário `worker_sync_keep_warm` ajusta `workersMin=1` entre 09h e 23h (`KEEP_WARM_TZ=America/Sao_Paulo`) e `workersMin=0` na madrugada.
- **Batch de Seeds num Único Cold Start:** `RunPodVideoProvider.generate_video_batch` envia `seeds: [s1, s2]` em 1 requisição para evitar cold start duplicado em multi-seed.
- **Fila Prioritária por Plano:** usuários em plano alto (`pro`/`high`/`enterprise`) ou `admin` são enfileirados em `arq:queue:high`; plano padrão usa `arq:queue`.
- **Fallback Automático de `VIDEO_PROVIDER`:** configurar `VIDEO_PROVIDER=runpod` e `VIDEO_PROVIDER_FALLBACK=fal` aciona o fallback automaticamente após 2 falhas consecutivas do provedor primário.

