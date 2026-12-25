import { MongoClient } from "mongodb";

const MAX_BODY_BYTES = 1024 * 1024; // 1 MB limit
const RESERVED_DBS = new Set(["admin", "local", "config"]);

function resolveDbName(url, env) {
  const raw = (url.searchParams.get("db") || env.DB_NAME || "tgstream").trim() || "tgstream";
  if (!/^[a-zA-Z0-9_-]{1,64}$/.test(raw) || RESERVED_DBS.has(raw.toLowerCase())) {
    return { error: "Invalid database name" };
  }
  return { dbName: raw };
}

async function createClient(env) {
  if (!env.MONGODB_URI) {
    throw new Error("MONGODB_URI secret is not configured");
  }
  const client = new MongoClient(env.MONGODB_URI, {
    serverSelectionTimeoutMS: 8000,
    connectTimeoutMS: 8000,
  });
  await client.connect();
  return client;
}

function parseSyncVersion(request) {
  const raw = request.headers.get("X-Sync-Version");
  if (!raw) {
    return null;
  }
  const num = Number(raw);
  if (!Number.isSafeInteger(num) || num < 0) {
    return null;
  }
  return num;
}

function jsonResponse(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json; charset=utf-8" },
  });
}

function isAuthorized(request, env) {
  const expected = (env.DB_BRIDGE_TOKEN || "").trim();
  if (!expected) {
    return true;
  }
  const auth = request.headers.get("Authorization") || "";
  if (!auth.startsWith("Bearer ")) {
    return false;
  }
  const provided = auth.slice("Bearer ".length).trim();
  if (provided.length !== expected.length) {
    return false;
  }
  let diff = 0;
  for (let i = 0; i < expected.length; i += 1) {
    diff |= expected.charCodeAt(i) ^ provided.charCodeAt(i);
  }
  return diff === 0;
}

function hasUnsafeKeys(value) {
  if (Array.isArray(value)) {
    return value.some(hasUnsafeKeys);
  }
  if (value && typeof value === "object") {
    for (const [k, v] of Object.entries(value)) {
      if (k.startsWith("$") || k.includes("\0") || k === "_id") {
        return true;
      }
      if (hasUnsafeKeys(v)) {
        return true;
      }
    }
  }
  return false;
}

