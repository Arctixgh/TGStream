export async function atomicPut(col, id, data, syncVersion) {
  const replacement =
    syncVersion !== null
      ? { _id: id, _sync_version: syncVersion, ...data }
      : { _id: id, ...data };

  if (syncVersion === null) {
    await col.replaceOne({ _id: id }, replacement, { upsert: true });
    return { ok: true };
  }

  const filter = {
    _id: id,
    $or: [
      { _sync_version: { $exists: false } },
      { _sync_version: { $lte: syncVersion } },
    ],
  };

  try {
    await col.replaceOne(filter, replacement, { upsert: true });
    return { ok: true };
  } catch (err) {
    // DuplicateKeyError (11000) on upsert means a doc with _id already exists
    // and its _sync_version > syncVersion.
    if (err && (err.code === 11000 || err.codeName === "DuplicateKey")) {
      return { ok: true, skipped: "stale" };
    }
    throw err;
  }
}

export async function atomicDelete(col, id, syncVersion) {
  if (syncVersion === null) {
    await col.deleteOne({ _id: id });
    return { ok: true };
  }

  const res = await col.deleteOne({
    _id: id,
    $or: [
      { _sync_version: { $exists: false } },
      { _sync_version: { $lte: syncVersion } },
    ],
  });

  if (res.deletedCount === 0) {
    const existing = await col.findOne(
      { _id: id },
      { projection: { _sync_version: 1 } }
    );
    if (
      existing &&
      typeof existing._sync_version === "number" &&
      existing._sync_version > syncVersion
    ) {
      return { ok: true, skipped: "stale" };
    }
  }

  return { ok: true };
}
