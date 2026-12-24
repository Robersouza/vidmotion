# VidMotion — Fase 1 (Contas, Upload, Fila e Storage)

Fundação completa e testável para criação de contas, upload higienizado de fotos diretamente para object storage S3-compatível (Backblaze B2), fila assíncrona com Redis + `arq` e acompanhamento em tempo real via SSE.

Na **Fase 1**, nenhuma mídia é gerada: os jobs são enfileirados em `arq` e permanecem no status `queued`.

---

## Arquitetura e Infraestrutura

Alvo de produção: VPS **4 vCPU / 16 GB RAM / 200 GB NVMe / Ubuntu 24.04**, sem GPU e sem modelos locais, orquestrado via **Docker Compose no Coolify**.

| Serviço | Rede | Domínio público | Limite de memória | Healthcheck |
| --- | --- | --- | --- | --- |
| `web` (Next.js 15 App Router) | `frontend` | Sim (`3000`) | 512 MB | `GET /api/health` |
| `api` (FastAPI + Python 3.12) | `frontend`, `backend` | Sim (`8000`) | 512 MB | `GET /health` |
| `worker` (`arq app.worker.WorkerSettings`, `max_jobs=4`) | `backend` | Não | 512 MB | `python -m app.healthcheck_worker` (Redis + heartbeat + `ffmpeg`) |
| `postgres` (PostgreSQL 16) | `backend` | Não | 1 GB | `pg_isready` |
| `redis` (`maxmemory 512mb allkeys-lru`) | `backend` | Não | 512 MB | `redis-cli ping` |

- **Mídia nunca toca o disco local**: uploads são lidos em memória (limite estrito de 12 MB), validados/transpostos com Pillow sem EXIF e gravados diretamente no bucket Backblaze B2 via `boto3`.
- **URLs assinadas de 15 min**: listagem e detalhe de jobs geram URLs `GET` pré-assinadas (`SigV4`, `ExpiresIn=900`).
- **Logs JSON e Sentry**: `api` e `worker` emitem logs JSON estruturados em `stdout` e inicializam o Sentry quando `SENTRY_DSN` é definido (`send_default_pii=False`).

---

## Deploy na VPS via Coolify (GitHub)

1. **Hardening inicial da VPS (Ubuntu 24.04)** — após garantir sua chave SSH em `authorized_keys`:
   ```bash
   sudo bash infra/vps-harden.sh
   ```
2. **Crie o recurso no Coolify**:
   - **New Resource → Public/Private Git Repository** apontando para `https://github.com/Robersouza/vidmotion.git` (branch `main`).
   - **Build Pack**: `Docker Compose`.
   - **Docker Compose Location**: `/docker-compose.yml` (padrão).
3. **Atribua domínios apenas aos dois serviços públicos** (o Coolify exibe automaticamente `web` na porta `3000` e `api` na porta `8000` via `SERVICE_FQDN_WEB_3000` e `SERVICE_FQDN_API_8000`):
   - `web`: `https://app.seudominio.com`
   - `api`: `https://api.seudominio.com`
   - `worker`, `postgres` e `redis` permanecem sem domínio e sem portas expostas.
4. **Configure as variáveis de ambiente no Coolify** (use [.env.example](.env.example) como referência):
   - **Obrigatórias (Backblaze B2 + Cookie)**:
     - `S3_ENDPOINT_URL` (ex.: `https://s3.us-west-004.backblazeb2.com`)
     - `S3_REGION` (ex.: `us-west-004`)
     - `S3_BUCKET` (ex.: `vidmotion-media`)
     - `S3_ACCESS_KEY_ID`
     - `S3_SECRET_ACCESS_KEY`
     - `COOKIE_DOMAIN` (ex.: `.seudominio.com`, ou `.1.2.3.4.sslip.io` se estiver usando subdomínios `sslip.io`)
   - **Automáticas no Coolify** (ou personalizáveis):
     - `SERVICE_PASSWORD_POSTGRES`, `SERVICE_PASSWORD_REDIS` e `SERVICE_PASSWORD_SECRETKEY` são geradas automaticamente pelo Coolify (o backend faz URL-encoding seguro das senhas ao montar `DATABASE_URL` e `REDIS_URL`).
     - `SERVICE_URL_WEB_3000` alimenta `CORS_ORIGINS` na `api` e `SERVICE_URL_API_8000` alimenta `API_PUBLIC_URL` no `web` em runtime (sem depender de rebuild).
   - **Opcional**: `SENTRY_DSN` e `NEXT_PUBLIC_SENTRY_DSN`.
5. **Deploy** e validação dos 7 critérios de aceite:
   ```bash
   curl -i https://api.seudominio.com/health
   python scripts/verify_acceptance.py --api-url https://api.seudominio.com
   ```

---

## Execução Local com Docker Compose

O arquivo `docker-compose.override.yml` é mesclado automaticamente no `docker compose up` local, expondo `127.0.0.1:3000` (`web`) e `127.0.0.1:8000` (`api`) com `COOKIE_SECURE=false`.

1. Copie `.env.example` para `.env`, ajuste `COOKIE_SECURE=false`, deixe `COOKIE_DOMAIN=` vazio, `API_PUBLIC_URL=http://localhost:8000`, `CORS_ORIGINS=http://localhost:3000` e preencha as credenciais S3/B2.
2. Suba os 5 serviços:
   ```bash
   docker compose up -d --build
   ```
3. Verifique:
   ```bash
   curl -i http://localhost:8000/health
   python scripts/verify_acceptance.py --api-url http://localhost:8000
   ```

---

## Endpoints

| Método | Rota | Descrição |
| --- | --- | --- |
| `POST` | `/v1/auth/register` | Cria conta (`email`, `password` mínimo 10 chars, Argon2id) e abre sessão |
| `POST` | `/v1/auth/login` | Autentica usuário e emite cookies `vidmotion_session` e `vidmotion_csrf` |
| `POST` | `/v1/auth/logout` | Encerra sessão no Redis e limpa cookies (requer CSRF) |
| `GET` | `/v1/me` | Retorna `{id, email, credits}` do usuário autenticado |
| `POST` | `/v1/uploads` | Multipart `file` (`jpeg/png/webp`, ≤ 12 MB, lado menor ≥ 512px, sem EXIF, `uuid4.ext`) → `{key}` (10/h/usuário, requer CSRF) |
| `POST` | `/v1/jobs` | `{source_key}` → `{job_id}` em `queued` e enfileirado no `arq` (5/h/usuário, requer CSRF) |
| `GET` | `/v1/jobs` | Lista paginada (`page`, `limit`, `cursor`) com URLs assinadas de 15 min |
| `GET` | `/v1/jobs/{id}` | Detalhes de um job do usuário autenticado |
| `DELETE` | `/v1/jobs/{id}` | Remove objeto no bucket S3 e a linha no PostgreSQL (requer CSRF) |
| `GET` | `/v1/jobs/{id}/events` | Stream SSE (`text/event-stream`) com atualizações de status em tempo real |
| `GET` | `/health` | Verifica conectividade com PostgreSQL e Redis (`200` ou `503`) |

---

## Testes Automatizados (Sem Docker)

```bash
# Backend
cd backend
python -m venv .venv
.venv/Scripts/activate   # ou source .venv/bin/activate
pip install -e ".[dev]"
pytest -v

# Frontend
cd ../frontend
npm install
npm run typecheck
npm run build
```
