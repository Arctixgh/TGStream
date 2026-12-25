import { isAuthorized } from "./auth.js";
import { resolveDbName } from "./db.js";
import { jsonResponse, logEvent } from "./logger.js";
import { handleBatch } from "./routes/batch.js";
import { handleHealth } from "./routes/health.js";
import { handleListPlaylists, handlePlaylistById } from "./routes/playlists.js";
import { handleStateByKey } from "./routes/state.js";

function safeErrorMessage(err) {
  if (!err || typeof err !== "object") {
    return "Internal server error";
  }
  if (err.message === "MONGODB_URI secret is not configured") {
    return "Database configuration error";
  }
  return "Database operation failed";
}

export default {
  async fetch(request, env) {
    const reqStarted = Date.now();
    const requestId = crypto.randomUUID();
    const url = new URL(request.url);
    const path = url.pathname.replace(/\/+$/, "") || "/";

    let outcome = null;

    try {
      if (path === "/health") {
        outcome = await handleHealth(request, url, env);
      } else if (!isAuthorized(request, env)) {
        outcome = { response: jsonResponse({ ok: false, error: "Unauthorized" }, 401) };
      } else {
        const resolved = resolveDbName(url, env);
        if (resolved.error) {
          outcome = { response: jsonResponse({ ok: false, error: resolved.error }, resolved.status) };
        } else if (path === "/playlists") {
          outcome = await handleListPlaylists(request, url, env, resolved.dbName);
        } else if (path === "/batch") {
          outcome = await handleBatch(request, env, resolved.dbName);
        } else {
          const playlistMatch = path.match(/^\/playlists\/([^/]+)$/);
          const stateMatch = path.match(/^\/state\/([^/]+)$/);

          if (playlistMatch) {
            outcome = await handlePlaylistById(request, playlistMatch[1], env, resolved.dbName);
          } else if (stateMatch) {
            outcome = await handleStateByKey(request, stateMatch[1], env, resolved.dbName);
          } else {
            outcome = { response: jsonResponse({ ok: false, error: "Not found" }, 404) };
          }
        }
      }

      logEvent("info", "http_request", {
        requestId,
        method: request.method,
        path,
        status: outcome.response.status,
        elapsedMs: Date.now() - reqStarted,
        ...(typeof outcome.dbLatencyMs === "number" ? { dbLatencyMs: outcome.dbLatencyMs } : {}),
      });

      return outcome.response;
    } catch (err) {
      logEvent("error", "http_request_error", {
        requestId,
        method: request.method,
        path,
        elapsedMs: Date.now() - reqStarted,
        errorName: err?.name || "Error",
      });
      return jsonResponse({ ok: false, error: safeErrorMessage(err) }, 500);
    }
  },
};
