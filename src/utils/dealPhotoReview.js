const languages = {
  EN: "English",
  JA: "Japanese",
  JP: "Japanese",
  KR: "Korean",
  KO: "Korean",
  CN: "Chinese",
  ZH: "Chinese",
  FR: "French",
  DE: "German",
  ES: "Spanish",
  IT: "Italian",
  PT: "Portuguese",
};
export const SCAN_LANGUAGES = [...new Set(Object.values(languages))];

export function scanLanguage(value) {
  const text = String(value || "").trim();
  return (
    languages[text.toUpperCase()] ||
    SCAN_LANGUAGES.find((name) => name.toLowerCase() === text.toLowerCase()) ||
    text
  );
}

export function scanCatalogScope(language) {
  return { English: "english", Japanese: "japanese" }[scanLanguage(language)] || null;
}

function cardNumber(value) {
  return String(value || "")
    .trim()
    .replace(/^#/, "")
    .toLowerCase()
    .split("/")
    .map((part) => part.trim().replace(/(^|\D)0+(?=\d)/g, "$1"));
}

export function rankScannedPrintings(detected, results) {
  const normalize = (value) =>
    String(value || "")
      .toLowerCase()
      .trim();
  const detectedName = normalize(detected.name);
  const [number, total] = cardNumber(detected.collectorNumber);
  const detectedSet = normalize(detected.setName);
  const language = scanLanguage(detected.language);
  return results
    .filter(
      (result) =>
        scanLanguage(
          result.language || (result.isJapanese || result._isJapaneseCard ? "Japanese" : "English"),
        ) === language,
    )
    .map((card) => {
      const [base, count] = cardNumber(card.number);
      const exactNumber = !!number && base === number && (!total || !count || count === total);
      const exactName = !!detectedName && normalize(card.name) === detectedName;
      const exactSet =
        !!detectedSet && [card.setName, card.set].some((set) => normalize(set) === detectedSet);
      const detectedVariant = normalize(detected.variant || detected.finish);
      const sameVariant = !detectedVariant || detectedVariant === normalize(card.variant || card.finish);
      const exact = exactName && exactNumber && exactSet && sameVariant;
      return { card, exact, score: Number(exactName) * 4 + Number(exactNumber) * 4 + Number(exactSet) * 2 };
    })
    .sort((a, b) => b.score - a.score);
}

export function reviewedScanLine(card) {
  const match = card.match;
  const quantity = Number(card.quantity);
  const language = scanLanguage(match?.language || card.language);
  return {
    id: match?.id ?? card._scanId,
    name: match?.name || card.detected.name || "",
    set: match?.set || card.detected.setName || "",
    number: match?.number || card.detected.collectorNumber || "",
    rarity: match?.rarity || card.detected.rarity || "",
    image: match?.image || "",
    language,
    isJapanese: language === "Japanese",
    ...Object.fromEntries(
      [
        "tcgid",
        "cardmarketId",
        "cardMarketId",
        "tcgplayerId",
        "tcgPlayerId",
        "providerIds",
        "links",
        "variant",
        "finish",
        "dataSource",
        "setCode",
        "setName",
        "pricesLastUpdated",
      ]
        .filter((key) => match?.[key] != null)
        .map((key) => [key, match[key]]),
    ),
    ...(!match && card.detected.variant ? { variant: card.detected.variant.trim() } : {}),
    prices: match?.prices || {},
    condition: card.condition,
    quantity,
    isGraded: card.isGraded,
    gradingCompany: card.isGraded ? card.gradingCompany : null,
    grade: card.isGraded ? card.grade : null,
    gradedPrice: card.isGraded && card.manualPrice ? card.manualPrice : null,
    gradedPriceCurrency: card.isGraded ? card.manualPriceCurrency : null,
    manualPrice: !card.isGraded && card.manualPrice ? card.manualPrice : null,
    manualPriceCurrency: card.manualPriceCurrency,
    notes: "",
    isManualEntry: !match || !!card.manualPrice,
    _fromScan: true,
  };
}

export function scanReady(card) {
  const n = Number(card.quantity);
  return Boolean(
    card.confirmed &&
      (card.match?.name || card.detected.name || "").trim() &&
      Number.isSafeInteger(n) &&
      n > 0 &&
      n <= 999 &&
      (!card.isGraded || card.grade) &&
      (card.manualPrice === "" ||
        (Number.isFinite(Number(card.manualPrice)) && Number(card.manualPrice) >= 0)),
  );
}
