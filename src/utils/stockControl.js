import { workspacePath } from "./vendorWorkspace.js";
export const STOCK_CONTROL_PATH = "/vendor/stock-control";

export function stockLabelLink(origin, id) {
  const url = new URL(workspacePath(STOCK_CONTROL_PATH), origin);
  url.searchParams.set("entry", String(id));
  return url.href;
}

export function scannedEntry(value, origin) {
  const text = String(value ?? "").trim();
  if (/^https?:\/\//i.test(text)) {
    const url = new URL(text);
    if (url.origin !== origin || url.pathname !== workspacePath(STOCK_CONTROL_PATH) || !url.searchParams.get("entry")) {
      throw new Error("Scan a Rafchu stock label or enter an inventory ID.");
    }
    return validId(url.searchParams.get("entry"));
  }
  return validId(text);
}

function validId(id) {
  if (!id || id.length > 256 || Array.from(id).some((char) => char.charCodeAt(0) < 32))
    throw new Error("Enter a valid inventory ID.");
  return id;
}

export function cleanLocation(value) {
  const name = String(value ?? "")
    .trim()
    .replace(/\s+/g, " ");
  if (name.length > 80) throw new Error("Use a location name of 80 characters or fewer.");
  return name;
}

export function itemQuantity(item) {
  if (item.quantity == null || item.quantity === "") return 1;
  const quantity = Number(item.quantity);
  return Number.isSafeInteger(quantity) && quantity >= 0 ? quantity : null;
}

export function stockAtLocation(items, assignments, location) {
  const places = new Map(assignments.map((row) => [row.entryId, row.location]));
  const rows = [];
  const seen = new Set();
  for (const item of items) {
    if ((places.get(String(item.entryId)) || "") !== location) continue;
    if (item.entryId == null || item.entryId === "" || seen.has(String(item.entryId))) {
      throw new Error(
        "An inventory ID is missing or duplicated. Refresh the inventory before counting this location.",
      );
    }
    const entryId = String(item.entryId);
    seen.add(entryId);
    const quantity = itemQuantity(item);
    if (quantity == null)
      throw new Error("Check the inventory quantity for " + (item.name || entryId) + " before counting.");
    rows.push({ entryId, name: String(item.name || entryId), quantity });
  }
  return rows;
}

export function recordObservation(stocktake, entryId, quantityText, priorRevision, name) {
  if (stocktake?.status !== "open") throw new Error("This stocktake has closed.");
  validId(entryId);
  const quantity = Number(quantityText);
  if (!/^\d+$/.test(String(quantityText)) || !Number.isSafeInteger(quantity))
    throw new Error("Enter a whole quantity of zero or more.");
  const found = stocktake.observations.find((row) => row.entryId === entryId);
  if (found && priorRevision == null)
    throw new Error("This ID has already been counted. Choose Recount to replace its quantity.");
  if ((found?.revision ?? null) !== priorRevision)
    throw new Error("Another count was saved for this ID. Review it before recounting.");
  const observation = { entryId, name, quantity, revision: (found?.revision ?? 0) + 1 };
  return [...stocktake.observations.filter((row) => row.entryId !== entryId), observation];
}

export function stocktakeRows(opening, observations, closing = opening) {
  const baseline = new Map(opening.map((row) => [row.entryId, row]));
  const counts = new Map(observations.map((row) => [row.entryId, row]));
  const latest = new Map(closing.map((row) => [row.entryId, row]));
  return [...new Set([...baseline.keys(), ...counts.keys(), ...latest.keys()])].map((entryId) => {
    const original = baseline.get(entryId);
    const observed = counts.get(entryId);
    const current = latest.get(entryId);
    return {
      entryId,
      name: original?.name || current?.name || observed?.name || entryId,
      expected: original?.quantity ?? 0,
      counted: observed?.quantity ?? 0,
      scanned: !!observed,
      current: current?.quantity ?? 0,
      changed: !!original !== !!current || original?.quantity !== current?.quantity,
      difference: (observed?.quantity ?? 0) - (original?.quantity ?? 0),
    };
  });
}
