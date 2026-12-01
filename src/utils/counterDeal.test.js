import { describe, expect, it } from "vitest";
import { reviewCounterDeal, canTradeStock } from "./counterDeal";
import { convertCurrency } from "./cardHelpers";
import { buildTaxReadyTransaction } from "./transactionHelpers";
import { normalizePendingDeal, updatePendingDeals } from "./pendingDealHelpers";

const a = { entryId: "draft-a", id: "eng-id", name: "First", language: "Japanese", tcgid: "printing-1", finish: "Reverse", quantity: 2 };
const b = { entryId: "draft-b", name: "Second", quantity: 1 };
const owned = { entryId: "stock", name: "Binder copy", overridePrice: 100, quantity: 3, customHistory: { label: "retained" } };
function review(terms = {}) {
  return reviewCounterDeal({ id: "op", uid: "vendor", type: "buy", currency: "EUR", incoming: [
    { item: a, offer: 70, market: 100 }, { item: b, offer: 140, market: 200 },
  ], now: 1000, ...terms });
}

describe("reviewed inventory deals", () => {
  it("allocates a negotiated total in exact cents and preserves the scanned identity, suggested offer and actual unit basis", () => {
    const { transaction, received } = review({ negotiated: "290.01" });
    expect(transaction.suggestedTotal).toBe(280);
    expect(transaction.totalValue).toBe(290.01);
    expect(received.map(i => i.buyPrice)).toEqual([72.5, 72.5, 145.01]);
    expect(received[0]).toMatchObject({ language: "Japanese", tcgid: "printing-1", finish: "Reverse", acquisitionTransactionId: "op", taxAcquisition: { recordedCost: 72.5 } });
    const envelope = buildTaxReadyTransaction(transaction, { id: "op", uid: "vendor", now: 1000 });
    expect(envelope.itemsIn[1]).toMatchObject({ copyCosts: [145.01], marketTotal: 200, totalCost: 145.01 });
    expect(new Set(received.map(i => i.entryId)).size).toBe(3);
  });
  it("assigns an indivisible cent to one copy and handles a whole-unit currency", () => {
    expect(review({ incoming: [{ item: { ...a, quantity: 3 }, offer: 1, market: 1 }], negotiated: "1.00" }).received.map(i => i.buyPrice)).toEqual([0.34, 0.33, 0.33]);
    expect(review({ currency: "ISK", negotiated: "101" }).received.map(i => i.buyPrice)).toEqual([25, 25, 51]);
  });
  it.each([["in", 100, 120], ["out", 120, 100]])("accounts for cash %s with partial stock, lineage and no invented cost basis", (cashDirection, expected, given) => {
    const { transaction, before, remaining } = review({ type: "trade", incoming: [{ item: a, offer: 40, market: 50 }], outgoing: [{ item: owned, quantity: 1 }], cashDirection, cashAmount: "20" });
    expect(transaction.totalValue).toBe(expected);
    expect(transaction.itemsOut[0]).toMatchObject({ quantity: 1, totalPrice: given, inventoryEntryId: "stock", costBasis: null });
    expect(before).toEqual([owned]); expect(remaining).toEqual([{ ...owned, quantity: 2 }]);
  });
  it("uses the reviewed source currency and records the units that were given at the negotiated value", () => {
    const { transaction } = review({ type: "trade", inputCurrency: "USD", negotiated: "101.25", cashCurrency: "USD", cashDirection: "out", cashAmount: "1.25", outgoing: [{ item: owned, quantity: 2 }] });
    expect(transaction.originalTotal).toBe(101.25);
    expect(transaction.totalValue).toBe(Math.round(convertCurrency(101.25, "EUR", "USD") * 100) / 100);
    expect(transaction.cashOriginalAmount).toBe(1.25);
    expect(transaction.itemsOut[0].totalPrice).toBeCloseTo(transaction.totalValue - transaction.cashAmount, 6);
  });
  it("blocks missing values, impossible quantities, duplicate outgoing selection, excluded and consigned inventory", () => {
    expect(() => review({ incoming: [{ item: a, offer: 0, market: 0 }] })).toThrow("unit value");
    for (const change of [{ excludeFromSale: true }, { acquiredVia: "consigned" }, { isConsigned: true }, { quantity: 0 }]) {
      expect(canTradeStock({ ...owned, ...change })).toBe(false);
    }
    expect(() => review({ type: "trade", outgoing: [{ item: owned, quantity: 4 }] })).toThrow("remain");
    expect(() => review({ type: "trade", outgoing: [{ item: owned }, { item: owned }] })).toThrow("twice");
    expect(() => review({ negotiated: "0" })).toThrow("positive");
    expect(() => review({ negotiated: "18.345" })).toThrow("decimal places");
    expect(() => review({ type: "trade", outgoing: [{ item: owned }], negotiated: "5", cashAmount: "20", cashDirection: "out" })).toThrow("outgoing cards");
  });
});

it("preserves concurrent pending drafts and refuses stale modifications", () => {
  const draft = normalizePendingDeal({ id: "d", date: new Date(10).toISOString(), items: [a], revision: 1, tradeTerms: { cashDirection: "out" } });
  const neighbor = { ...draft, id: "e", date: new Date(20).toISOString() };
  const edited = { ...draft, revision: 2, negotiatedTotal: "75" };
  const data = { buyDeals: [draft, neighbor] };
  expect(updatePendingDeals(data, { id: "d", expected: draft, add: edited })).toEqual([edited, neighbor]);
  expect(() => updatePendingDeals({ buyDeals: [edited] }, { id: "d", remove: draft })).toThrow("changed");
  expect(() => updatePendingDeals({ buyDeals: [] }, { id: "d", expected: draft, add: edited })).toThrow("changed");
});

it("keeps ISK sale allocations in whole units, EUR fractions in cents and original foreign tender intact", async () => {
  const { basketLine, prepareSale } = await import("./vendorCheckout");
  const consigned = { entryId: "card-a", name: "Consigned", overridePrice: 3500, quantity: 3, isConsigned: true, consignment: { consignorPct: 65 } };
  const bought = { entryId: "card-b", name: "Owned", overridePrice: 4200, quantity: 2, buyPrice: 1.5, buyPriceCurrency: "EUR" };
  const lines = [basketLine(consigned, "ISK", 2), basketLine(bought, "ISK")];
  const sale = { lines, currency: "ISK", inputCurrency: "ISK", agreedTotal: "10001" };
  const { itemsOut, breakdown } = prepareSale([consigned, bought], sale);
  expect(itemsOut.map(row => row.totalPrice)).toEqual([6251, 3750]);
  expect(breakdown.consignorPayoutTotal).toBe(4063);
  expect(lines[0].unitPrice).toBe("3500");
  expect(itemsOut[1].costBasis).toBe(convertCurrency(1.5, "ISK", "EUR"));
  expect(() => prepareSale([consigned, bought], { ...sale, agreedTotal: "1000.25" })).toThrow("decimal places");
  const foreign = prepareSale([consigned, bought], { ...sale, lines: lines.map(line => ({ ...line, unitPrice: "22.79" })), inputCurrency: "EUR", agreedTotal: "52.39" });
  expect(foreign.originalTotal).toBe(52.39);
  expect(foreign.total).toBe(Math.round(convertCurrency(52.39, "ISK", "EUR")));
  expect(() => prepareSale([{ ...consigned, consignment: { consignorPct: 75 } }, bought], sale)).toThrow("changed");
});
