import { collection, doc } from "firebase/firestore";
import { getAuth } from "firebase/auth";
import { isIidaWorkspace } from "./vendorWorkspace.js";

const ownedCollections = new Set([
  "collections", "collector_collections", "collector_wishlists", "inventory_snapshots", "pendingDeals", "transactions", "consignors", "consignor_payouts",
  "reconciliation_sources", "reconciliations", "reconciliation_claims", "reconciliation_drafts",
  "expenses", "expense_preferences", "expense_shows", "expense_payouts", "expense_recurring",
  "tax_config", "tax_purchases", "tax_shareholder", "tax_benefits", "tax_loss_carry", "tax_mileage",
  "bank_transactions", "bill_of_sale", "other_revenue", "public_inventories",
]);

function scopedSegments(parent, pieces) {
  if (!isIidaWorkspace() || parent?.type !== "firestore") return pieces;
  const [kind, owner] = pieces;
  if (ownedCollections.has(kind)) {
    if (!owner || typeof owner !== "string" || owner.includes("/")) throw new Error("Missing inventory owner.");
    return ["iida_workspaces", owner, ...pieces];
  }
  if (kind === "vendor_transactions" || kind === "tradeOffers") {
    const uid = getAuth(parent.app).currentUser?.uid;
    if (!uid) throw new Error("Sign in to this inventory workspace.");
    return ["iida_workspaces", uid, ...pieces];
  }
  return pieces;
}

export function workspaceDoc(parent, ...pieces) {
  return doc(parent, ...scopedSegments(parent, pieces));
}

export function workspaceCollection(parent, ...pieces) {
  return collection(parent, ...scopedSegments(parent, pieces));
}

export function sharedOfferRef(db, id, owner) {
  if (!isIidaWorkspace()) return doc(db, "tradeOffers", id);
  if (!owner || !id || [owner, id].some(part => part.includes("/"))) throw new Error("Invalid shared offer link.");
  return doc(db, "iida_workspaces", owner, "tradeOffers", id);
}
