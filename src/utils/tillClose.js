export const TILL_ZONE = "Europe/Helsinki";
const dayFormat = new Intl.DateTimeFormat("sv-SE", {
  timeZone: TILL_ZONE,
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
});
const completed = new Set(["completed", "settled", "paid"]);
const electronic = new Set(["card", "bank_transfer", "wise", "mobilepay", "paypal"]);

export function tillDay(value) {
  if (value == null || value === "") return null;
  const time =
    value instanceof Date
      ? value
      : value.toDate?.() || new Date(typeof value.seconds === "number" ? value.seconds * 1000 : value);
  return Number.isFinite(time.getTime()) ? dayFormat.format(time) : null;
}

function currencyCode(value) {
  const code = String(value || "")
    .trim()
    .toUpperCase();
  return /^[A-Z]{3}$/.test(code) ? code : null;
}

export function minorScale(currency) {
  const digits = new Intl.NumberFormat("en", { style: "currency", currency }).resolvedOptions()
    .maximumFractionDigits;
  return 10 ** digits;
}

function recordedMinor(value, currency) {
  if (!currency || value == null || value === "" || !["number", "string"].includes(typeof value))
    return null;
  const number = Number(value);
  if (!Number.isFinite(number) || number < 0) return null;
  const rounded = Math.round((number + Number.EPSILON) * minorScale(currency));
  return Number.isSafeInteger(rounded) ? rounded : null;
}

export function tillLine(tx) {
  const type = String(tx.type || "").toLowerCase();
  const trade = type === "trade";
  const method = String(tx.payment?.method || tx.paymentMethod || "")
    .trim()
    .toLowerCase();
  const status = String(tx.payment?.status || tx.paymentStatus || "")
    .trim()
    .toLowerCase();
  const day = tillDay(
    tx.payment?.paidAt || tx.paidAt || tx.ts || tx.occurredAt || tx.transactionDate || tx.timestamp,
  );
  const primary = currencyCode(tx.currency || tx.totals?.currency);
  let currency, amount, direction;
  if (trade) {
    const cash = tx.cash || {};
    const hasOriginal = (cash.originalAmount ?? tx.cashOriginalAmount) != null;
    currency = currencyCode(
      hasOriginal
        ? cash.originalCurrency || tx.cashOriginalCurrency || cash.currency || tx.cashCurrency
        : cash.currency || tx.cashCurrency || primary,
    );
    amount = hasOriginal ? (cash.originalAmount ?? tx.cashOriginalAmount) : (cash.amount ?? tx.cashAmount);
    direction = cash.direction || tx.cashDirection;
  } else {
    currency = currencyCode(
      tx.totals?.originalCurrency || tx.originalCurrency || tx.inputCurrency || primary,
    );
    amount =
      tx.totals?.originalGross ??
      tx.originalTotal ??
      (currency === primary ? (tx.totalValue ?? tx.totals?.gross ?? tx.totalAmount) : null);
    direction = { sale: "in", sell: "in", buy: "out", purchase: "out", refund: "out" }[type];
  }
  const minor = recordedMinor(amount, currency);
  const line = {
    id: String(tx.id),
    type,
    method,
    status,
    day,
    currency,
    minor,
    direction: direction || null,
  };
  if (trade && (amount == null || Number(amount) === 0))
    return { ...line, reason: "Barter with no recorded cash" };
  if (!["in", "out"].includes(direction)) return { ...line, reason: "Unclassified movement" };
  if (minor == null) return { ...line, reason: "Missing amount or currency" };
  if (status && !completed.has(status)) return { ...line, reason: "Settlement " + status };
  if (!status) return { ...line, reason: "Settlement unconfirmed" };
  const tender = trade && (!method || method === "trade") ? "cash" : method;
  if (tender !== "cash" && !electronic.has(tender))
    return { ...line, reason: "Payment method unclassified" };
  return { ...line, method: tender, reason: "", signedMinor: direction === "in" ? minor : -minor };
}

export function dailyTill(rows, day) {
  return rows
    .map(tillLine)
    .filter((row) => row.day === day)
    .sort((a, b) => a.id.localeCompare(b.id));
}

export function drawerInput(text, currency, allowNegative = false) {
  const raw = String(text).trim();
  const scale = minorScale(currency);
  const decimals = Math.log10(scale);
  const pattern = new RegExp(
    "^" + (allowNegative ? "-?" : "") + "\\d+" + (decimals ? "(?:\\.\\d{1," + decimals + "})?" : "") + "$",
  );
  if (!pattern.test(raw)) throw new Error("Enter a valid amount in " + currency + ".");
  const value = Math.round(Number(raw) * scale);
  if (!Number.isSafeInteger(value)) throw new Error("The drawer amount is too large.");
  return value;
}

export function computeClose(lines, day, currency, { opening, counted, adjustment = "", note = "" }) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(day) || !currencyCode(currency))
    throw new Error("Choose a date and currency.");
  const openingMinor = drawerInput(opening, currency);
  const countedMinor = drawerInput(counted, currency);
  const adjustmentMinor = drawerInput(adjustment || "0", currency, true);
  if (adjustmentMinor && !note.trim()) throw new Error("Describe the cash movement in the note.");
  const selected = lines.filter((line) => line.currency === currency || !line.currency);
  const cashMinor = selected.reduce(
    (total, row) => total + (row.method === "cash" && !row.reason ? row.signedMinor : 0),
    0,
  );
  const expectedMinor = openingMinor + adjustmentMinor + cashMinor;
  const varianceMinor = countedMinor - expectedMinor;
  if (![cashMinor, expectedMinor, varianceMinor].every(Number.isSafeInteger))
    throw new Error("The drawer total is too large.");
  return {
    version: 1,
    day,
    currency,
    timeZone: TILL_ZONE,
    openingMinor,
    countedMinor,
    adjustmentMinor,
    cashMinor,
    expectedMinor,
    varianceMinor,
    note: note.trim(),
    lines: selected,
  };
}
