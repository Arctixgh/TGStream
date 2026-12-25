import test from "node:test";
import assert from "node:assert/strict";

import { isAuthorized } from "../src/auth.js";
import { resolveDbName, isTransientMongoError } from "../src/db.js";
import {
  MAX_BODY_BYTES,
  hasUnsafeKeys,
  parseSyncVersion,
  readJsonBody,
  validateChatId,
  validateStateKey,
} from "../src/validation.js";
import { atomicDelete, atomicPut } from "../src/sync.js";
import { handleBatch } from "../src/routes/batch.js";
import { handleListPlaylists } from "../src/routes/playlists.js";
import worker from "../src/index.js";

function createInMemoryCollection() {
  const docs = new Map();
  return {
    docs,
    async findOne(filter, options = {}) {
      const doc = docs.get(filter._id);
      if (!doc) return null;
      const copy = structuredClone(doc);
      if (options.projection) {
        for (const [k, v] of Object.entries(options.projection)) {
          if (v === 0) delete copy[k];
        }
      }
      return copy;
    },
    find(filter = {}, options = {}) {
      let arr = Array.from(docs.values()).map((d) => structuredClone(d));
      let sortDir = 0;
      let skipN = 0;
      let limitN = Infinity;
      const cursor = {
        sort(spec) {
          if (spec._id) sortDir = spec._id;
          return cursor;
        },
        skip(n) {
          skipN = n;
          return cursor;
        },
        limit(n) {
          limitN = n;
          return cursor;
        },
        async toArray() {
          if (sortDir !== 0) {
            arr.sort((a, b) => (a._id < b._id ? -1 : a._id > b._id ? 1 : 0) * sortDir);
          }
          arr = arr.slice(skipN, skipN + limitN);
          if (options.projection) {
            for (const item of arr) {
              for (const [k, v] of Object.entries(options.projection)) {
                if (v === 0) delete item[k];
              }
            }
          }
          return arr;
        },
      };
      return cursor;
    },
    async replaceOne(filter, replacement, options = {}) {
      const existing = docs.get(filter._id);
      if (existing) {
        // Check $or _sync_version condition if present
        if (filter.$or) {
          const v = existing._sync_version;
          const allowed = v === undefined || v <= filter.$or[1]._sync_version.$lte;
          if (!allowed) {
            if (options.upsert) {
              const err = new Error("E11000 duplicate key error");
              err.code = 11000;
              throw err;
            }
            return { matchedCount: 0, modifiedCount: 0, upsertedCount: 0 };
          }
        }
        docs.set(filter._id, structuredClone(replacement));
        return { matchedCount: 1, modifiedCount: 1, upsertedCount: 0 };
      }
      if (options.upsert) {
        docs.set(filter._id, structuredClone(replacement));
        return { matchedCount: 0, modifiedCount: 0, upsertedCount: 1 };
      }
      return { matchedCount: 0, modifiedCount: 0, upsertedCount: 0 };
    },
    async deleteOne(filter) {
      const existing = docs.get(filter._id);
      if (!existing) return { deletedCount: 0 };
      if (filter.$or) {
        const v = existing._sync_version;
        const allowed = v === undefined || v <= filter.$or[1]._sync_version.$lte;
        if (!allowed) return { deletedCount: 0 };
      }
      docs.delete(filter._id);
      return { deletedCount: 1 };
    },
  };
}

test("auth: fail-closed when DB_BRIDGE_TOKEN is missing or empty", () => {
  const req = new Request("https://example.com/playlists", {
    headers: { Authorization: "Bearer anything" },
  });
  assert.equal(isAuthorized(req, {}), false);
  assert.equal(isAuthorized(req, { DB_BRIDGE_TOKEN: "   " }), false);
});

test("auth: rejects missing or invalid bearer token, accepts valid token", () => {
  const env = { DB_BRIDGE_TOKEN: "super-secret-token" };
  assert.equal(isAuthorized(new Request("https://example.com/playlists"), env), false);
  assert.equal(
    isAuthorized(
      new Request("https://example.com/playlists", {
        headers: { Authorization: "Basic c3VwZXI=" },
      }),
      env
    ),
    false
  );
  assert.equal(
    isAuthorized(
      new Request("https://example.com/playlists", {
        headers: { Authorization: "Bearer wrong-token" },
      }),
      env
    ),
    false
  );
  assert.equal(
    isAuthorized(
      new Request("https://example.com/playlists", {
        headers: { Authorization: "Bearer super-secret-token" },
      }),
      env
    ),
    true
  );
});

test("db: resolveDbName restricts access to configured database", () => {
  const env = { DB_NAME: "tgstream" };
  assert.deepEqual(resolveDbName(new URL("https://example.com/playlists"), env), {
    dbName: "tgstream",
  });
  assert.deepEqual(resolveDbName(new URL("https://example.com/playlists?db=tgstream"), env), {
    dbName: "tgstream",
  });
  const other = resolveDbName(new URL("https://example.com/playlists?db=other_db"), env);
  assert.equal(other.status, 403);
  const admin = resolveDbName(new URL("https://example.com/playlists?db=admin"), env);
  assert.equal(admin.status, 400);
});

