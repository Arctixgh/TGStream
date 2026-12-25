export function isAuthorized(request, env) {
  const expected = typeof env?.DB_BRIDGE_TOKEN === "string" ? env.DB_BRIDGE_TOKEN.trim() : "";
  // Fail-closed: if DB_BRIDGE_TOKEN is missing or empty, deny all requests.
  if (!expected) {
    return false;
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
