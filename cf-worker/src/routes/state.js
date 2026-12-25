import { withDb } from "../db.js";
import { jsonResponse } from "../logger.js";
import { atomicPut } from "../sync.js";
import { parseSyncVersion, readJsonBody, validateStateKey } from "../validation.js";

export async function handleStateByKey(request, rawKey, env, dbName) {
  const keyParsed = validateStateKey(rawKey);
  if (keyParsed.error) {
    return { response: jsonResponse({ ok: false, error: keyParsed.error }, 400) };
  }
  const key = keyParsed.key;

  if (request.method === "GET") {
    const { result: doc, dbLatencyMs } = await withDb(env, dbName, async (db) => {
      return db
        .collection("app_state")
        .findOne({ _id: key }, { projection: { _id: 0, _sync_version: 0 } });
    });
    return { dbLatencyMs, response: jsonResponse({ ok: true, data: doc || null }) };
  }

  if (request.method === "PUT") {
    const syncParsed = parseSyncVersion(request);
    if (syncParsed.error) {
      return { response: jsonResponse({ ok: false, error: syncParsed.error }, 400) };
    }
    const body = await readJsonBody(request);
    if (body.error) {
      return { response: jsonResponse({ ok: false, error: body.error }, body.status) };
    }

    const { result, dbLatencyMs } = await withDb(
      env,
      dbName,
      async (db) => atomicPut(db.collection("app_state"), key, body.data, syncParsed.syncVersion),
      { retry: true }
    );
    return { dbLatencyMs, response: jsonResponse(result) };
  }

  return { response: jsonResponse({ ok: false, error: "Method not allowed" }, 405) };
}
