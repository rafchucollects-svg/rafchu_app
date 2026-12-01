import { runTransaction, serverTimestamp } from "firebase/firestore";
import { workspaceDoc as doc } from "./workspaceFirestore.js";
import { verifyStatement } from "./registerTransfer";

const unitIdPattern = /^(TK|CC)-[A-F0-9]{16}$/;
const uuidPattern = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/;
const stable = (value) =>
  JSON.stringify(value, (key, v) =>
    v && typeof v === "object" && !Array.isArray(v)
      ? Object.fromEntries(
          Object.keys(v)
            .sort()
            .map((k) => [k, v[k]]),
        )
      : v,
  );

function inventoryShape(item) {
  const shape = { ...item };
  delete shape.quantity;
  return stable(shape);
}

// Keep the original Rafchu record byte-for-byte where its register facts have not changed.
// A changed printing retains its private acquisition lineage and cannot carry old provider matches.
function restoreUnit(original, dispatched, printing, transferId) {
  if (
    !Array.isArray(printing) ||
    printing.length !== 12 ||
    !printing.slice(0, 10).every((v) => typeof v === "string")
  ) {
    throw new Error("The return is missing its physical printing.");
  }
  const [name, set, number, condition, language, finish, kind, company, grade, cert, cost, ask] = printing;
  if (
    !name ||
    !["raw", "graded"].includes(kind) ||
    !Number.isSafeInteger(cost) ||
    cost !== dispatched.costCents ||
    !Number.isSafeInteger(ask) ||
    ask < 0 ||
    (kind === "graded" && (!grade || !company))
  ) {
    throw new Error("The returned copy has an invalid printing or acquisition cost.");
  }
  const unit = { ...original, quantity: 1 };
  const expected = [
    dispatched.name,
    dispatched.setName,
    dispatched.number,
    dispatched.condition,
    dispatched.language,
    dispatched.finish,
    dispatched.kind,
    dispatched.gradingCompany,
    dispatched.grade,
    dispatched.certificate,
  ].map((v) => String(v ?? "").trim());
  const changed = printing.slice(0, 10).some((value, i) => value !== expected[i]);
  if (changed) {
    // Rebuilding from current physical facts avoids carrying a provider's price or slab match
    // to a different printing. The exact original including all provider fields stays in the transfer.
    const manual = {
      entryId: original.entryId,
      quantity: 1,
      name,
      set,
      number,
      condition,
      language,
      finish,
      registerSourceEntryId: original.entryId,
      registerSourceTransferId: transferId,
      isJapanese: language === "Japanese",
      isGraded: kind === "graded",
      gradingCompany: company,
      grade,
      certNumber: cert,
      gradedCertNumber: cert,
      acquiredVia: original.acquiredVia || "manual",
      buyPrice: cost / 100,
      buyPriceCurrency: "EUR",
      overridePrice: ask / 100,
      overridePriceCurrency: "EUR",
      isManualEntry: true,
    };
    for (const key of [
      "acquisitionTransactionId",
      "taxAcquisition",
      "addedAt",
      "excludeFromSale",
      "notes",
      "createdAt",
    ]) {
      if (key in original) manual[key] = original[key];
    }
    return manual;
  }
  if (ask !== dispatched.askCents)
    Object.assign(unit, { overridePrice: ask / 100, overridePriceCurrency: "EUR" });
  return unit;
}

export function restoreStockUnits(items, data, returned, returnId, registerUnits) {
  if (!Array.isArray(returned) || !returned.length || returned.length > 250)
    throw new Error("No valid return units.");
  const output = items.map((item) => ({ ...item }));
  const shown = new Map();
  const units = new Map(registerUnits.map((u) => [u.unitId, u.entryId]));
  const ids = new Set();
  for (const row of returned) {
    if (!Array.isArray(row) || row.length !== 3) throw new Error("Invalid returned unit.");
    const [unitId, entryId, printing] = row;
    if (!unitIdPattern.test(unitId) || units.get(unitId) !== entryId || ids.has(unitId))
      throw new Error("A return unit does not match the receiving receipt.");
    ids.add(unitId);
    const original = data.originals.find((item) => item.entryId === entryId);
    const dispatched = data.packet.lines.find((item) => item.entryId === entryId);
    if (!original || !dispatched) throw new Error("The original inventory record is missing.");
    const candidate = restoreUnit(original, dispatched, printing, data.packet.transferId);
    const matches = output.filter((i) => i.entryId === entryId);
    let restoredId = entryId;
    if (!matches.length) output.push(candidate);
    else if (matches.length === 1 && inventoryShape(matches[0]) === inventoryShape(candidate)) {
      const current = Number(matches[0].quantity ?? 1);
      if (!Number.isSafeInteger(current) || current < 0 || !Number.isSafeInteger(current + 1))
        throw new Error("Review the current inventory quantity before importing.");
      matches[0].quantity = current + 1;
    } else {
      restoredId = "register-return-" + data.packet.registerId + "-" + unitId;
      if (output.some((item) => item.entryId === restoredId))
        throw new Error("A separate return entry ID is already in use.");
      output.push({
        ...candidate,
        entryId: restoredId,
        registerSourceEntryId: entryId,
        registerReturnId: returnId,
      });
    }
    shown.set(unitId, restoredId);
  }
  return { items: output, restoredIds: shown };
}

