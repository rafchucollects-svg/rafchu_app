import { workspaceStorageKey } from "./vendorWorkspace.js";
import { toast } from "../components/ui/Toaster";
import { convertCurrency } from "./cardHelpers";
import { createEmptyTransactionDetails } from "./transactionHelpers";
import { availableUnits, basketLine } from "./vendorCheckout";
import { priceInput } from "./registerMoney";

export const basketKey = (uid) => workspaceStorageKey("rafchu-counter-basket-v1:" + uid);
export function emptyBasket(currency) {
  return {
    id: crypto.randomUUID(),
    lines: [],
    currency,
    inputCurrency: currency,
    agreedTotal: "",
    details: createEmptyTransactionDetails("sale"),
  };
}
export function readBasket(uid, currency) {
  const raw = localStorage.getItem(basketKey(uid));
  if (!raw) return emptyBasket(currency);
  const saved = JSON.parse(raw);
  if (!saved?.id || !Array.isArray(saved.lines) || !saved.currency || !saved.details)
    throw new Error("The saved basket could not be opened.");
  return saved;
}
export function openInventoryCheckout(uid, currency, items) {
  try {
    const draft = readBasket(uid, currency);
    if (draft.submitted) {
      window.location.assign("/vendor/checkout");
      return;
    }
    const lines = [...draft.lines];
    for (const item of items) {
      if (!lines.some((line) => line.entryId === item.entryId)) {
        const line = basketLine(item, draft.currency, availableUnits(item));
        if (line.unitPrice !== "" && draft.inputCurrency !== draft.currency)
          line.unitPrice = priceInput(
            convertCurrency(Number(line.unitPrice), draft.inputCurrency, draft.currency),
            draft.inputCurrency,
          );
        lines.push(line);
      }
    }
    const now = { ...draft, lines, agreedTotal: "" };
    localStorage.setItem(basketKey(uid), JSON.stringify(now));
    window.location.assign("/vendor/checkout");
  } catch (e) {
    toast.error(e.message);
  }
}
