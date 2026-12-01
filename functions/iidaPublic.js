const { publicInventory } = require("./publicData");

// Read the latest state under a transaction so retries cannot republish a disabled share.
async function syncIidaPublicInventory(db, owner, uid) {
  if (owner !== uid) return;
  const workspace = db.collection("iida_workspaces").doc(owner);
  const source = workspace.collection("collections").doc(uid);
  const published = workspace.collection("public_inventories").doc(uid);
  return db.runTransaction(async tx => {
    const current = await tx.get(source);
    if (!current.exists || current.get("shareEnabled") !== true) {
      tx.delete(published);
      return;
    }
    tx.set(published, { ...publicInventory(current.data(), { displayName: "Iida" }), userId: uid });
  });
}
module.exports = { syncIidaPublicInventory };
