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

- `GET /health` — Health check (`{"ok": true}`)
- `GET /playlists/:chatId` — Fetch channel playlist document
- `PUT /playlists/:chatId` — Upsert channel playlist document
- `DELETE /playlists/:chatId` — Delete channel playlist document
- `GET /state/channels` — Fetch persisted channel list & `removed_env`
- `PUT /state/channels` — Upsert persisted channel list & `removed_env`
