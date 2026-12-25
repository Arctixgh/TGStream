import { withDb } from "../db.js";
import { jsonResponse } from "../logger.js";
import { atomicDelete, atomicPut } from "../sync.js";
import { parseSyncVersion, readJsonBody, validateChatId } from "../validation.js";

const MAX_PAGE_LIMIT = 500;

export async function handleListPlaylists(request, url, env, dbName) {
  if (request.method !== "GET") {
    return { response: jsonResponse({ ok: false, error: "Method not allowed" }, 405) };
  }

  const limitParam = url.searchParams.get("limit");
  const offsetParam = url.searchParams.get("offset");
  const hasPagination = limitParam !== null || offsetParam !== null;

  let limit = MAX_PAGE_LIMIT;
  let offset = 0;

  if (limitParam !== null) {
    if (!/^\d+$/.test(limitParam)) {
      return { response: jsonResponse({ ok: false, error: "Invalid limit parameter" }, 400) };
    }
    limit = Number(limitParam);
    if (!Number.isSafeInteger(limit) || limit < 1 || limit > MAX_PAGE_LIMIT) {
      return {
        response: jsonResponse(
          { ok: false, error: `limit must be between 1 and ${MAX_PAGE_LIMIT}` },
          400
        ),
      };
    }
  }

  if (offsetParam !== null) {
    if (!/^\d+$/.test(offsetParam)) {
      return { response: jsonResponse({ ok: false, error: "Invalid offset parameter" }, 400) };
    }
    offset = Number(offsetParam);
    if (!Number.isSafeInteger(offset) || offset < 0) {
      return { response: jsonResponse({ ok: false, error: "offset must be >= 0" }, 400) };
    }
  }

  const { result, dbLatencyMs } = await withDb(env, dbName, async (db) => {
    const col = db.collection("playlists");
    if (!hasPagination) {
      const docs = await col
        .find({}, { projection: { _id: 0, _sync_version: 0 } })
        .toArray();
      return { docs };
    }
    const docs = await col
      .find({}, { projection: { _id: 0, _sync_version: 0 } })
      .sort({ _id: 1 })
      .skip(offset)
      .limit(limit + 1)
      .toArray();
    const hasMore = docs.length > limit;
    const page = hasMore ? docs.slice(0, limit) : docs;
    return {
      docs: page,
      pagination: { limit, offset, count: page.length, hasMore },
    };
  });

  if (!hasPagination) {
    return { dbLatencyMs, response: jsonResponse({ ok: true, data: result.docs }) };
  }
  return {
    dbLatencyMs,
    response: jsonResponse({ ok: true, data: result.docs, pagination: result.pagination }),
  };
}

export async function handlePlaylistById(request, rawChatId, env, dbName) {
  const parsedId = validateChatId(rawChatId);
  if (parsedId.error) {
    return { response: jsonResponse({ ok: false, error: parsedId.error }, 400) };
  }
  const chatId = parsedId.chatId;

  if (request.method === "GET") {
    const { result: doc, dbLatencyMs } = await withDb(env, dbName, async (db) => {
      return db
        .collection("playlists")
        .findOne({ _id: chatId }, { projection: { _id: 0, _sync_version: 0 } });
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
      async (db) => atomicPut(db.collection("playlists"), chatId, body.data, syncParsed.syncVersion),
      { retry: true }
    );
    return { dbLatencyMs, response: jsonResponse(result) };
  }

  if (request.method === "DELETE") {
    const syncParsed = parseSyncVersion(request);
    if (syncParsed.error) {
      return { response: jsonResponse({ ok: false, error: syncParsed.error }, 400) };
    }

    const { result, dbLatencyMs } = await withDb(
      env,
      dbName,
      async (db) => atomicDelete(db.collection("playlists"), chatId, syncParsed.syncVersion),
      { retry: true }
    );
    return { dbLatencyMs, response: jsonResponse(result) };
  }

  return { response: jsonResponse({ ok: false, error: "Method not allowed" }, 405) };
}
