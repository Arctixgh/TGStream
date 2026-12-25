import { withDb } from "../db.js";
import { jsonResponse } from "../logger.js";
import { readJsonBody, validateChatId, validateStateKey } from "../validation.js";

const DEFAULT_MAX_BATCH_SIZE = 500;

function getMaxBatchSize(env) {
  const raw = Number(env?.MAX_BATCH_SIZE);
  if (Number.isSafeInteger(raw) && raw > 0) {
    return raw;
  }
  return DEFAULT_MAX_BATCH_SIZE;
}

function summarizeBulkErrors(err, collectionName) {
  if (!err || !Array.isArray(err.writeErrors)) {
    return [{ collection: collectionName, index: -1, message: "Bulk write failed" }];
  }
  return err.writeErrors.map((we) => ({
    collection: collectionName,
    index: typeof we.index === "number" ? we.index : -1,
    code: we.code ?? null,
    message: typeof we.errmsg === "string" ? we.errmsg : "Write error",
  }));
}

export async function handleBatch(request, env, dbName) {
  if (request.method !== "POST") {
    return { response: jsonResponse({ ok: false, error: "Method not allowed" }, 405) };
  }

  const body = await readJsonBody(request);
  if (body.error) {
    return { response: jsonResponse({ ok: false, error: body.error }, body.status) };
  }

  if (body.data.playlists !== undefined && !Array.isArray(body.data.playlists)) {
    return { response: jsonResponse({ ok: false, error: "playlists must be an array" }, 400) };
  }
  if (body.data.state !== undefined && !Array.isArray(body.data.state)) {
    return { response: jsonResponse({ ok: false, error: "state must be an array" }, 400) };
  }

  const playlists = body.data.playlists || [];
  const states = body.data.state || [];
  const maxBatchSize = getMaxBatchSize(env);

  if (playlists.length + states.length > maxBatchSize) {
    return {
      response: jsonResponse(
        { ok: false, error: `Batch size exceeds maximum of ${maxBatchSize} items` },
        400
      ),
    };
  }

  const seenChatIds = new Set();
  const playlistOps = [];
  for (const item of playlists) {
    if (!item || typeof item !== "object" || Array.isArray(item)) {
      return { response: jsonResponse({ ok: false, error: "Invalid playlist item in batch" }, 400) };
    }
    const parsedId = validateChatId(item.chat_id);
    if (parsedId.error || typeof item.chat_id !== "number") {
      return { response: jsonResponse({ ok: false, error: "Invalid chat_id in batch playlists" }, 400) };
    }
    if (seenChatIds.has(parsedId.chatId)) {
      return { response: jsonResponse({ ok: false, error: "Duplicate chat_id in batch playlists" }, 400) };
    }
    seenChatIds.add(parsedId.chatId);

    if (!item.data || typeof item.data !== "object" || Array.isArray(item.data)) {
      return { response: jsonResponse({ ok: false, error: "Invalid data in batch playlists" }, 400) };
    }
    playlistOps.push({
      replaceOne: {
        filter: { _id: parsedId.chatId },
        replacement: { _id: parsedId.chatId, ...item.data },
        upsert: true,
      },
    });
  }

  const seenStateKeys = new Set();
  const stateOps = [];
  for (const item of states) {
    if (!item || typeof item !== "object" || Array.isArray(item)) {
      return { response: jsonResponse({ ok: false, error: "Invalid state item in batch" }, 400) };
    }
    const keyParsed = validateStateKey(item.key);
    if (keyParsed.error) {
      return { response: jsonResponse({ ok: false, error: "Invalid key in batch state" }, 400) };
    }
    if (seenStateKeys.has(keyParsed.key)) {
      return { response: jsonResponse({ ok: false, error: "Duplicate key in batch state" }, 400) };
    }
    seenStateKeys.add(keyParsed.key);

    if (!item.data || typeof item.data !== "object" || Array.isArray(item.data)) {
      return { response: jsonResponse({ ok: false, error: "Invalid data in batch state" }, 400) };
    }
    stateOps.push({
      replaceOne: {
        filter: { _id: keyParsed.key },
        replacement: { _id: keyParsed.key, ...item.data },
        upsert: true,
      },
    });
  }

  const { result, dbLatencyMs } = await withDb(
    env,
    dbName,
    async (db) => {
      let upsertedPlaylists = 0;
      let upsertedState = 0;
      const errors = [];

      if (playlistOps.length > 0) {
        try {
          const res = await db.collection("playlists").bulkWrite(playlistOps, { ordered: false });
          upsertedPlaylists = (res.upsertedCount || 0) + (res.modifiedCount || 0) + (res.matchedCount || 0);
          // Fallback if mock/driver returns only ok
          if (upsertedPlaylists === 0 && res.ok !== 0) {
            upsertedPlaylists = playlistOps.length;
          }
        } catch (err) {
          const writeErrors = summarizeBulkErrors(err, "playlists");
          errors.push(...writeErrors);
          const succeeded = err?.result?.nUpserted + err?.result?.nModified + err?.result?.nMatched;
          upsertedPlaylists = Number.isFinite(succeeded)
            ? succeeded
            : Math.max(0, playlistOps.length - writeErrors.length);
        }
      }

      if (stateOps.length > 0) {
        try {
          const res = await db.collection("app_state").bulkWrite(stateOps, { ordered: false });
          upsertedState = (res.upsertedCount || 0) + (res.modifiedCount || 0) + (res.matchedCount || 0);
          if (upsertedState === 0 && res.ok !== 0) {
            upsertedState = stateOps.length;
          }
        } catch (err) {
          const writeErrors = summarizeBulkErrors(err, "app_state");
          errors.push(...writeErrors);
          const succeeded = err?.result?.nUpserted + err?.result?.nModified + err?.result?.nMatched;
          upsertedState = Number.isFinite(succeeded)
            ? succeeded
            : Math.max(0, stateOps.length - writeErrors.length);
        }
      }

      return { upsertedPlaylists, upsertedState, errors };
    },
    { retry: false }
  );

  if (result.errors.length > 0) {
    const anySucceeded = result.upsertedPlaylists > 0 || result.upsertedState > 0;
    return {
      dbLatencyMs,
      response: jsonResponse(
        {
          ok: false,
          upsertedPlaylists: result.upsertedPlaylists,
          upsertedState: result.upsertedState,
          errors: result.errors,
        },
        anySucceeded ? 207 : 500
      ),
    };
  }

  return {
    dbLatencyMs,
    response: jsonResponse({
      ok: true,
      upsertedPlaylists: result.upsertedPlaylists,
      upsertedState: result.upsertedState,
    }),
  };
}
