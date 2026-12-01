import { describe, expect, it } from "vitest";
import { rankScannedPrintings, reviewedScanLine, scanReady } from "./dealPhotoReview";

describe("deal photo review", () => {
  const detected = { name: "Mew", setName: "Promo", collectorNumber: "009/050", language: "EN" };
  const makeCard = (id, patch) => ({ id, name: "Mew", set: "Promo", number: "9", ...patch });

  it("disambiguates collector numbers, set, suffixes, language and finish", () => {
    const data = [
      makeCard("JP", { language: "JP" }), makeCard("number", { number: "009/049" }),
      makeCard("set", { set: "Base" }), makeCard("suffix", { name: "Mew ex" }),
      makeCard("holo", { variant: "Holo" }), makeCard("reverse", { variant: "Reverse" }),
    ];
    expect(rankScannedPrintings({ ...detected, finish: "Holo" }, data).filter((entry) => entry.exact)
      .map((entry) => entry.card.id)).toEqual(["holo"]);
    expect(rankScannedPrintings({ ...detected, setName: "" }, data).some((entry) => entry.exact)).toBe(false);
    expect(rankScannedPrintings(detected, data).some((entry) => entry.card.id === "JP")).toBe(false);
  });

  it("keeps incomplete or fractional lines out of a purchase; preserves manual finish and the entered currency", () => {
    const draft = { detected: { ...detected, variant: "Reverse" }, language: "English", quantity: 2,
      confirmed: true, isGraded: true, gradingCompany: "CGC", grade: "9", manualPrice: "12.5",
      manualPriceCurrency: "GBP", condition: "NM" };
    expect(scanReady(draft)).toBe(true);
    for (const change of [{ quantity: "1.5" }, { grade: "" }, { quantity: "" }, { confirmed: false }, { manualPrice: "-5" }])
      expect(scanReady({ ...draft, ...change })).toBe(false);
    expect(reviewedScanLine(draft)).toMatchObject({
      variant: "Reverse", quantity: 2, grade: "9", gradedPriceCurrency: "GBP", prices: {},
    });
  });
});