async function readJsonBody(request) {
  const contentLength = Number(request.headers.get("Content-Length") || 0);
  if (contentLength > MAX_BODY_BYTES) {
    return { error: "Payload too large", status: 413 };
  }
  const raw = await request.text();
  if (raw.length > MAX_BODY_BYTES) {
    return { error: "Payload too large", status: 413 };
  }
  let parsed;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return { error: "Invalid JSON payload", status: 400 };
  }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    return { error: "JSON body must be an object", status: 400 };
  }
  if (hasUnsafeKeys(parsed)) {
    return { error: "Disallowed key in JSON payload", status: 400 };
  }
  return { data: parsed };
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const path = url.pathname.replace(/\/+$/, "") || "/";

    if (request.method === "GET" && path === "/health") {
      const deep = url.searchParams.get("deep");
      if (deep !== "1" && deep !== "true") {
        return jsonResponse({ ok: true, service: "tgstream-db-bridge" });
      }
      if (!isAuthorized(request, env)) {
        return jsonResponse({ ok: false, error: "Unauthorized" }, 401);
      }
      let client = null;
      const started = Date.now();
      try {
        const resolved = resolveDbName(url, env);
        if (resolved.error) {
          return jsonResponse({ ok: false, error: resolved.error }, 400);
        }
        client = await createClient(env);
        const ping = await client.db(resolved.dbName).command({ ping: 1 });
        return jsonResponse({
          ok: true,
          service: "tgstream-db-bridge",
          db: resolved.dbName,
          ping,
          elapsedMs: Date.now() - started,
        });
      } catch (err) {
        return jsonResponse(
          { ok: false, error: err instanceof Error ? err.message : "Health check failed" },
          500
        );
      } finally {
        if (client) {
          await client.close().catch(() => {});
        }
      }
    }

    if (!isAuthorized(request, env)) {
      return jsonResponse({ ok: false, error: "Unauthorized" }, 401);
    }

    let client = null;
    try {
      const resolved = resolveDbName(url, env);
      if (resolved.error) {
        return jsonResponse({ ok: false, error: resolved.error }, 400);
      }
      client = await createClient(env);
      const db = client.db(resolved.dbName);

      // GET /playlists
      if (path === "/playlists") {
        if (request.method !== "GET") {
          return jsonResponse({ ok: false, error: "Method not allowed" }, 405);
        }
        const docs = await db
          .collection("playlists")
          .find({}, { projection: { _id: 0, _sync_version: 0 } })
          .toArray();
        return jsonResponse({ ok: true, data: docs });
      }

      // POST /batch
      if (path === "/batch") {
        if (request.method !== "POST") {
          return jsonResponse({ ok: false, error: "Method not allowed" }, 405);
        }
        const body = await readJsonBody(request);
        if (body.error) {
          return jsonResponse({ ok: false, error: body.error }, body.status);
        }
        const playlists = Array.isArray(body.data.playlists) ? body.data.playlists : [];
        const states = Array.isArray(body.data.state) ? body.data.state : [];

        let upsertedPlaylists = 0;
        if (playlists.length > 0) {
          const ops = [];
          for (const item of playlists) {
            if (!item || typeof item.chat_id !== "number" || !Number.isInteger(item.chat_id)) {
              return jsonResponse({ ok: false, error: "Invalid chat_id in batch playlists" }, 400);
            }
            if (!item.data || typeof item.data !== "object" || Array.isArray(item.data)) {
              return jsonResponse({ ok: false, error: "Invalid data in batch playlists" }, 400);
            }
            ops.push({
              replaceOne: {
                filter: { _id: item.chat_id },
                replacement: { _id: item.chat_id, ...item.data },
                upsert: true,
              },
            });
          }
          await db.collection("playlists").bulkWrite(ops, { ordered: false });
          upsertedPlaylists = ops.length;
        }

        let upsertedState = 0;
        if (states.length > 0) {
          const ops = [];
          for (const item of states) {
            if (!item || typeof item.key !== "string" || !/^[a-zA-Z0-9_-]+$/.test(item.key)) {
              return jsonResponse({ ok: false, error: "Invalid key in batch state" }, 400);
            }
            if (!item.data || typeof item.data !== "object" || Array.isArray(item.data)) {
              return jsonResponse({ ok: false, error: "Invalid data in batch state" }, 400);
            }
            ops.push({
              replaceOne: {
                filter: { _id: item.key },
                replacement: { _id: item.key, ...item.data },
                upsert: true,
              },
            });
          }
          await db.collection("app_state").bulkWrite(ops, { ordered: false });
          upsertedState = ops.length;
        }

        return jsonResponse({ ok: true, upsertedPlaylists, upsertedState });
      }

      // /playlists/:chatId
      const playlistMatch = path.match(/^\/playlists\/(-?\d+)$/);
      if (playlistMatch) {
        const chatId = Number(playlistMatch[1]);
        const col = db.collection("playlists");

        if (request.method === "GET") {
          const doc = await col.findOne({ _id: chatId }, { projection: { _id: 0, _sync_version: 0 } });
          return jsonResponse({ ok: true, data: doc || null });
        }

        if (request.method === "PUT") {
          const body = await readJsonBody(request);
          if (body.error) {
            return jsonResponse({ ok: false, error: body.error }, body.status);
          }
          const syncVersion = parseSyncVersion(request);
          if (syncVersion !== null) {
            const existing = await col.findOne({ _id: chatId }, { projection: { _sync_version: 1 } });
            if (existing && typeof existing._sync_version === "number" && existing._sync_version > syncVersion) {
              return jsonResponse({ ok: true, skipped: "stale" });
            }
          }
          const replacement =
            syncVersion !== null
              ? { _id: chatId, _sync_version: syncVersion, ...body.data }
              : { _id: chatId, ...body.data };
          await col.replaceOne({ _id: chatId }, replacement, { upsert: true });
          return jsonResponse({ ok: true });
        }

        if (request.method === "DELETE") {
          const syncVersion = parseSyncVersion(request);
          if (syncVersion !== null) {
            const existing = await col.findOne({ _id: chatId }, { projection: { _sync_version: 1 } });
            if (existing && typeof existing._sync_version === "number" && existing._sync_version > syncVersion) {
              return jsonResponse({ ok: true, skipped: "stale" });
            }
          }
          await col.deleteOne({ _id: chatId });
          return jsonResponse({ ok: true });
        }

        return jsonResponse({ ok: false, error: "Method not allowed" }, 405);
      }

      // /state/:key (e.g. /state/channels)
      const stateMatch = path.match(/^\/state\/([a-zA-Z0-9_-]+)$/);
      if (stateMatch) {
        const key = stateMatch[1];
        const col = db.collection("app_state");

        if (request.method === "GET") {
          const doc = await col.findOne({ _id: key }, { projection: { _id: 0, _sync_version: 0 } });
          return jsonResponse({ ok: true, data: doc || null });
        }

        if (request.method === "PUT") {
          const body = await readJsonBody(request);
          if (body.error) {
            return jsonResponse({ ok: false, error: body.error }, body.status);
          }
          const syncVersion = parseSyncVersion(request);
          if (syncVersion !== null) {
            const existing = await col.findOne({ _id: key }, { projection: { _sync_version: 1 } });
            if (existing && typeof existing._sync_version === "number" && existing._sync_version > syncVersion) {
              return jsonResponse({ ok: true, skipped: "stale" });
            }
          }
          const replacement =
            syncVersion !== null
              ? { _id: key, _sync_version: syncVersion, ...body.data }
              : { _id: key, ...body.data };
          await col.replaceOne({ _id: key }, replacement, { upsert: true });
          return jsonResponse({ ok: true });
        }

        return jsonResponse({ ok: false, error: "Method not allowed" }, 405);
      }

      return jsonResponse({ ok: false, error: "Not found" }, 404);
    } catch (err) {
      return jsonResponse(
        { ok: false, error: err instanceof Error ? err.message : "Internal error" },
        500
      );
    } finally {
      if (client) {
        await client.close().catch(() => {});
      }
    }
  },
};
