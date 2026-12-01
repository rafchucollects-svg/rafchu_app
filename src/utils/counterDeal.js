import { minorUnitScale as scale, minorUnits, readAmount } from "./registerMoney";
import { computeItemMetrics, convertCurrency } from "./cardHelpers";
import { isConsignedItem } from "./consignmentHelpers";

export function canTradeStock(item) {
  return Boolean(
    item?.entryId &&
      !item.excludeFromSale &&
      !isConsignedItem(item) &&
      !item.consignment?.isConsigned &&
      Number.isSafeInteger(Number(item.quantity ?? 1)) &&
      Number(item.quantity ?? 1) > 0,
  );
}

// Split whole minor units by largest remainder. Ties follow the reviewed copy order.
function splitCopies(total, rows) {
  if (!Number.isSafeInteger(total)) throw new Error("The deal total is too large to record accurately.");
  if (rows.reduce((n, row) => n + row.quantity, 0) > 10000)
    throw new Error("These copies exceed the size of one inventory record. Review a smaller lot.");
  const copies = rows.flatMap((row, line) =>
    Array.from({ length: row.quantity }, () => ({ line, weight: BigInt(row.weight) })),
  );
  const weight = copies.reduce((sum, copy) => sum + copy.weight, 0n);
  if (!weight) throw new Error("Enter a unit value for the selected cards before reviewing the deal.");
  let allocated = 0;
  copies.forEach((copy) => {
    const weighted = BigInt(total) * copy.weight;
    copy.amount = Number(weighted / weight);
    copy.remainder = weighted % weight;
    allocated += copy.amount;
  });
  const ranked = [...copies].sort((a, b) =>
    a.remainder === b.remainder ? 0 : a.remainder > b.remainder ? -1 : 1,
  );
  for (let i = 0; i < total - allocated; i++) ranked[i].amount++;
  const amounts = rows.map(() => []);
  for (const copy of copies) amounts[copy.line].push(copy.amount);
  return amounts;
}

function validatedQuantity(value) {
  const quantity = Number(value ?? 1);
  if (!Number.isSafeInteger(quantity) || quantity <= 0)
    throw new Error("Enter a positive whole quantity for each card.");
  return quantity;
}

function printing(item) {
  const fields = [
    "name",
    "set",
    "number",
    "rarity",
    "language",
    "isJapanese",
    "condition",
    "finish",
    "variant",
    "edition",
    "firstEdition",
    "printing",
    "cardmarketId",
    "cardMarketId",
    "tcgplayerId",
    "tcgPlayerId",
    "tcgid",
    "tcgdexId",
    "catalogId",
    "providerIds",
    "links",
    "dataSource",
    "setCode",
    "setName",
    "pricesLastUpdated",
    "isGraded",
    "gradingCompany",
    "grade",
    "certificateNumber",
    "certNumber",
    "certificationNumber",
    "gradedPrice",
    "gradedPriceCurrency",
    "isManualEntry",
    "manualPrice",
    "manualPriceCurrency",
    "notes",
    "prices",
  ];
  const identity = Object.fromEntries(
    fields.filter((key) => item[key] != null).map((key) => [key, item[key]]),
  );
  return {
    ...identity,
    id: item.baseId || item.id || "",
    name: item.name || "",
    condition: item.condition || "NM",
    image: item.image || item.imageUrl || "",
  };
}

const sum = (numbers) => numbers.reduce((a, b) => a + b, 0);
const requirePositive = (value, message) => {
  if (!(value > 0)) throw new Error(message);
  return value;
};

