# TGStream Cloudflare Worker MongoDB Bridge

Use this Cloudflare Worker as an HTTPS bridge between TGStream (for example on Termux) and MongoDB Atlas.

## One-Click Deploy (No CLI Needed)

[![Deploy to Cloudflare Workers](https://deploy.workers.cloudflare.com/button)](https://deploy.workers.cloudflare.com/?url=https://github.com/Arctixgh/TGStream/tree/main/cf-worker)

During the Cloudflare popup setup, enter:
- `MONGODB_URI` — your non-SRV `mongodb://...` Atlas connection string
- `DB_BRIDGE_TOKEN` — any strong random secret token

## 1. Or Deploy via CLI

```bash
cd cf-worker
npm install
npx wrangler login
```

Set your MongoDB connection string and a random bearer token as Worker secrets:

> **Tip for MongoDB Atlas:** Use the **standard non-SRV** connection string (`mongodb://user:pass@shard-00-00.xxx.mongodb.net:27017,shard-00-01.xxx.mongodb.net:27017,shard-00-02.xxx.mongodb.net:27017/?ssl=true&replicaSet=...&authSource=admin`) rather than `mongodb+srv://` to avoid SRV DNS issues inside Workers.

```bash
npx wrangler secret put MONGODB_URI
npx wrangler secret put DB_BRIDGE_TOKEN
npx wrangler deploy
```

## 2. Configure TGStream (`.env`)

```env
DB_MODE=bridge
DB_BRIDGE_URL=https://tgstream-db-bridge.<your-subdomain>.workers.dev
DB_BRIDGE_TOKEN=<the-same-token-you-set-above>
DB_NAME=tgstream
```

## Endpoints

- `GET /health` — Shallow health check (`{"ok": true, "service": "tgstream-db-bridge"}`)
- `GET /health?deep=1` — Authenticated deep health check (pings MongoDB and reports latency)
- `GET /playlists` — List all playlist documents (supports optional `?limit=1..500&offset=0` pagination)
- `GET /playlists/:chatId` — Fetch channel playlist document
- `PUT /playlists/:chatId` — Upsert channel playlist document (supports atomic `X-Sync-Version`)
- `DELETE /playlists/:chatId` — Delete channel playlist document (supports atomic `X-Sync-Version`)
- `GET /state/:key` — Fetch persisted state document (e.g. `/state/channels`)
- `PUT /state/:key` — Upsert persisted state document (supports atomic `X-Sync-Version`)
- `POST /batch` — Bulk upsert `playlists` and `state` entries (default max `500` items, configurable via `MAX_BATCH_SIZE`)

## Security & Testing

- `DB_BRIDGE_TOKEN` is **required** (fail-closed: missing or empty tokens return `401 Unauthorized`).
- Enforces a 1 MB byte-based JSON payload limit, blocks MongoDB operator injection (`$`, `\0`), prototype pollution keys, and internal `_id` / `_sync_version` overrides, and restricts `?db=` access to the configured `DB_NAME`.
- Run local unit tests with:
  ```bash
  cd cf-worker
  npm test
  ```
