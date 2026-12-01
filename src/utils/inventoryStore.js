import { normalizePendingDeal } from "./pendingDealHelpers.js";
import { doc, runTransaction, serverTimestamp } from "firebase/firestore";

// Firestore maps and locally imported cards can have different key orders.
// Compare their values consistently, including nested maps, while preserving
// array order and the existing JSON handling of Firestore value types.
const serialize = value => JSON.stringify(value, (_key, nested) =>
  nested && typeof nested === "object" && !Array.isArray(nested)
    ? Object.fromEntries(Object.keys(nested).sort().map(key => [key, nested[key]]))
    : nested
);
const equal = (a, b) => serialize(a) === serialize(b);

// Apply only the user's edits to the latest version. Never replace unrelated
// changes, resurrect deleted cards, or silently overwrite a conflicting edit.
export function mergeItemChanges(before, after, latest) {
  const previous = new Map(before.map(item => [item.entryId, item]));
  const desired = new Map(after.map(item => [item.entryId, item]));
  const current = new Map(latest.map(item => [item.entryId, item]));
  if ([...before, ...after, ...latest].some(item => !item.entryId)) {
    throw new Error("Some cards are still loading their IDs. Refresh before saving.");
  }
  if (previous.size !== before.length || desired.size !== after.length || current.size !== latest.length) {
    throw new Error("Inventory contains duplicate entry IDs. Resolve those entries before saving.");
  }
  for (const [id, old] of previous) {
    const next = desired.get(id);
    const live = current.get(id);
    if (equal(old, next)) continue;
    if (!next) {
      if (live && !equal(old, live)) throw new Error("This card changed on another device. Refresh before deleting it.");
      current.delete(id);
      continue;
    }
    if (!live) throw new Error("This card was removed on another device. Refresh before saving.");
    const merged = { ...live };
    for (const key of new Set([...Object.keys(old), ...Object.keys(next)])) {
      if (equal(old[key], next[key])) continue;
      if (!equal(old[key], live[key]) && !equal(next[key], live[key])) {
        throw new Error("This card changed on another device. Refresh and try again.");
      }
      if (key in next) merged[key] = next[key];
      else delete merged[key];
    }
    current.set(id, merged);
  }
  for (const [id, next] of desired) {
    if (previous.has(id)) continue;
    if (current.has(id) && !equal(current.get(id), next)) throw new Error("A card with this ID already exists. Refresh and try again.");
    current.set(id, next);
  }
  return [...current.values()];
}

export async function saveItemChanges(ref, before, after, metadata = {}, deal = null) {
  window.dispatchEvent(new CustomEvent("rafchu:save-state", { detail: "Saving…" }));
  try {
    const result = await runTransaction(ref.firestore, async transaction => {
      const snapshot = await transaction.get(ref);
      const latest = snapshot.data()?.items || [];
      const pendingRef = deal?.pendingId != null ? doc(ref.firestore, "pendingDeals", ref.id) : null;
      const pending = pendingRef ? await transaction.get(pendingRef) : null;
      if (deal?.agreement) {
        const receipt = await transaction.get(deal.ref);
        if (receipt.exists()) {
          if (receipt.data().agreementId !== deal.id) throw new Error("A different receipt already uses this reference.");
          return latest;
        }
        if (snapshot.data()?.currency && snapshot.data().currency !== deal.payload.currency) throw new Error("The inventory currency changed. Reopen this deal and review the current amounts.");
        for (const expected of before) {
          if (!equal(expected, latest.find(item => item.entryId === expected.entryId))) {
            throw new Error("Outgoing stock changed after review. Reopen the trade and review the current copies.");
          }
        }
      }
      let pendingBuys = pending?.data()?.buyDeals || [];
      let pendingTrades = pending?.data()?.tradeDeals || [];
      if (pendingRef && deal.agreement) {
        for (const { expected, selectedIds } of deal.agreement.pending) {
          const expectedDeal = normalizePendingDeal(expected);
          const matches = entry => normalizePendingDeal(entry)?.id === expectedDeal.id;
          const saved = pendingBuys.find(matches) || pendingTrades.find(matches);
          if (!saved) throw new Error("This pending deal has already changed or been completed on another device.");
          const savedDeal = normalizePendingDeal(saved);
          if (Number(expectedDeal.revision || 0) !== Number(savedDeal.revision || 0)) throw new Error("This draft was edited on another device. Reload it before posting.");
          const selected = new Set(selectedIds);
          const signature = line => {
            const { addedAt: _addedAt, ...rest } = line;
            return rest;
          };
          for (const id of selected) {
            const previous = expectedDeal.items.find(item => item.entryId === id);
            const live = savedDeal.items.find(item => item.entryId === id);
            if (!previous || !live || !equal(signature(previous), signature(live))) throw new Error("A pending deal line changed after loading. Reload it before posting.");
          }
          const rest = savedDeal.items.filter(item => !selected.has(item.entryId));
          pendingBuys = pendingBuys.filter(entry => !matches(entry));
          pendingTrades = pendingTrades.filter(entry => !matches(entry));
          if (rest.length) pendingBuys.push({ ...savedDeal, items: rest, revision: Number(savedDeal.revision || 0) + 1, totalValue: null, negotiatedTotal: "", tradeTerms: null });
        }
      } else if (pendingRef) {
        pendingBuys = pendingBuys.filter(entry => entry.id !== deal.pendingId);
      }
      const items = mergeItemChanges(before, after, latest);
      const removed = latest.filter(item => !items.some(next => next.entryId === item.entryId));
      for (const item of deal ? [] : removed) {
        transaction.set(doc(ref, "trash", item.entryId), { item, deletedAt: serverTimestamp() });
      }
      transaction.set(ref, { ...metadata, items }, { merge: true });
      if (deal) transaction.set(deal.ref, deal.payload);
      if (pendingRef) transaction.set(pendingRef, {
        buyDeals: pendingBuys,
        ...(deal.agreement ? { tradeDeals: pendingTrades } : {}),
        pendingDealsUpdatedAt: Date.now(),
      }, { merge: true });
      return items;
    });
    window.dispatchEvent(new CustomEvent("rafchu:save-state", { detail: "Saved" }));
    return result;
  } catch (error) {
    window.dispatchEvent(new CustomEvent("rafchu:save-state", { detail: "Save failed — try again" }));
    throw error;
  }
}
