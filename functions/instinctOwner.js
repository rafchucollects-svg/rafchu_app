"use strict";

const crypto = require("node:crypto");
const { AGENT_UID, GRANT, BASE } = require("./instinctBusiness");

const trustedSites = new Set([
  "https://rafchu-tcg-app.web.app",
  "https://rafchu-tcg-app.firebaseapp.com",
]);

function allowedOrigin(origin) {
  if (!origin || trustedSites.has(origin)) return true;
  return process.env.FUNCTIONS_EMULATOR === "true" && /^http:\/\/(localhost|127\.0\.0\.1):\d+$/.test(origin);
}

class SetupError extends Error {
  constructor(status, message) { super(message); this.status = status; }
}

function requireGrant(snapshot, owner) {
  const grant = snapshot.data();
  if (!grant || grant.agentUid !== AGENT_UID || grant.ownerUid !== owner.uid ||
      !Array.isArray(grant.workspaces) || grant.workspaces.length !== 2 ||
      !["rafchu", "iida"].every(w => grant.workspaces.includes(w))) {
    throw new SetupError(403, "This account cannot manage the Rafchu Instinct connection.");
  }
  return grant;
}

function status(grant) {
  return {
    active: grant.active === true,
    issued: Boolean(grant.ownerIssuedAt),
    revision: grant.ownerRevision || 0,
    workspaces: ["rafchu", "iida"],
    openapi: BASE + "/openapi.json",
    mcp: BASE + "/mcp",
  };
}

function ownerConnectionHandler(admin) {
  return async (req, res) => {
    res.set("Cache-Control", "private, no-store");
    res.set("Referrer-Policy", "no-referrer");
    res.set("Vary", "Origin, Authorization");
    const origin = req.get("Origin");
    if (!allowedOrigin(origin)) return res.status(403).json({ error: "Open the connection settings in Rafchu." });
    if (origin) res.set("Access-Control-Allow-Origin", origin);
    if (req.method === "OPTIONS") {
      res.set("Access-Control-Allow-Headers", "Authorization, Content-Type");
      res.set("Access-Control-Allow-Methods", "GET, POST, OPTIONS");
      return res.status(204).end();
    }
    const action = req.path.split("/").pop();
    if (!["status", "issue", "revoke"].includes(action)) return res.status(404).end();
    if (req.method !== (action === "status" ? "GET" : "POST")) return res.status(405).end();
    const authorization = /^Bearer ([^\s]+)$/.exec(req.get("Authorization") || "");
    if (!authorization) return res.status(401).json({ error: "Sign in to your Rafchu account." });
    let owner;
    try {
      owner = await admin.auth().verifyIdToken(authorization[1], true);
    } catch {
      return res.status(401).json({ error: "Sign in to your Rafchu account again." });
    }
    if (owner.email !== "rafchucollects@gmail.com" || owner.email_verified !== true || owner.uid === AGENT_UID)
      return res.status(403).json({ error: "Only the verified Rafchu owner can manage this connection." });
    try {
      const db = admin.firestore();
      const ref = db.doc(GRANT);
      if (action === "status") return res.json(status(requireGrant(await ref.get(), owner)));
      const revision = req.body?.revision;
      if (!Number.isSafeInteger(revision) || revision < 0)
        throw new SetupError(400, "Refresh the connection settings before continuing.");
      const token = action === "issue" ? "raf_ins_" + crypto.randomBytes(32).toString("base64url") : null;
      const result = await db.runTransaction(async tx => {
        const grant = requireGrant(await tx.get(ref), owner);
        if ((grant.ownerRevision || 0) !== revision)
          throw new SetupError(409, "The connection changed in another session. Refresh its status.");
        const updated = {
          active: Boolean(token),
          tokenSha256: token ? crypto.createHash("sha256").update(token).digest("hex") : "",
          ownerRevision: revision + 1,
          ownerUpdatedAt: new Date().toISOString(),
        };
        if (token) updated.ownerIssuedAt = updated.ownerUpdatedAt;
        tx.update(ref, updated);
        tx.create(ref.collection("ownerChanges").doc(String(revision + 1)), {
          actor: owner.uid, action, at: updated.ownerUpdatedAt,
        });
        return status({ ...grant, ...updated });
      });
      return res.json(token ? { ...result, token } : result);
    } catch (error) {
      return res.status(error instanceof SetupError ? error.status : 503)
        .json({ error: error instanceof SetupError ? error.message : "Connection settings are unavailable. Refresh before retrying." });
    }
  };
}
module.exports = { ownerConnectionHandler };
