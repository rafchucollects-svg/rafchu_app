// @vitest-environment node
import { afterAll, beforeAll, expect, it } from "vitest";
import { initializeTestEnvironment, assertFails } from "@firebase/rules-unit-testing";
import { doc, getDoc, setDoc } from "firebase/firestore";
import { execFileSync } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import process from "node:process";
import { importStockReturn } from "./registerStockReturn";
import {
  dispatchStock,
  importCancellation,
  importReceiveReceipt,
  importRegisterSale,
  newTransferIdentity,
} from "./registerTransfer";

const enabled = process.env.FIRESTORE_EMULATOR_HOST === "127.0.0.1:8080";
const uid = "register-bridge-" + Date.now();
let env, db, stranger, dir, target;
const fixture = (action, data) =>
  JSON.parse(
    execFileSync("python3", ["-B", "tests/register_bridge_fixture.py", join(dir, "shop.sqlite3"), action], {
      input: JSON.stringify(data ?? null),
      encoding: "utf8",
      stdio: ["pipe", "pipe", "pipe"],
    }),
  );
beforeAll(async () => {
  if (!enabled) return;
  dir = mkdtempSync(join(tmpdir(), "rafchu-bridge-"));
  target = fixture("initialize");
  env = await initializeTestEnvironment({
    projectId: "demo-rafchu-review",
    firestore: { host: "127.0.0.1", port: 8080 },
  });
  db = env.authenticatedContext(uid).firestore();
  stranger = env.authenticatedContext(uid + "-stranger").firestore();
});
afterAll(async () => {
  if (env) await env.cleanup();
  if (dir) rmSync(dir, { recursive: true, force: true });
});
it.runIf(enabled)(
  "dispatches, receives and reconciles each signed sale once, with exact cancellation recovery and unrelated records intact",
  async () => {
    const item = {
      entryId: "r1",
      name: "Flabébé",
      set: "Test",
      quantity: 2,
      language: "Japanese",
      condition: "NM",
      buyPrice: 6.41,
      overridePrice: 24.5,
      custom: { original: ["keep"] },
      cardladderData: { providerId: "fixture" },
    };
    const cancelItem = {
      entryId: "r2",
      name: "Old copy",
      quantity: 1,
      image: "owner-image",
      buyPrice: null,
    };
    const excluded = { entryId: "r3", name: "Reserved", excludeFromSale: true, costBasis: null };
    const stockRef = doc(db, "collections", uid);
    const oldSale = doc(db, "transactions", uid, "entries", "historical");
    await setDoc(stockRef, {
      items: [item, cancelItem, excluded],
      shareEnabled: true,
      currency: "EUR",
      history: ["existing"],
      cashData: { physical: ["float"] },
    });
    await setDoc(oldSale, { ts: 1, type: "buy", ledgerNote: "original" });
    const selected = [{ item, values: { ask: "24.50", cost: "6.41" } }],
      identity = newTransferIdentity();
    const packet = await dispatchStock(db, uid, target, "Case A", selected, identity);
    expect(await dispatchStock(db, uid, target, "Case A", selected, identity)).toEqual(packet);
    const ref = doc(db, "collections", uid, "registerTransfers", identity.transferId);
    expect((await getDoc(ref)).data().originals).toEqual([item]);
    await assertFails(getDoc(doc(stranger, "collections", uid, "registerTransfers", identity.transferId)));
    expect((await getDoc(stockRef)).data().items).toEqual([cancelItem, excluded]);
    const changed = structuredClone(packet);
    changed.lines[0].costCents++;
    expect(() => fixture("receive", changed)).toThrow();
    const receipt = fixture("receive", packet);
    expect(receipt.received).toBe(2);
    expect(fixture("receive", packet)).toEqual(receipt);
    expect(await importReceiveReceipt(db, uid, receipt)).toBe(true);
    expect(await importReceiveReceipt(db, uid, receipt)).toBe(false);
    expect(() => fixture("cancel", packet)).toThrow();
    const [sale] = fixture("sell", receipt.inventoryIds[0]).sales;
    const altered = structuredClone(sale);
    altered.statement[8]++;
    await expect(importRegisterSale(db, uid, altered)).rejects.toThrow(/match/);
    expect(await importRegisterSale(db, uid, sale)).toBe(true);
    expect(await importRegisterSale(db, uid, sale)).toBe(false);
    const log = (
      await getDoc(doc(db, "transactions", uid, "entries", "register-" + target + "-" + sale.statement[6]))
    ).data();
    expect(log.itemsOut[0]).toMatchObject({
      name: "Flabébé",
      entryId: "r1",
      quantity: 1,
      costBasis: 6.41,
      totalPrice: 24.5,
    });
    expect(log).toMatchObject({
      currency: "EUR",
      paymentMethod: "card",
      source: "shop_register",
      totalValue: 24.5,
    });
    const other = await dispatchStock(
      db,
      uid,
      target,
      "Shelf",
      [{ item: cancelItem, values: { ask: "19", cost: "0" } }],
      newTransferIdentity(),
    );
    const proof = fixture("cancel", other);
    expect(() => fixture("receive", other)).toThrow();
    expect(await importCancellation(db, uid, proof)).toBe(true);
    expect(await importCancellation(db, uid, proof)).toBe(false);
    expect((await getDoc(stockRef)).data()).toEqual({
      items: [excluded, cancelItem],
      shareEnabled: true,
      currency: "EUR",
      history: ["existing"],
      cashData: { physical: ["float"] },
    });
    expect((await getDoc(oldSale)).data()).toEqual({ ts: 1, type: "buy", ledgerNote: "original" });
  },
  30000,
);