test("validation: blocks MongoDB operator injection, prototype pollution, and internal fields", () => {
  assert.equal(hasUnsafeKeys({ $set: { a: 1 } }), true);
  assert.equal(hasUnsafeKeys({ nested: { "a\0b": 1 } }), true);
  assert.equal(hasUnsafeKeys({ _id: 123 }), true);
  assert.equal(hasUnsafeKeys({ _sync_version: 5 }), true);
  assert.equal(hasUnsafeKeys(JSON.parse('{"__proto__": {"admin": true}}')), true);
  assert.equal(hasUnsafeKeys({ constructor: {} }), true);
  assert.equal(hasUnsafeKeys({ prototype: {} }), true);
  assert.equal(hasUnsafeKeys({ chat_id: -100123, items: [{ title: "ok" }] }), false);
});

test("validation: enforces byte-based 1 MB limit even with multi-byte UTF-8", async () => {
  // 400,000 3-byte UTF-8 characters = 1,200,000 bytes > 1 MB, though .length is 400,000
  const bigStr = "\u2603".repeat(400000);
  const payload = JSON.stringify({ data: bigStr });
  const req = new Request("https://example.com/playlists/1", {
    method: "PUT",
    body: payload,
  });
  const res = await readJsonBody(req, MAX_BODY_BYTES);
  assert.equal(res.status, 413);
});

test("validation: chatId and stateKey validation", () => {
  assert.deepEqual(validateChatId("-1001631444526"), { chatId: -1001631444526 });
  assert.ok(validateChatId("9007199254740992").error); // > MAX_SAFE_INTEGER
  assert.ok(validateChatId("abc").error);

  assert.deepEqual(validateStateKey("channels"), { key: "channels" });
  assert.ok(validateStateKey("bad/key").error);
  assert.ok(validateStateKey("").error);
});

test("validation: parseSyncVersion", () => {
  assert.deepEqual(parseSyncVersion(new Request("https://example.com")), { syncVersion: null });
  assert.deepEqual(
    parseSyncVersion(new Request("https://example.com", { headers: { "X-Sync-Version": "42" } })),
    { syncVersion: 42 }
  );
  assert.ok(
    parseSyncVersion(new Request("https://example.com", { headers: { "X-Sync-Version": "-1" } }))
      .error
  );
  assert.ok(
    parseSyncVersion(new Request("https://example.com", { headers: { "X-Sync-Version": "abc" } }))
      .error
  );
});

test("sync: atomicPut and atomicDelete prevent stale writes and concurrent overwrites", async () => {
  const col = createInMemoryCollection();

  // Initial write v10
  assert.deepEqual(await atomicPut(col, 100, { name: "v10" }, 10), { ok: true });
  // Stale write v5 is skipped
  assert.deepEqual(await atomicPut(col, 100, { name: "v5" }, 5), { ok: true, skipped: "stale" });
  assert.equal(col.docs.get(100).name, "v10");

  // Stale delete v9 is skipped
  assert.deepEqual(await atomicDelete(col, 100, 9), { ok: true, skipped: "stale" });
  assert.equal(col.docs.get(100).name, "v10");

  // Newer write v11 succeeds
  assert.deepEqual(await atomicPut(col, 100, { name: "v11" }, 11), { ok: true });
  assert.equal(col.docs.get(100).name, "v11");

  // Concurrent-style same/newer delete v11 succeeds
  assert.deepEqual(await atomicDelete(col, 100, 11), { ok: true });
  assert.equal(col.docs.has(100), false);
});

test("worker: health endpoint and auth enforcement without leaking credentials", async () => {
  const env = { DB_BRIDGE_TOKEN: "tok", DB_NAME: "tgstream" };

  // Shallow health is public
  const shallow = await worker.fetch(new Request("https://example.com/health"), env);
  assert.equal(shallow.status, 200);
  const shallowJson = await shallow.json();
  assert.equal(shallowJson.ok, true);

  // Deep health requires auth
  const deepUnauth = await worker.fetch(new Request("https://example.com/health?deep=1"), env);
  assert.equal(deepUnauth.status, 401);

  // Deep health without MONGODB_URI returns 500 with safe message (no secrets leaked)
  const deepNoUri = await worker.fetch(
    new Request("https://example.com/health?deep=1", {
      headers: { Authorization: "Bearer tok" },
    }),
    env
  );
  assert.equal(deepNoUri.status, 500);
  const errJson = await deepNoUri.json();
  assert.equal(errJson.ok, false);
  assert.equal(errJson.error, "Database configuration error");
});

test("db: isTransientMongoError detects network/topology errors", () => {
  const err = new Error("Topology is closed");
  assert.equal(isTransientMongoError(err), true);
  assert.equal(isTransientMongoError({ name: "MongoNetworkError" }), true);
  assert.equal(isTransientMongoError({ name: "MongoServerError", code: 11000 }), false);
});
