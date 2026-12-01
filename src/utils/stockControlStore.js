import { onSnapshot, query, runTransaction, serverTimestamp, where } from "firebase/firestore";
import { workspaceCollection as collection, workspaceDoc as doc } from "./workspaceFirestore.js";
import { cleanLocation, recordObservation, stockAtLocation } from "./stockControl.js";

const inventory = (db, uid) => doc(db, "collections", uid);
const records = (db, uid) => collection(inventory(db, uid), "stockControl");
const locations = (db, uid) => doc(records(db, uid), "locations");
const dataRows = (snap) => snap.docs.map((row) => ({ ...row.data(), id: row.id }));
const requireInventory = (snap) => {
  const items = snap.data()?.items ?? [];
  if (!Array.isArray(items)) throw new Error("This inventory could not be read.");
  return items;
};

export function watchStockControl(db, uid, onData, onError) {
  const stops = [
    onSnapshot(
      inventory(db, uid),
      (snap) => {
        try {
          onData({ items: requireInventory(snap), currency: snap.data()?.currency || "EUR" });
        } catch (error) {
          onError(error);
        }
      },
      onError,
    ),
    onSnapshot(
      locations(db, uid),
      (snap) => onData({ assignments: snap.data()?.assignments || [] }),
      onError,
    ),
    onSnapshot(
      query(records(db, uid), where("kind", "==", "stocktake")),
      (snap) => onData({ counts: dataRows(snap) }),
      onError,
    ),
  ];
  return () => stops.forEach((stop) => stop());
}

export function watchMovements(db, uid, entryId, onData, onError) {
  return onSnapshot(
    query(records(db, uid), where("movedEntry", "==", entryId)),
    (snap) => {
      onData(
        dataRows(snap).sort((a, b) => (b.createdAt?.toMillis() || 0) - (a.createdAt?.toMillis() || 0)),
      );
    },
    onError,
  );
}

export function moveStock(db, uid, entryId, from, to, reason) {
  to = cleanLocation(to);
  reason = reason.trim();
  if (!reason || reason.length > 300) throw new Error("Enter a movement reason of 1–300 characters.");
  if (to === from) throw new Error("Choose a different destination.");
  const index = locations(db, uid);
  const movement = doc(records(db, uid));
  return runTransaction(db, async (tx) => {
    const [stock, places] = await Promise.all([tx.get(inventory(db, uid)), tx.get(index)]);
    const matches = requireInventory(stock).filter((row) => String(row.entryId) === entryId);
    if (matches.length !== 1) throw new Error("This inventory ID is no longer available or unique.");
    const assignments = places.data()?.assignments || [];
    const current = assignments.find((row) => row.entryId === entryId)?.location || "";
    if (from !== current)
      throw new Error("This stock moved after you selected it. Select it again to review its location.");
    const updated = assignments.filter((row) => row.entryId !== entryId);
    if (to) updated.push({ entryId, location: to });
    tx.set(index, { assignments: updated }, { merge: true });
    tx.set(movement, {
      kind: "move",
      movedEntry: entryId,
      name: String(matches[0].name || entryId),
      from,
      to,
      reason,
      createdAt: serverTimestamp(),
    });
  });
}

export function startStocktake(db, uid, rawLocation) {
  const location = cleanLocation(rawLocation);
  const ref = doc(records(db, uid));
  const index = locations(db, uid);
  return runTransaction(db, async (tx) => {
    const [stock, places] = await Promise.all([tx.get(inventory(db, uid)), tx.get(index)]);
    const { assignments = [], openCounts = [] } = places.data() || {};
    const existing = openCounts.find((row) => row.location === location);
    if (existing) return existing.id;
    const opening = stockAtLocation(requireInventory(stock), assignments, location);
    tx.set(ref, {
      kind: "stocktake",
      location,
      status: "open",
      opening,
      observations: [],
      revision: 0,
      createdAt: serverTimestamp(),
    });
    tx.set(index, { openCounts: [...openCounts, { location, id: ref.id }] }, { merge: true });
    return ref.id;
  });
}

export function countStock(db, uid, countId, entryId, quantity, priorRevision = null) {
  const ref = doc(records(db, uid), countId);
  return runTransaction(db, async (tx) => {
    const [snapshot, stock] = await Promise.all([tx.get(ref), tx.get(inventory(db, uid))]);
    const count = snapshot.data();
    const item = requireInventory(stock).find((row) => String(row.entryId) === entryId);
    const name = String(
      item?.name || count?.opening?.find((row) => row.entryId === entryId)?.name || entryId,
    );
    const observations = recordObservation(count, entryId, quantity, priorRevision, name);
    tx.update(ref, { observations, revision: count.revision + 1 });
  });
}

export function closeStocktake(db, uid, countId, revision) {
  const ref = doc(records(db, uid), countId);
  const index = locations(db, uid);
  return runTransaction(db, async (tx) => {
    const [snapshot, stock, places] = await Promise.all([
      tx.get(ref),
      tx.get(inventory(db, uid)),
      tx.get(index),
    ]);
    const count = snapshot.data();
    if (count?.status === "closed") return;
    if (count?.status !== "open" || count.revision !== revision)
      throw new Error("The stocktake changed. Review the latest counts before closing.");
    const { assignments = [], openCounts = [] } = places.data() || {};
    const closing = stockAtLocation(requireInventory(stock), assignments, count.location);
    tx.update(ref, { closing, status: "closed", closedAt: serverTimestamp() });
    tx.set(index, { openCounts: openCounts.filter((row) => row.id !== ref.id) }, { merge: true });
  });
}