export function reviewCounterDeal({
  type,
  currency,
  inputCurrency = currency,
  negotiated = "",
  incoming,
  outgoing = [],
  cashAmount = "",
  cashCurrency = currency,
  cashDirection = "in",
  details = {},
  now,
  id,
  uid,
  pending = null,
}) {
  if (!incoming.length) throw new Error("Select at least one incoming card.");
  if (new Set(incoming.map((row) => row.item.entryId)).size !== incoming.length)
    throw new Error("Each incoming line needs a unique ID.");
  const factor = scale(currency);
  const incomingRows = incoming.map(({ item, offer, market }) => ({
    item,
    market,
    quantity: validatedQuantity(item.quantity),
    weight: requirePositive(
      minorUnits(offer, currency),
      `Enter a unit value for ${item.name || "each incoming card"}.`,
    ),
  }));
  const outRows = outgoing.map(({ item, quantity, unitAmount }) => {
    if (!canTradeStock(item)) throw new Error("Choose available, vendor-owned stock for this trade.");
    const take = validatedQuantity(quantity);
    if (take > Number(item.quantity ?? 1))
      throw new Error(`Only ${item.quantity ?? 1} of ${item.name} remain.`);
    const value =
      unitAmount == null || unitAmount === ""
        ? minorUnits(computeItemMetrics(item, currency).suggested, currency)
        : readAmount(unitAmount, currency);
    return {
      item,
      quantity: take,
      weight: requirePositive(value, `Enter an agreed value for ${item.name}.`),
    };
  });
  if (type === "trade" && !outRows.length)
    throw new Error("Choose the inventory you are giving in this trade.");
  if (new Set(outRows.map((row) => row.item.entryId)).size !== outRows.length)
    throw new Error("An outgoing inventory entry is selected twice.");
  const originalCash =
    type === "trade" && cashAmount !== "" ? readAmount(cashAmount, cashCurrency) / scale(cashCurrency) : 0;
  const cash = minorUnits(convertCurrency(originalCash, currency, cashCurrency), currency);
  const suggested = sum(incomingRows.map((row) => row.weight * row.quantity));
  const given = sum(outRows.map((row) => row.weight * row.quantity));
  const cashPaid = cashDirection === "out" ? cash : -cash;
  const enteredTotal =
    negotiated !== "" ? readAmount(negotiated, inputCurrency) / scale(inputCurrency) : null;
  // For a trade the customer paying cash brings cards plus that cash.
  // When the vendor pays cash the consideration is outgoing stock plus cash.
  const cardsReceived = sum(
    incomingRows.map(
      (row) => (row.market > 0 ? minorUnits(row.market, currency) : row.weight) * row.quantity,
    ),
  );
  const acquisition =
    enteredTotal != null
      ? minorUnits(convertCurrency(enteredTotal, currency, inputCurrency), currency)
      : type === "buy"
        ? suggested
        : cashPaid < 0
          ? cardsReceived
          : given + cashPaid;
  requirePositive(
    acquisition,
    "The agreed incoming lot must have a positive value. Check the cash difference or enter a negotiated lot total.",
  );
  const outgoingTotal =
    type === "trade"
      ? requirePositive(acquisition - cashPaid, "The agreed outgoing cards must have a positive value.")
      : 0;
  const incomingCosts = splitCopies(acquisition, incomingRows);
  const outgoingAmounts = type === "trade" ? splitCopies(outgoingTotal, outRows) : [];
  const originalTotal =
    enteredTotal ??
    minorUnits(convertCurrency(acquisition / factor, inputCurrency, currency), inputCurrency) /
      scale(inputCurrency);
  const itemsIn = incomingRows.map(({ item, quantity, market, weight }, index) => {
    const costs = incomingCosts[index];
    const total = sum(costs) / factor;
    return {
      ...printing(item),
      quantity,
      unitPrice: market,
      totalPrice: market * quantity,
      marketValue: market * quantity,
      suggestedUnitCost: weight / factor,
      totalCost: total,
      unitCost: total / quantity,
      copyCosts: costs.map((c) => c / factor),
    };
  });
  const itemsOut = outRows.map(({ item, quantity, weight }, index) => {
    const total = sum(outgoingAmounts[index]) / factor;
    const cost = item.buyPrice ?? item.costBasis;
    const costCurrency = item.buyPrice != null ? item.buyPriceCurrency : item.costBasisCurrency;
    const costBasis =
      cost != null && cost !== "" && Number.isFinite(Number(cost))
        ? convertCurrency(Number(cost), currency, costCurrency || currency)
        : null;
    const market = computeItemMetrics(item, currency).suggested || 0;
    return {
      ...printing(item),
      inventoryEntryId: item.entryId,
      quantity,
      unitPrice: total / quantity,
      totalPrice: total,
      agreedUnitValue: weight / factor,
      copyValues: outgoingAmounts[index].map((c) => c / factor),
      marketValue: market * quantity,
      costBasis,
      buyPrice: costBasis,
    };
  });
  const transaction = {
    ...details,
    type,
    currency,
    originalCurrency: inputCurrency,
    originalTotal,
    totalValue: acquisition / factor,
    itemsIn,
    itemsOut,
    suggestedTotal: suggested / factor,
    negotiated: enteredTotal != null,
    cashAmount: cash / factor,
    cashDirection: type === "trade" && cash > 0 ? cashDirection : "",
    cashCurrency: currency,
    cashOriginalAmount: originalCash,
    cashOriginalCurrency: cashCurrency,
    cashFxPrimaryCurrency: currency,
    cashFxRateToPrimary: originalCash ? cash / factor / originalCash : 1,
    cashFxCapturedAt: now,
    valueGained:
      sum(itemsIn.map((row) => row.marketValue)) -
      (type === "buy"
        ? acquisition / factor
        : sum(itemsOut.map((row) => row.marketValue)) + cashPaid / factor),
    notes:
      type === "buy"
        ? "Purchase completed in Deal Calculator"
        : "Inventory trade completed in Deal Calculator",
    source: type === "buy" ? "buy_calculator" : "buy_calculator_trade",
    agreementId: id,
  };
  if (inputCurrency !== currency) transaction.inputCurrency = inputCurrency;
  const received = itemsIn.flatMap((line, index) =>
    line.copyCosts.map((cost, copy) => ({
      ...printing(incomingRows[index].item),
      entryId: `${id}-in-${index}-${copy}`,
      quantity: 1,
      addedAt: now,
      buyPrice: cost,
      buyPriceCurrency: currency,
      acquiredVia: type,
      acquisitionTransactionId: id,
      taxAcquisition: {
        marginSchemeEligibility: details.marginSchemeEligibility || "unreviewed",
        counterpartyType: details.counterpartyType || "unknown",
        documentNumber: details.documentNumber || "",
        currency,
        ...(type === "buy"
          ? { recordedCost: cost }
          : { valuation: cost, valuationMethod: "assigned_deal_value" }),
      },
    })),
  );
  return {
    id,
    uid,
    transaction,
    received,
    pending,
    selectedIds: incoming.map((row) => row.item.entryId),
    before: outRows.map((row) => row.item),
    remaining: outRows
      .filter((row) => row.quantity < Number(row.item.quantity ?? 1))
      .map((row) => ({ ...row.item, quantity: Number(row.item.quantity) - row.quantity })),
  };
}
