import { isIidaWorkspace } from "./vendorWorkspace";
import { runTransaction, serverTimestamp } from "firebase/firestore";
import { workspaceDoc as doc } from "./workspaceFirestore.js";
import { prepareTransactionRecord } from "./cardHelpers";
import { isConsignedItem } from "./consignmentHelpers";

const known = (value) =>
  value !== null &&
  value !== undefined &&
  String(value).trim() !== "" &&
  Number.isFinite(Number(value)) &&
  Number(value) >= 0;
const currencyAmount = (value, currency) =>
  known(value) && currency === "EUR" ? Number(value).toFixed(2) : "";
const keyFor = (db, uid, id) => doc(db, "collections", uid, "registerTransfers", id);
const toHex = (bytes) => Array.from(bytes, (n) => n.toString(16).padStart(2, "0")).join("");
export function newTransferIdentity() {
  return { transferId: crypto.randomUUID(), proofKey: toHex(crypto.getRandomValues(new Uint8Array(32))) };
}
export function transferPrices(item, currency) {
  const hasBuy = known(item.buyPrice);
  return {
    cost: hasBuy
      ? currencyAmount(item.buyPrice, item.buyPriceCurrency || currency)
      : currencyAmount(item.costBasis, item.costBasisCurrency || currency),
    ask: currencyAmount(item.overridePrice, item.overridePriceCurrency || currency),
  };
}
export function transferLine(item, values) {
  if (
    typeof item.entryId !== "string" || !item.entryId.trim() ||
    typeof item.name !== "string" || !item.name.trim() ||
    item.excludeFromSale ||
    isConsignedItem(item) ||
    item.consignment?.isConsigned ||
    item.isSealed ||
    item.kind === "sealed" ||
    item.kind === "accessory"
  )
    throw new Error("Choose available, owned single cards for this transfer.");
  const quantity = Number(item.quantity ?? 1);
  if (!Number.isSafeInteger(quantity) || quantity < 1 || quantity > 250)
    throw new Error("Transfer 1–250 physical copies at a time.");
  const cents = (value, label) => {
    if (!known(value) || !/^\d+(\.\d{1,2})?$/.test(String(value).trim()) || Number(value) > 9999999999.99)
      throw new Error("Confirm the " + label + " in EUR for " + item.name + ".");
    return Math.round(Number(value) * 100);
  };
  const kind = item.isGraded || item.grade || item.gradingCompany ? "graded" : "raw";
  const certificate = String(
    item.gradedCertNumber || item.certNumber || item.cardladderData?.slabSerial || item.slabSerial || "",
  );
  if (
    kind === "graded" &&
    (!item.gradingCompany || item.grade == null || item.grade === "" || (certificate && quantity !== 1))
  )
    throw new Error("Review the slab details and physical quantity before transferring " + item.name + ".");
  const line = {
    entryId: item.entryId,
    name: item.name,
    quantity,
    kind,
    setName: String(item.set || ""),
    number: String(item.number ?? ""),
    condition: String(item.condition || ""),
    language: String(item.language || item.cardLanguage || ""),
    finish: String(item.finish || item.variant || ""),
    gradingCompany: kind === "graded" ? String(item.gradingCompany) : "",
    grade: kind === "graded" ? String(item.grade) : "",
    certificate: kind === "graded" ? certificate : "",
    askCents: cents(values.ask, "asking price"),
    costCents: cents(values.cost, "acquisition cost"),
  };
  if (Object.values(line).some(value => typeof value === "string" && (value.length > 200 ||
      Array.from(value).some(char => char.charCodeAt(0) < 32 || char.charCodeAt(0) === 127)))) {
    throw new Error("Review the printing details before transferring " + item.name + ".");
  }
  return line;
}
const canonical = (value) =>
  JSON.stringify(value, (k, v) =>
    v && typeof v === "object" && !Array.isArray(v)
      ? Object.fromEntries(
          Object.keys(v)
            .sort()
            .map((key) => [key, v[key]]),
        )
      : v,
  );
