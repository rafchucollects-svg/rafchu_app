import { describe, expect, it } from "vitest";
import { cleanLocation, itemQuantity, recordObservation, scannedEntry, stockAtLocation, stockLabelLink, stocktakeRows } from "./stockControl";

const stock = [
  { entryId: "a", name: "First", quantity: 3, consignment: { consignorId: 7 }, excludeFromSale: true, cost: null, importedField: { keep: true } },
  { entryId: "b", name: "Second" },
  { entryId: "c", name: "Third", quantity: 2 },
];

describe("physical stock control", () => {
  it("uses the existing row ID and only includes the shelf's stock, including exclusions and consignments", () => {
    const source = structuredClone(stock);
    expect(stockAtLocation(stock, [{ entryId: "b", location: "Table 2" }], "")).toEqual([
      { entryId: "a", name: "First", quantity: 3 }, { entryId: "c", name: "Third", quantity: 2 },
    ]);
    expect(itemQuantity(stock[1])).toBe(1);
    expect(itemQuantity({ quantity: "0" })).toBe(0);
    expect(stock).toEqual(source);
  });

  it("rejects ambiguous legacy IDs and invalid stock quantities before a physical count", () => {
    for (const items of [[stock[0], stock[0]], [{}], [{entryId:"x",quantity:"many"}]]) {
      expect(() => stockAtLocation(items, [], "")).toThrow();
    }
    expect(cleanLocation("   Show   box  ")).toBe("Show box");
  });

  it("accepts a pasted Rafchu QR link or raw ID, including old IDs with punctuation", () => {
    const origin = "https://rafchu-tcg-app.web.app";
    const id = "old:/ä?31&/hello";
    expect(scannedEntry(stockLabelLink(origin, id), origin)).toBe(id);
    expect(scannedEntry(" abc-1 ", origin)).toBe("abc-1");
    expect(() => scannedEntry(stockLabelLink("https://another-store.test", id), origin)).toThrow();
    expect(() => scannedEntry(origin + "/catalog?entry=x", origin)).toThrow();
  });

  it("requires an explicit revision-matched recount and retains other devices' counts", () => {
    const count = { status: "open", observations: [] };
    count.observations = recordObservation(count, "x", "0", null, "Unknown");
    expect(() => recordObservation(count, "x", "2", null, "Unknown")).toThrow(/already/);
    count.observations = recordObservation(count, "y", "2", null, "Second");
    count.observations = recordObservation(count, "x", "2", 1, "Unknown");
    expect(count.observations.map(row => [row.entryId, row.quantity, row.revision])).toEqual([["y", 2, 1], ["x", 2, 2]]);
    expect(() => recordObservation(count, "x", "0", 1, "Unknown")).toThrow(/Another/);
    expect(() => recordObservation(count, "z", "", null, "Invalid")).toThrow();
    expect(() => recordObservation({ ...count, status: "closed" }, "z", "2", null, "Closed")).toThrow(/closed/);
  });

  it("records missing, unexpected, moved and newly received units against their opening snapshot", () => {
    const opened = stockAtLocation(stock.slice(0, 2), [], "");
    const closed = stockAtLocation([{ ...stock[0], quantity: 1 }, stock[2]], [], "");
    const rows = stocktakeRows(opened, [{ entryId: "a", name: "First", quantity: 1 }, { entryId: "unknown", name: "Old label", quantity: 2 }], closed);
    expect(rows.map(row => [row.entryId, row.expected, row.counted, row.current, row.changed, row.difference])).toEqual([
      ["a", 3, 1, 1, true, -2], ["b", 1, 0, 0, true, -1], ["unknown", 0, 2, 0, false, 2], ["c", 0, 0, 2, true, 0],
    ]);
  });
});
