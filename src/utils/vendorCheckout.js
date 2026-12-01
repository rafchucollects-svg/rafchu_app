import { minorUnitScale, minorUnits, priceInput, readAmount } from "./registerMoney";
import { getDocFromServer, runTransaction, serverTimestamp } from "firebase/firestore";
import { workspaceDoc as doc } from "./workspaceFirestore.js";
import { computeItemMetrics, convertCurrency, prepareTransactionRecord } from "./cardHelpers";
import { computeSalePayout, isConsignedItem } from "./consignmentHelpers";

const consignedStock = (item) => isConsignedItem(item) || item.consignment?.isConsigned === true;
const amountOrNull = (value) =>
  value == null || value === "" || !Number.isFinite(Number(value)) ? null : Number(value);
const amountIn = (value, target, source) =>
  target === source ? value : convertCurrency(value, target, source);
export const availableUnits = (item) => Number(item.quantity ?? 1);

export function saleAsk(item, currency) {
  const override = amountOrNull(item.overridePrice);
  if (override != null) return amountIn(override, currency, item.overridePriceCurrency || currency);
  const suggested = computeItemMetrics(item, currency).suggested;
  return suggested > 0 ? suggested : null;
}

// A basket must be reviewed again if the physical printing, terms or price changes.
function terms(item, currency) {
  return JSON.stringify([
    item.name,
    item.set,
    item.number,
    item.condition,
    item.language,
    item.variant,
    item.finish,
    item.isGraded,
    item.gradingCompany,
    item.grade,
    item.certNumber || item.gradedCertNumber || item.cardladderData?.slabSerial,
    item.acquisitionTransactionId,
    item.buyPrice,
    item.buyPriceCurrency,
    item.costBasis,
    item.costBasisCurrency,
    saleAsk(item, currency),
    consignedStock(item),
    item.consignment?.consignorId,
    item.consignment?.consignorName,
    item.consignment?.consignorPct,
  ]);
}

export function basketLine(item, currency, quantity = 1) {
  if (
    !item.entryId ||
    item.excludeFromSale ||
    !Number.isSafeInteger(availableUnits(item)) ||
    !Number.isSafeInteger(quantity) ||
    quantity <= 0 ||
    availableUnits(item) < quantity
  )
    throw new Error("This stock is unavailable.");
  const price = saleAsk(item, currency);
  return {
    entryId: item.entryId,
    name: item.name,
    quantity,
    unitPrice: price == null ? "" : priceInput(price, currency),
    terms: terms(item, currency),
  };
}

export function prepareSale(items, basket) {
  const { lines, currency, inputCurrency, agreedTotal } = basket;
  if (!lines.length) throw new Error("Add stock to the basket.");
  const factor = minorUnitScale(currency),
    inputFactor = minorUnitScale(inputCurrency);
  const selected = new Map();
  const values = lines.map((line) => {
    const matches = items.filter((item) => item.entryId === line.entryId);
    const item = matches[0];
    if (matches.length !== 1 || item.excludeFromSale || selected.has(item.entryId))
      throw new Error(line.name + " is unavailable. Remove it and review the basket.");
    const quantity = Number(line.quantity);
    if (
      !Number.isSafeInteger(quantity) ||
      quantity <= 0 ||
      !Number.isSafeInteger(availableUnits(item)) ||
      quantity > availableUnits(item)
    )
      throw new Error("Check the available quantity for " + line.name + ".");
    if (terms(item, currency) !== line.terms)
      throw new Error(line.name + " changed. Remove it and add the current stock again.");
    const price = amountOrNull(line.unitPrice);
    if (price == null || price < 0) throw new Error("Enter a unit price for " + line.name + ".");
    const units = readAmount(line.unitPrice, inputCurrency) * quantity;
    if (!Number.isSafeInteger(units)) throw new Error("The line total is too large to record.");
    selected.set(line.entryId, quantity);
    return units;
  });
  const sum = values.reduce((a, b) => a + b, 0);
  const inputUnits = agreedTotal === "" ? sum : readAmount(agreedTotal, inputCurrency);
  const primaryUnits = minorUnits(amountIn(inputUnits / inputFactor, currency, inputCurrency), currency);
  if (
    !Number.isSafeInteger(sum) ||
    ![inputUnits, primaryUnits].every((v) => Number.isSafeInteger(v) && v > 0)
  )
    throw new Error("Enter a positive sale total.");
  const weights = sum ? values : lines.map((l) => Number(l.quantity));
  const weightTotal = weights.reduce((a, b) => a + b, 0);
  let cumulative = 0,
    allocated = 0;
  const itemsOut = lines.map((line, index) => {
    const item = items.find((row) => row.entryId === line.entryId);
    cumulative += weights[index];
    const target = Math.round(primaryUnits * (cumulative / weightTotal));
    const totalPrice = (target - allocated) / factor;
    allocated = target;
    const quantity = Number(line.quantity),
      unitPrice = totalPrice / quantity;
    const rawBuy = amountOrNull(item.buyPrice);
    const buyPrice = rawBuy == null ? null : amountIn(rawBuy, currency, item.buyPriceCurrency || currency);
    const rawCost = amountOrNull(item.costBasis);
    const costBasis =
      buyPrice ??
      (rawCost == null ? null : amountIn(rawCost, currency, item.costBasisCurrency || currency));
    const sold = {
      entryId: item.entryId,
      name: item.name || null,
      set: item.set || null,
      number: item.number || null,
      condition: item.condition || null,
      language: item.language || null,
      finish: item.finish || null,
      variant: item.variant || null,
      certNumber: item.certNumber || item.gradedCertNumber || item.cardladderData?.slabSerial || null,
      quantity,
      unitPrice,
      totalPrice,
      buyPrice,
      costBasis,
      image: item.image || item.imageUrl || null,
      isGraded: Boolean(item.isGraded),
      gradingCompany: item.gradingCompany || null,
      grade: item.grade || null,
      acquisitionTransactionId: item.acquisitionTransactionId || null,
      taxAcquisition: item.taxAcquisition || null,
    };
    if (consignedStock(item)) {
      const split = computeSalePayout(item, unitPrice, quantity);
      const payout = minorUnits(split.consignorPayoutTotal, currency) / factor;
      sold.costBasis = 0;
      sold.consignment = {
        ...item.consignment,
        ...split,
        isConsigned: true,
        consignorPayoutTotal: payout,
        vendorCommissionTotal: (minorUnits(totalPrice, currency) - minorUnits(payout, currency)) / factor,
        payoutStatus: "pending",
      };
    }
    return sold;
  });
  const remaining = items.flatMap((item) => {
    if (!selected.has(item.entryId)) return [item];
    const left = availableUnits(item) - selected.get(item.entryId);
    return left ? [{ ...item, quantity: left }] : [];
  });
  const consigned = itemsOut.filter((line) => line.consignment);
  const consignedLines = consigned.map((l) => ({
    ...l.consignment,
    name: l.name,
    quantity: l.quantity,
    entryId: l.entryId,
  }));
  const payout = consigned.reduce(
    (t, l) => t + minorUnits(l.consignment.consignorPayoutTotal, currency),
    0,
  );
  const consignedGross = consigned.reduce((t, l) => t + minorUnits(l.totalPrice, currency), 0);
  const breakdown = consigned.length
    ? {
        hasConsignment: true,
        consignedLines,
        consignorPayoutTotal: payout / factor,
        vendorCommissionTotal: (consignedGross - payout) / factor,
        ownedRevenue: (primaryUnits - consignedGross) / factor,
        vendorTakeHome: (primaryUnits - payout) / factor,
      }
    : {};
  return {
    remaining,
    itemsOut,
    breakdown,
    total: primaryUnits / factor,
    originalTotal: inputUnits / inputFactor,
  };
}