export async function dispatchStock(db, uid, registerId, location, selected, identity) {
  if (!/^[a-f0-9]{32}$/.test(registerId))
    throw new Error("Copy the destination ID from your shop register.");
  if (!location.trim() || location.length > 100)
    throw new Error("Enter the receiving shelf or location (up to 100 characters).");
  const lines = selected.map(({ item, values }) => transferLine(item, values));
  const ids = new Set(lines.map((l) => l.entryId));
  if (
    ids.size !== lines.length ||
    !lines.length ||
    lines.length > 100 ||
    lines.reduce((s, l) => s + l.quantity, 0) > 250
  )
    throw new Error("Choose up to 100 stock lines and 250 copies.");
  const packet = {
    format: "rafchu-stock-transfer-v1",
    ...identity,
    ownerUid: uid,
    ...(isIidaWorkspace() ? { workspace: "iida" } : {}),
    registerId,
    location: location.trim(),
    lines,
  };
  packet.contentHash = toHex(
    new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(canonical(packet)))),
  );
  const ref = keyFor(db, uid, identity.transferId);
  const stockRef = doc(db, "collections", uid);
  return runTransaction(db, async (tx) => {
    const prior = await tx.get(ref);
    if (prior.exists()) {
      if (prior.data().status !== "dispatched" || canonical(packet) !== canonical(prior.data().packet))
        throw new Error("This transfer was already recorded. Open its history entry.");
      return prior.data().packet;
    }
    const items = (await tx.get(stockRef)).data()?.items || [];
    const originals = selected.map(({ item }) => {
      const current = items.filter((i) => i.entryId === item.entryId);
      if (current.length !== 1 || canonical(current[0]) !== canonical(item))
        throw new Error(item.name + " changed. Remove it and review the current stock.");
      return current[0];
    });
    tx.set(ref, { packet, originals, status: "dispatched", createdAt: serverTimestamp() });
    tx.update(stockRef, { items: items.filter((i) => !ids.has(i.entryId)) });
    return packet;
  });
}
async function verifyProof(proofKey, statement, proof) {
  const bytes = new TextEncoder();
  const key = await crypto.subtle.importKey(
    "raw",
    bytes.encode(proofKey),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["verify"],
  );
  if (!/^[a-f0-9]{64}$/.test(proof || "")) return false;
  return crypto.subtle.verify(
    "HMAC",
    key,
    Uint8Array.from(proof.match(/../g), (s) => parseInt(s, 16)),
    bytes.encode(JSON.stringify(statement)),
  );
}
export async function verifyStatement(tx, db, uid, row, type) {
  const s = row?.statement;
  if (!Array.isArray(s) || s[0] !== type || s[3] !== uid || !/^[0-9a-f-]{36}$/.test(s[1]))
    throw new Error("Choose a register file for the signed-in Rafchu account.");
  const ref = keyFor(db, uid, s[1]);
  const data = (await tx.get(ref)).data();
  if (
    !data ||
    data.packet.registerId !== s[2] ||
    !(await verifyProof(data.packet.proofKey + ":" + data.packet.contentHash, s, row.proof))
  )
    throw new Error("The register receipt does not match the saved transfer.");
  return { ref, data };
}
export async function importReceiveReceipt(db, uid, row) {
  return runTransaction(db, async (tx) => {
    const { ref, data } = await verifyStatement(tx, db, uid, row, "receive");
    if (data.status === "cancelled") throw new Error("This transfer was already cancelled.");
    if (data.status === "received") return false;
    const units = row.statement[4];
    if (!Array.isArray(units) || units.length !== data.packet.lines.reduce((a, l) => a + l.quantity, 0))
      throw new Error("Received quantities do not match this transfer.");
    tx.update(ref, {
      status: "received",
      receivedAt: serverTimestamp(),
      registerUnits: units.map(([unitId, entryId]) => ({ unitId, entryId })),
    });
    return true;
  });
}
export async function importCancellation(db, uid, row) {
  return runTransaction(db, async (tx) => {
    const { ref, data } = await verifyStatement(tx, db, uid, row, "cancel");
    if (data.status === "cancelled") return false;
    if (data.status !== "dispatched") throw new Error("This register already received the transfer.");
    const stockRef = doc(db, "collections", uid);
    const items = (await tx.get(stockRef)).data()?.items || [];
    if (items.some((i) => data.originals.some((o) => o.entryId === i.entryId)))
      throw new Error("An original inventory ID is already in use. Review it before restoring.");
    tx.update(stockRef, { items: [...items, ...data.originals] });
    tx.update(ref, { status: "cancelled", cancelledAt: serverTimestamp() });
    return true;
  });
}
export async function importRegisterSale(db, uid, row) {
  return runTransaction(db, async (tx) => {
    const { data } = await verifyStatement(tx, db, uid, row, "sale");
    const [
      ,
      transferId,
      registerId,
      ,
      entryId,
      unitId,
      event,
      date,
      paid,
      channel,
      reference,
      paymentMethod,
      name,
      receipt,
      printing,
    ] = row.statement;
    const original = data.originals.find((item) => item.entryId === entryId);
    const line = data.packet.lines.find((item) => item.entryId === entryId);
    if (
      !original ||
      !line ||
      !["dispatched", "received"].includes(data.status) ||
      !/^(TK|CC)-[A-F0-9]{16}$/.test(unitId) ||
      !Number.isSafeInteger(event) ||
      event <= 0 ||
      !Number.isFinite(Date.parse(date)) ||
      !Number.isSafeInteger(paid) ||
      paid <= 0
    )
      throw new Error("This sale has incomplete stock or payment details.");
    const id = "register-" + registerId + "-" + event;
    const marker = doc(db, "collections", uid, "registerReceipts", id);
    const unitMarker = doc(db, "collections", uid, "registerReceipts", "unit-" + registerId + "-" + unitId);
    const previousUnit = (await tx.get(unitMarker)).data();
    const recorded = (await tx.get(marker)).data();
    if (previousUnit && (previousUnit.kind !== "sale" || previousUnit.event !== event))
      throw new Error("This physical copy already has a different settlement.");
    if (recorded) {
      if (recorded.transferId !== transferId || recorded.unitId !== unitId)
        throw new Error("This receipt ID belongs to another copy.");
      return false;
    }
    const saleRef = doc(db, "transactions", uid, "entries", id);
    if ((await tx.get(saleRef)).exists())
      throw new Error("A transaction already uses this register receipt ID.");
    const item = {
      entryId,
      inventoryEntryId: entryId,
      registerUnitId: unitId,
      name: name || original.name,
      set: original.set || null,
      number: original.number || null,
      quantity: 1,
      unitPrice: paid / 100,
      totalPrice: paid / 100,
      costBasis: line.costCents / 100,
      buyPrice: line.costCents / 100,
      acquisitionTransactionId: original.acquisitionTransactionId || null,
      taxAcquisition: original.taxAcquisition || null,
      condition: original.condition || null,
      image: original.image || original.imageUrl || null,
      isGraded: Boolean(original.isGraded),
      grade: original.grade ?? null,
      gradingCompany: original.gradingCompany || null,
    };
    if (printing) {
      const [set, number, condition, language, kind, gradingCompany, grade, certNumber, location] =
        printing;
      Object.assign(item, {
        set,
        number,
        condition,
        language,
        isGraded: kind === "graded",
        gradingCompany,
        grade,
        certNumber,
        location,
      });
    }
    const registerReceipt = receipt
      ? {
          event: receipt[0],
          reference: receipt[1],
          totalCents: receipt[2],
          tenders: receipt[3].map(([method, amountCents]) => ({ method, amountCents })),
        }
      : null;
    const shared = {
      registerReceipt,
      type: "sale",
      currency: "EUR",
      ts: Date.parse(date),
      source: "shop_register",
      channel,
      paymentReference: reference,
      paymentMethod,
      registerId,
      registerEventId: event,
      transferId,
      documentNumber: reference,
      itemsOut: [item],
      totalValue: paid / 100,
    };
    tx.set(saleRef, prepareTransactionRecord(db, uid, shared, { id }).payload);
    tx.set(doc(db, "vendor_transactions", id), {
      ...shared,
      userId: uid,
      cards: [item],
      totalAmount: paid / 100,
      timestamp: new Date(date),
      createdAt: serverTimestamp(),
    });
    tx.set(unitMarker, {
      kind: "sale",
      registerId,
      transferId,
      event,
      unitId,
      recordedAt: serverTimestamp(),
    });
    tx.set(marker, { registerId, transferId, event, unitId, recordedAt: serverTimestamp() });
    return true;
  });
}