it.runIf(enabled)(
  "restores signed unsold copies to the original owner without changing sold copies, prior journals or unrelated stock",
  async () => {
    const item = {
      entryId: "stable-key",
      quantity: 3,
      name: "Ráichu",
      set: "Original",
      language: "Japanese",
      condition: "NM",
      buyPrice: 6.41,
      overridePrice: 24.5,
      nestedProviderFields: { id: 9201, notes: ["preserve"] },
      uncertainValue: null,
    };
    const stockRef = doc(db, "collections", uid);
    const old = (await getDoc(stockRef)).data() || {};
    const others = old.items || [];
    await setDoc(stockRef, { items: [...others, item] }, { merge: true });
    const packet = await dispatchStock(
      db,
      uid,
      target,
      "Shelf",
      [{ item, values: { cost: "6.41", ask: "24.50" } }],
      newTransferIdentity(),
    );
    const receiving = fixture("receive", packet);
    const [first, second, third] = receiving.inventoryIds;
    const returnId = crypto.randomUUID();
    const back = fixture("return", { returnId, unitIds: [first] });
    expect(fixture("return", { returnId, unitIds: [first] })).toEqual(back);
    expect(await importStockReturn(db, uid, back)).toBe(true);
    expect(await importStockReturn(db, uid, back)).toBe(false);
    expect(await importReceiveReceipt(db, uid, receiving)).toBe(false);
    const inventory = (await getDoc(stockRef)).data().items;
    expect(inventory).toEqual([...others, { ...item, quantity: 1 }]);
    await expect(importStockReturn(stranger, uid + "-stranger", back)).rejects.toThrow();
    const fake = structuredClone(back);
    fake.statement[5][0][2][0] = "Different card";
    await expect(importStockReturn(db, uid, fake)).rejects.toThrow();
    const secondReturn = fixture("return", { returnId: crypto.randomUUID(), unitIds: [second] });
    const edited = { ...item, name: "Different printing retained by vendor", quantity: 1 };
    await setDoc(stockRef, { items: [...others, edited] }, { merge: true });
    await importStockReturn(db, uid, secondReturn);
    const after = (await getDoc(stockRef)).data().items;
    expect(after.slice(0, -1)).toEqual([...others, edited]);
    expect(after.at(-1)).toMatchObject({
      name: item.name,
      quantity: 1,
      registerSourceEntryId: item.entryId,
      nestedProviderFields: item.nestedProviderFields,
    });
    expect(after.at(-1).entryId).not.toBe(item.entryId);
    expect(() => fixture("sell", first)).toThrow();
    const sale = fixture("sell", third).sales.find((row) => row.statement[5] === third);
    expect(await importRegisterSale(db, uid, sale)).toBe(true);
    expect(() => fixture("return", { returnId: crypto.randomUUID(), unitIds: [third] })).toThrow();
    expect((await getDoc(stockRef)).data().items).toEqual(after);
  },
  30000,
);