export async function importStockReturn(db, uid, row) {
  return runTransaction(db, async (tx) => {
    const { data, ref } = await verifyStatement(tx, db, uid, row, "return");
    const [, transferId, registerId, , returnId, returned] = row.statement;
    if (
      !uuidPattern.test(returnId) ||
      !["dispatched", "received"].includes(data.status) ||
      !Array.isArray(returned) ||
      !returned.length ||
      returned.length > 250 ||
      returned.some((r) => !Array.isArray(r) || !unitIdPattern.test(r[0]))
    ) {
      throw new Error("Choose a valid physical stock return for this transfer.");
    }
    const receiving = await verifyStatement(tx, db, uid, row.receiving, "receive");
    const confirmed = row.receiving.statement[4];
    if (receiving.ref.path !== ref.path || !Array.isArray(confirmed))
      throw new Error("The receiving receipt belongs to a different transfer.");
    const registerUnits = confirmed.map((tuple) => {
      if (!Array.isArray(tuple) || tuple.length !== 2 || !unitIdPattern.test(tuple[0]))
        throw new Error("Invalid register receiving receipt.");
      return { unitId: tuple[0], entryId: tuple[1] };
    });
    if (
      new Set(registerUnits.map((u) => u.unitId)).size !== registerUnits.length ||
      registerUnits.length !== data.packet.lines.reduce((a, l) => a + l.quantity, 0) ||
      data.packet.lines.some(
        (l) => registerUnits.filter((u) => u.entryId === l.entryId).length !== l.quantity,
      ) ||
      (data.registerUnits && stable(data.registerUnits) !== stable(registerUnits))
    ) {
      throw new Error("The received physical units no longer match the original transfer.");
    }
    const stockRef = doc(db, "collections", uid);
    const summary = doc(stockRef, "registerReceipts", "return-" + registerId + "-" + returnId);
    const saved = (await tx.get(summary)).data();
    if (saved) {
      if (saved.kind !== "stockReturn" || saved.proof !== row.proof)
        throw new Error("This return ID already has different contents.");
      return false;
    }
    const refs = returned.map(([id]) => doc(stockRef, "registerReceipts", "unit-" + registerId + "-" + id));
    const [stock, ...markers] = await Promise.all([tx.get(stockRef), ...refs.map((r) => tx.get(r))]);
    if (markers.some((s) => s.exists()))
      throw new Error("A physical copy in this return already has a recorded sale or return.");
    const restored = restoreStockUnits(stock.data()?.items ?? [], data, returned, returnId, registerUnits);
    if (data.status === "dispatched")
      tx.update(ref, { status: "received", receivedAt: serverTimestamp(), registerUnits });
    tx.set(stockRef, { items: restored.items }, { merge: true });
    returned.forEach(([unitId, entryId], i) =>
      tx.set(refs[i], {
        kind: "return",
        returnId,
        registerId,
        transferId,
        unitId,
        entryId,
        restoredEntryId: restored.restoredIds.get(unitId),
        createdAt: serverTimestamp(),
      }),
    );
    tx.set(summary, {
      kind: "stockReturn",
      returnId,
      registerId,
      transferId,
      proof: row.proof,
      returnedUnits: returned.map(([unitId, entryId, printing]) => ({
        unitId,
        entryId,
        printing,
        restoredEntryId: restored.restoredIds.get(unitId),
      })),
      createdAt: serverTimestamp(),
    });
    return true;
  });
}
