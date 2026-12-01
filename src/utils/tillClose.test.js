import { describe, expect, it } from "vitest";
import { computeClose, dailyTill, drawerInput, tillDay, tillLine } from "./tillClose";
const timestamp = Date.parse("2026-07-14T21:15:00Z");
const base = { type: "sale", ts: timestamp, currency: "EUR", totalValue: 20, payment: { method: "cash", status: "completed" } };

describe("till close", () => {
  it("uses Helsinki trading days and original tender amounts", () => {
    expect(tillDay(timestamp)).toBe("2026-07-15");
    expect(tillDay({ seconds: timestamp / 1000 })).toBe("2026-07-15");
    expect(tillLine({ ...base, originalTotal: 23, originalCurrency: "USD" })).toMatchObject({ currency: "USD", signedMinor: 2300 });
    expect(tillLine({ ...base, inputCurrency: "USD" })).toMatchObject({ reason: "Missing amount or currency" });
  });

  it("keeps barter value, pending settlement, and unknown methods out of the drawer", () => {
    const rows = [
      { ...base, id: "cash" },
      { ...base, id: "card", payment: { method: "card", status: "completed" } },
      { ...base, id: "open", payment: { method: "cash", status: "pending" } },
      { ...base, id: "legacy", payment: null, paymentMethod: "cash" },
      { ...base, id: "trade", type: "trade", payment: { method: "trade", status: "completed" } },
      { ...base, id: "buy", type: "buy", totalValue: 4.12 },
      { ...base, id: "usd", originalTotal: 10, originalCurrency: "USD" },
    ];
    const lines = dailyTill(rows, "2026-07-15");
    const result = computeClose(lines, "2026-07-15", "EUR", {opening:"40", counted:"56", adjustment:"1",note:"Change added"});
    expect(result).toMatchObject({ cashMinor:1588, countedMinor:5600, expectedMinor:5688, varianceMinor:-88 });
    expect(result.lines).toHaveLength(6);
    expect(result.lines.filter(row => row.reason).map(row => row.id)).toEqual(["legacy","open","trade"]);
    expect(rows[5].totalValue).toBe(4.12);
  });

  it("uses only the actual trade cash leg and specified direction", () => {
    const trade = { ...base, type: "trade", cashAmount: 14, cashCurrency: "EUR", cashOriginalCurrency: "USD", cashOriginalAmount: 15, cashDirection: "out", payment: { method: "trade", status: "completed" } };
    expect(tillLine(trade)).toMatchObject({ currency:"USD", signedMinor:-1500, method:"cash" });
    expect(tillLine({ ...trade, cashDirection: "" }).reason).toMatch(/Unclassified/);
  });

  it("distinguishes empty inputs, zero closing cash, notes for non-log cash and zero-minor-unit currencies", () => {
    expect(() => drawerInput("", "EUR")).toThrow();
    expect(drawerInput("0", "ISK")).toBe(0);
    expect(() => drawerInput("0.5", "ISK")).toThrow();
    expect(() => computeClose([], "2026-12-01", "EUR", {opening:"0", counted:"0", adjustment:"-2"})).toThrow(/note/);
    expect(tillLine({ ...base, currency:undefined })).toMatchObject({ currency:null, reason:"Missing amount or currency" });
  });
});