export async function postSale(db, uid, basket) {
  const stockRef = doc(db, "collections", uid);
  const receiptRef = doc(db, "transactions", uid, "entries", basket.id);
  const legacyRef = doc(db, "vendor_transactions", basket.id);
  if (!basket.id || typeof basket.id !== "string") throw new Error("The basket has no receipt reference.");
  // Cloud Firestore returns maps in key order. Store the request signature as a string.
  const signature = JSON.stringify([
    basket.lines,
    basket.currency,
    basket.inputCurrency,
    basket.agreedTotal,
    basket.details,
  ]);
  return runTransaction(db, async (tx) => {
    const saved = await tx.get(receiptRef);
    if (saved.exists()) {
      if (saved.data().checkoutSignature !== signature)
        throw new Error("This basket already has a receipt. Start a new basket.");
      return saved.data().totalValue;
    }
    const stock = await tx.get(stockRef);
    const { remaining, itemsOut, total, originalTotal, breakdown } = prepareSale(
      stock.data()?.items || [],
      basket,
    );
    if (basket.reviewedTotal != null && basket.reviewedTotal !== total)
      throw new Error(
        "The currency conversion changed. Return to the basket to review the current amount.",
      );
    if ((stock.data()?.currency || basket.currency) !== basket.currency)
      throw new Error("Your primary currency changed. Start a new basket.");
    const shared = {
      ...basket.details,
      ...breakdown,
      currency: basket.currency,
      type: "sale",
      originalTotal,
      originalCurrency: basket.inputCurrency,
      inputCurrency: basket.inputCurrency,
      checkoutId: basket.id,
    };
    const { payload } = prepareTransactionRecord(
      db,
      uid,
      {
        ...shared,
        totalValue: total,
        itemsIn: [],
        itemsOut,
        notes: "Counter sale",
        source: "inventory_sale",
        checkoutSignature: signature,
      },
      { id: basket.id },
    );
    tx.update(stockRef, { items: remaining });
    tx.set(receiptRef, payload);
    tx.set(legacyRef, {
      ...shared,
      userId: uid,
      cards: itemsOut,
      totalAmount: total,
      timestamp: serverTimestamp(),
      createdAt: serverTimestamp(),
    });
    return total;
  }).catch(async (error) => {
    // A simultaneous retry can reach the create-only legacy ledger after the
    // other request commits. Rules can reject it before the SDK retries.
    if (
      ["permission-denied", "unavailable", "deadline-exceeded", "aborted", "unknown"].includes(error.code)
    ) {
      const receipt = await getDocFromServer(receiptRef).catch(() => null);
      if (receipt?.data()?.checkoutSignature === signature) return receipt.data().totalValue;
    }
    throw error;
  });
}
