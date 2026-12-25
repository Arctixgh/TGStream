import { MongoClient } from "mongodb";
import { logEvent } from "./logger.js";

const RESERVED_DBS = new Set(["admin", "local", "config"]);
const DB_NAME_RE = /^[a-zA-Z0-9_-]{1,64}$/;

let cachedClient = null;
let cachedUri = null;
let connectingPromise = null;

export function resolveDbName(url, env) {
  const configured = (env?.DB_NAME || "tgstream").trim() || "tgstream";
  if (!DB_NAME_RE.test(configured) || RESERVED_DBS.has(configured.toLowerCase())) {
    return { error: "Invalid configured database name", status: 500 };
  }

  const requested = url.searchParams.get("db");
  if (requested !== null) {
    const trimmed = requested.trim();
    if (!trimmed || !DB_NAME_RE.test(trimmed) || RESERVED_DBS.has(trimmed.toLowerCase())) {
      return { error: "Invalid database name", status: 400 };
    }
    if (trimmed !== configured) {
      return { error: "Access to requested database is not allowed", status: 403 };
    }
  }

  return { dbName: configured };
}

export function isTransientMongoError(err) {
  if (!err || typeof err !== "object") {
    return false;
  }
  const name = err.name || "";
  if (
    name === "MongoNetworkError" ||
    name === "MongoServerSelectionError" ||
    name === "MongoNotConnectedError" ||
    name === "MongoTopologyClosedError" ||
    name === "MongoNetworkTimeoutError"
  ) {
    return true;
  }
  const msg = typeof err.message === "string" ? err.message : "";
  return (
    msg.includes("Topology is closed") ||
    msg.includes("Client must be connected") ||
    msg.includes("ECONNRESET") ||
    msg.includes("ETIMEDOUT")
  );
}

export async function resetClient() {
  const old = cachedClient;
  cachedClient = null;
  cachedUri = null;
  connectingPromise = null;
  if (old) {
    await old.close().catch(() => {});
  }
}

export async function getMongoClient(env) {
  const uri = typeof env?.MONGODB_URI === "string" ? env.MONGODB_URI.trim() : "";
  if (!uri) {
    throw new Error("MONGODB_URI secret is not configured");
  }

  if (cachedClient && cachedUri === uri) {
    return cachedClient;
  }

  if (cachedClient && cachedUri !== uri) {
    await resetClient();
  }

  if (connectingPromise && cachedUri === uri) {
    return connectingPromise;
  }

  cachedUri = uri;
  connectingPromise = (async () => {
    const client = new MongoClient(uri, {
      maxPoolSize: 5,
      minPoolSize: 0,
      maxIdleTimeMS: 30000,
      serverSelectionTimeoutMS: 8000,
      connectTimeoutMS: 8000,
      socketTimeoutMS: 15000,
    });
    await client.connect();
    cachedClient = client;
    return client;
  })();

  try {
    return await connectingPromise;
  } catch (err) {
    await resetClient();
    throw err;
  } finally {
    connectingPromise = null;
  }
}

export async function withDb(env, dbName, fn, { retry = true } = {}) {
  const started = Date.now();
  try {
    const client = await getMongoClient(env);
    const result = await fn(client.db(dbName));
    return { result, dbLatencyMs: Date.now() - started };
  } catch (err) {
    if (isTransientMongoError(err)) {
      await resetClient();
      if (retry) {
        logEvent("warn", "mongo_transient_retry", {
          errorName: err?.name || "Error",
        });
        const retryStarted = Date.now();
        const client = await getMongoClient(env);
        const result = await fn(client.db(dbName));
        return { result, dbLatencyMs: Date.now() - retryStarted };
      }
    }
    throw err;
  }
}
