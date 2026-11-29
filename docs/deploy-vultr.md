# Deploying the Backend on a Vultr VPS (Hybrid Upgrade Stack)

This deployment upgrades the production backend from a 512 MB free-tier container (`legacy` `pypdf`) to an always-on **Vultr High-Frequency Compute VPS** running **full Docling + LlamaIndex `HybridChunker`** (`DOCUMENT_INGESTION_BACKEND=docling`), higher worker concurrency, and **Vultr Serverless Inference** fallback—while keeping **Neon PostgreSQL (`pgvector`)**, **Cloudflare R2**, **Cloudflare Workers AI** (GPU embeddings & reranking), and **Cloudflare Pages** (frontend + same-origin `/api/*` proxy) unchanged for maximum speed, zero data lock-in, and easy rollback.

## 1. Provision the Vultr VPS

- **Product:** Cloud Compute → **High Frequency** (or Optimized Cloud)
- **Specs:** **4 GB or 8 GB RAM** (~$24–$48/month; 8 GB gives comfortable headroom for concurrent Docling OCR + `HybridChunker` jobs)
- **Region:** **Seattle** (closest Vultr location to Neon `us-west-2`, minimizing database round-trip latency)
- **OS:** Ubuntu 24.04 LTS
- **Firewall:** Allow inbound TCP ports `22` (SSH), `80` (HTTP ACME challenge), and `443` (HTTPS).

## 2. Point DNS to the VPS

Create an `A` record for your API subdomain (for example `api.yourdomain.com`) pointing to your Vultr VPS public IPv4 address.

> If you use Cloudflare DNS, set the record to **DNS only (grey cloud)** initially so Caddy can obtain its TLS certificate directly, or use Full (Strict) once Caddy's cert is issued.

## 3. Install Docker & Configure Firewall on the VPS

SSH into the Vultr VPS and run:

```bash
sudo ufw allow 22/tcp
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
sudo ufw --force enable

curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker "$USER"
```

Log out and back in so the `docker` group takes effect.

## 4. Clone the Repo & Configure `.env`

```bash
git clone <your-repo-url> AI-Research-Assistant
cd AI-Research-Assistant
cp .env.vultr.example .env
```

Edit `.env` and fill in your real values:

- `API_DOMAIN=api.yourdomain.com`
- `DATABASE_URL` and `DATABASE_URL_UNPOOLED` (Neon pooled and direct URLs)
- `FRONTEND_URL` and `CORS_ORIGINS` (your Cloudflare Pages URL, e.g. `https://your-app.pages.dev`)
- `API_KEY_ENCRYPTION_SECRET` (strong random secret, 16+ characters)
- `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, and `GOOGLE_REDIRECT_URI=https://your-app.pages.dev/api/v1/auth/google/callback` (if Google sign-in is enabled)
- `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_BUCKET_NAME`, `R2_ENDPOINT_URL`
- `CLOUDFLARE_ACCOUNT_ID` and `CLOUDFLARE_API_TOKEN` (Workers AI `@cf/baai/bge-m3` + `@cf/baai/bge-reranker-base`)
- `GEMINI_API_KEY`, `GROQ_API_KEY`, `VULTR_API_KEY` (with `VULTR_MODEL_NAME=deepseek-v4.1-flash-1017`), and `OPENROUTER_API_KEY`

### Finding sources online (optional but recommended)

| Variable | Suggested value | What it does |
|---|---|---|
| `DISCOVERY_MAILTO` | a real contact email | Sent to OpenAlex and Crossref so requests go to their faster, more reliable "polite" pool. |
| `OPENALEX_API_KEY` | free key from openalex.org | Without a key, every app on the same server IP shares a small daily OpenAlex allowance. If the key is rejected, the search quietly tries again without it. |
| `DISCOVERY_SEMANTIC_SCHOLAR_ENABLED` / `DISCOVERY_EUROPE_PMC_ENABLED` | `true` | Two more free paper search services. Europe PMC covers PubMed and many free full texts; Semantic Scholar covers most fields. |
| `SEMANTIC_SCHOLAR_API_KEY` | optional free key | Without it Semantic Scholar shares a small allowance and is often busy; the search then simply skips it for a while. |
| `YOUTUBE_PROXY_URL` | optional | A proxy used only for YouTube links. YouTube often blocks transcript requests from cloud servers; without a proxy, users get a clear message to upload the video/audio or a transcript file instead. |
| `PROJECT_DISCOVERY_SOURCE_LIMIT` | `3` | How many online sources a project question reads before answering. Higher values make "Finding sources" slower. |
| `DISCOVERY_PDF_PARSER` | `fast` | `fast` reads papers found online with the light PDF reader (seconds, no OCR). `full` uses the same parser as uploads (much slower on a small server). |
| `DISCOVERY_PDF_MAX_PAGES` | `30` | With the fast reader, only the first pages of very long papers are read. |

