export const MAX_BODY_BYTES = 1024 * 1024; // 1 MB

const FORBIDDEN_KEYS = new Set(["_id", "_sync_version", "__proto__", "constructor", "prototype"]);
const STATE_KEY_RE = /^[a-zA-Z0-9_-]{1,128}$/;

export function hasUnsafeKeys(value) {
  if (Array.isArray(value)) {
    return value.some(hasUnsafeKeys);
  }
  if (value && typeof value === "object") {
    for (const k of Object.keys(value)) {
      if (k.startsWith("$") || k.includes("\0") || FORBIDDEN_KEYS.has(k)) {
        return true;
      }
      if (hasUnsafeKeys(value[k])) {
        return true;
      }
    }
  }
  return false;
}

export function validateChatId(raw) {
  if (typeof raw === "number") {
    return Number.isSafeInteger(raw) ? { chatId: raw } : { error: "Invalid chat_id" };
  }
  if (typeof raw === "string" && /^-?\d+$/.test(raw)) {
    const num = Number(raw);
    if (Number.isSafeInteger(num)) {
      return { chatId: num };
    }
  }
  return { error: "Invalid chat_id" };
}

export function validateStateKey(key) {
  if (typeof key !== "string" || !STATE_KEY_RE.test(key)) {
    return { error: "Invalid state key" };
  }
  return { key };
}

export function parseSyncVersion(request) {
  const raw = request.headers.get("X-Sync-Version");
  if (raw === null || raw === "") {
    return { syncVersion: null };
  }
  if (!/^\d+$/.test(raw.trim())) {
    return { error: "Invalid X-Sync-Version header" };
  }
  const num = Number(raw.trim());
  if (!Number.isSafeInteger(num) || num < 0) {
    return { error: "Invalid X-Sync-Version header" };
  }
  return { syncVersion: num };
}

export async function readJsonBody(request, maxBytes = MAX_BODY_BYTES) {
  const contentLengthHeader = request.headers.get("Content-Length");
  if (contentLengthHeader !== null) {
    const contentLength = Number(contentLengthHeader);
    if (!Number.isFinite(contentLength) || contentLength < 0) {
      return { error: "Invalid Content-Length header", status: 400 };
    }
    if (contentLength > maxBytes) {
      return { error: "Payload too large", status: 413 };
    }
  }

  let buf;
  try {
    buf = await request.arrayBuffer();
  } catch {
    return { error: "Failed to read request body", status: 400 };
  }

  if (buf.byteLength > maxBytes) {
    return { error: "Payload too large", status: 413 };
  }

  let raw;
  try {
    raw = new TextDecoder("utf-8", { fatal: true }).decode(buf);
  } catch {
    return { error: "Invalid UTF-8 payload", status: 400 };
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
