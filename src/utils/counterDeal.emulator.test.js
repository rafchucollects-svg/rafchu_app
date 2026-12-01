// @vitest-environment node
import process from "node:process";
import { afterAll, beforeAll, expect, it, vi } from "vitest";
import { initializeTestEnvironment } from "@firebase/rules-unit-testing";
import { collection, doc, getDoc, getDocs, setDoc } from "firebase/firestore";
import { reviewCounterDeal } from "./counterDeal";
import { prepareTransactionRecord } from "./cardHelpers";
import { saveItemChanges } from "./inventoryStore";

const enabled = process.env.FIRESTORE_EMULATOR_HOST === "127.0.0.1:8080";
const uid = "counter-deal-" + Date.now();
let env, db, stock;
beforeAll(async () => {
  if (!enabled) return;
  env = await initializeTestEnvironment({ projectId: "demo-rafchu-review", firestore: { host: "127.0.0.1", port: 8080 } });
  db = env.authenticatedContext(uid).firestore();
  stock = doc(db, "collections", uid);
  vi.stubGlobal("window", new EventTarget());
});
afterAll(async () => { if (env) await env.cleanup(); vi.unstubAllGlobals(); });
const owned = { entryId: "copy", quantity: 1, name: "Original binder copy", buyPrice: 21, overridePrice: 100, oldBusinessField: "preserve" };
const other = { entryId: "legacy", quantity: 3, name: "Legacy row", opaque: { unknown: true } };
const inbound = { entryId: "draft-line", id: "card-001", name: "Incoming", quantity: 2, language: "Japanese" };

function agree(id, type, extra = {}) {
  const review = reviewCounterDeal({ id, type, currency: "EUR", uid, now: 10000, incoming: [{ item: inbound, offer: 15, market: 25 }],
    outgoing: type === "trade" ? [{ item: owned, quantity: 1 }] : [], ...extra });
  const receipt = prepareTransactionRecord(db, uid, review.transaction, { id });
  return () => saveItemChanges(stock, review.before, [...review.remaining, ...review.received], {}, {
    ...receipt, agreement: review, pendingId: review.pending?.[0]?.expected.id,
  });
}

it.runIf(enabled)("posts one of two competing trades, rolls back the loser, and survives an exact receipt retry", async () => {
  await setDoc(stock, { items: [owned, other], historyMarker: "unchanged" });
  const a = agree("trade-a", "trade", { cashDirection: "out", cashAmount: "20" });
  const b = agree("trade-b", "trade", { cashDirection: "in", cashAmount: "20" });
  const results = await Promise.allSettled([a(), b()]);
  expect(results.filter(result => result.status === "fulfilled")).toHaveLength(1);
  expect(results.find(result => result.status === "rejected").reason.message).toMatch(/changed after review/);
  const post = results[0].status === "fulfilled" ? a : b;
  const stockAfter = (await getDoc(stock)).data();
  expect(stockAfter.historyMarker).toBe("unchanged");
  expect(stockAfter.items).toContainEqual(other);
  expect(stockAfter.items).toHaveLength(3);
  const receiptRows = await getDocs(collection(db, "transactions", uid, "entries"));
  expect(receiptRows.size).toBe(1);
  const receipt = receiptRows.docs[0].data();
  expect(receipt.itemsOut[0].costBasis).toBe(21);
  const expected = receipt.cash.direction === "out" ? 120 : 50;
  expect(receipt.totalValue).toBe(expected);
  expect(await post()).toEqual(stockAfter.items);
  expect((await getDoc(stock)).data()).toEqual(stockAfter);
}, 20000);

it.runIf(enabled)("consumes only the selected lines from a saved draft, rejects a competing purchase and preserves unrelated drafts", async () => {
  const draft = { id: "source", date: new Date(10).toISOString(), revision: 1, description: "Buy-in", items: [inbound, { entryId: "later", name: "Later" }] };
  const untouched = { id: "other", items: [{ entryId: "other-line" }] };
  const ref = doc(db, "pendingDeals", uid);
  await setDoc(ref, { buyDeals: [draft, untouched], legacyBookkeeping: "keep" });
  const terms = { negotiated: "29.01", pending: [{ expected: draft, selectedIds: [inbound.entryId] }] };
  const purchased = agree("buy-partial", "buy", terms);
  const competing = agree("buy-another", "buy", terms);
  await purchased();
  expect((await getDoc(doc(db, "transactions", uid, "entries", "buy-partial"))).data().itemsIn[0].copyCosts).toEqual([14.51, 14.5]);
  await expect(competing()).rejects.toThrow("edited on another device");
  const pending = (await getDoc(ref)).data();
  expect(pending.legacyBookkeeping).toBe("keep");
  expect(pending.buyDeals).toContainEqual(untouched);
  expect(pending.buyDeals.find(d => d.id === "source").items.map(i => i.entryId)).toEqual(["later"]);
  expect((await getDoc(doc(db, "transactions", uid, "entries", "buy-another"))).exists()).toBe(false);
  await purchased();
}, 20000);

it.runIf(enabled)("posts checkout to both existing ledgers and retries across devices without paying a consignor twice", async () => {
  const { basketLine, postSale } = await import("./vendorCheckout");
  const consigned = { entryId: "cons", name: "Consigned card", quantity: 3, overridePrice: 35, isConsigned: true,
    consignment: { consignorName: "Fixture", consignorPct: 60, agreement: "old agreement" } };
  const acquired = { entryId: "owned", name: "Acquired card", buyPrice: 18.5, quantity: 1, overridePrice: 60,
    taxAcquisition: { documentNumber: "ORIGINAL" }, acquisitionTransactionId: "original-buy" };
  await setDoc(stock, { currency: "EUR", items: [other, acquired, consigned], legacy: "retain" });
  const basket = { id: uid + "-sale", currency: "EUR", inputCurrency: "EUR", lines: [basketLine(acquired, "EUR"), basketLine(consigned, "EUR", 2)], agreedTotal: "120.03", details: { paymentMethod: "cash" } };
  const outcomes = await Promise.allSettled([postSale(db, uid, basket), postSale(db, uid, basket)]);
  expect(outcomes.map(result => result.status === "fulfilled" ? result.value : result.reason.message)).toEqual([120.03, 120.03]);
  expect((await getDoc(stock)).data()).toMatchObject({ legacy: "retain", items: [other, { ...consigned, quantity: 1 }] });
  const receipt = (await getDoc(doc(db, "transactions", uid, "entries", basket.id))).data();
  const legacy = (await getDoc(doc(db, "vendor_transactions", basket.id))).data();
  expect(receipt.itemsOut[0]).toMatchObject({ buyPrice: 18.5, acquisitionTransactionId: "original-buy", taxAcquisition: acquired.taxAcquisition });
  expect(receipt.itemsOut[1].consignment).toMatchObject({ consignorName: "Fixture", consignorPct: 60, agreement: "old agreement", payoutStatus: "pending" });
  expect(legacy.consignorPayoutTotal).toBe(receipt.consignorPayoutTotal);
  expect(receipt.vendorTakeHome + receipt.consignorPayoutTotal).toBeCloseTo(120.03, 6);
  await expect(postSale(db, uid, { ...basket, agreedTotal: "140" })).rejects.toThrow("already has a receipt");
  await expect(postSale(db, uid, { ...basket, id: uid+"-racing-sale" })).rejects.toThrow("unavailable");
}, 20000);