Search results are ranked by citations, how recent the paper is, and whether it was published in a named peer-reviewed venue. Homework, essay and document-sharing sites and known predatory publishers are skipped. Wikipedia and news are only used as background.

Answers built on online sources are written as a structured report (overview, key findings, how the sources compare, limitations) of about 350-650 words (600-1000 for deep research). Keep `GENERATION_MAX_NEW_TOKENS` at `2048` on the server so these reports are not cut short; the app asks for at least 1536 output tokens for reports and up to 1024 for follow-ups.

If one search service is rate-limited (HTTP 429/503), it is paused for a short while and the other services are used, so a search still returns results.

## 5. Build & Start Backend + Caddy TLS

```bash
docker compose --env-file .env -f deploy/vultr/docker-compose.yml up -d --build
```

Verify container startup and migrations:

```bash
docker compose --env-file .env -f deploy/vultr/docker-compose.yml logs -f backend caddy
```

The `backend` container automatically runs `alembic upgrade head`, starts Uvicorn with `--proxy-headers`, and persists Docling/HuggingFace tokenizer caches in the `hf_cache` volume so restarts stay fast.

### Optional: run background jobs in a separate worker

By default the backend runs uploads and research in background threads inside the web process. On a small VPS a long Docling parse can then slow down normal requests. You can move that work to its own container:

1. In `.env`, set `WORKER_ENABLED=false` so the web process stops picking up jobs itself.
2. Start the stack with the `worker` profile:
   ```bash
   docker compose --env-file .env -f deploy/vultr/docker-compose.yml --profile worker up -d --build
   ```
3. Check it is running: `docker compose -f deploy/vultr/docker-compose.yml logs -f worker`.

Both containers share the same database queue, so jobs are never run twice. To go back, stop the worker and set `WORKER_ENABLED=true` again. Note: live websocket updates are only sent from the web process; the progress and document pages also refresh on their own, so status still updates when the worker is used.

## 6. Point Cloudflare Pages to Your Vultr Backend

In **Cloudflare Pages → Settings → Environment variables** (Production & Preview):

| Variable | Value |
|---|---|
| `VITE_API_BASE_URL` | `/api/v1` |
| `BACKEND_ORIGIN` | `https://api.yourdomain.com` |

Trigger a Cloudflare Pages redeploy if `BACKEND_ORIGIN` changed. See [deploy-cloudflare-pages.md](deploy-cloudflare-pages.md) for proxy details.

## 7. Post-Deploy Verification

1. **Readiness check:**
   ```bash
   curl https://api.yourdomain.com/api/v1/health/ready
   ```
   Confirm `database`, `pgvector`, and `llm_router` (`gemini,groq,vultr,openrouter`) report healthy.
2. **Proxy check:** Open `https://your-app.pages.dev/api/v1/health` in a browser.
3. **Docling ingestion check:** Upload a multi-column PDF or PDF with tables and confirm it finishes indexing cleanly with preserved Markdown tables/section headings.
4. **Vultr fallback check:** Select **Vultr** (`deepseek-v4.1-flash-1017`) in the model selector or run a query and verify grounded `[S#]` citations return cleanly.
5. **WebSocket presence check:** Open a shared project or research run in two tabs/browsers and verify live presence & status updates work over `wss://`.

## 8. 5-Minute Rollback to Free-Tier Hosting

Because your database (Neon), object storage (Cloudflare R2), and frontend (Cloudflare Pages) stay outside Vultr:
1. Change `BACKEND_ORIGIN` in Cloudflare Pages back to your previous backend URL (e.g. Render/Northflank).
2. Tear down the Vultr VPS before your credit expiration (`2027-05-26`) if you do not want ongoing monthly charges.
