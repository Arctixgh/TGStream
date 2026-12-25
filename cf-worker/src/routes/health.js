import { isAuthorized } from "../auth.js";
import { resolveDbName, withDb } from "../db.js";
import { jsonResponse } from "../logger.js";

export async function handleHealth(request, url, env) {
  if (request.method !== "GET") {
    return { response: jsonResponse({ ok: false, error: "Method not allowed" }, 405) };
  }

  const deep = url.searchParams.get("deep");
  if (deep !== "1" && deep !== "true") {
    return { response: jsonResponse({ ok: true, service: "tgstream-db-bridge" }) };
  }

  if (!isAuthorized(request, env)) {
    return { response: jsonResponse({ ok: false, error: "Unauthorized" }, 401) };
  }

  const resolved = resolveDbName(url, env);
  if (resolved.error) {
    return { response: jsonResponse({ ok: false, error: resolved.error }, resolved.status) };
  }

  const { result: ping, dbLatencyMs } = await withDb(env, resolved.dbName, async (db) => {
    return db.command({ ping: 1 });
  });

  return {
    dbLatencyMs,
    response: jsonResponse({
      ok: true,
      service: "tgstream-db-bridge",
      db: resolved.dbName,
      ping,
      elapsedMs: dbLatencyMs,
    }),
  };
}
