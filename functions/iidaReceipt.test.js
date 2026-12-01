const { test } = require("node:test");
const assert = require("node:assert/strict");
const { parseIidaReceipt, parseReceipt } = require("./parseReceipt");

test("receipt scanning keeps the two inventories in their own storage paths", async () => {
  const auth = { uid: "fixture-owner", token: { email_verified: true, email: "rafchucollects@gmail.com" } };
  const path = "expense_receipts/fixture-owner/receipt.png";
  const iida = "iida_workspaces/fixture-owner/" + path;
  for (const [callable, storagePath, context] of [
    [parseIidaReceipt, path, { auth }],
    [parseReceipt, iida, { auth }],
    [parseIidaReceipt, iida, { auth: { ...auth, token: { ...auth.token, email_verified: false } } }],
    [parseIidaReceipt, iida, { auth: { ...auth, uid: "somebody-else" } }],
  ]) {
    await assert.rejects(callable.run({ storagePath }, context), { code: "permission-denied" });
  }
});
