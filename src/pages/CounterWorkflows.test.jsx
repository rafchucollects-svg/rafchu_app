import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { BuyCalculator } from "./BuyCalculator";
import { VendorCheckout } from "./VendorCheckout";
import { stockLabelLink } from "../utils/stockControl";

const mocks = vi.hoisted(() => ({ app: {}, save: vi.fn(), postSale: vi.fn() }));
vi.mock("../contexts/AppContext", () => ({ useApp: () => mocks.app }));
vi.mock("../utils/inventoryStore", () => ({ saveItemChanges: mocks.save }));
vi.mock("../utils/vendorCheckout", async load => ({ ...(await load()), postSale: mocks.postSale }));
vi.mock("firebase/firestore", async load => ({
  ...(await load()), doc: (...parts) => ({ id: parts.at(-1) }), collection: () => ({}), onSnapshot: () => () => {},
}));

let root, container;
const buttons = label => [...container.querySelectorAll("button")].find(button => button.textContent.trim().startsWith(label));
const click = element => act(async () => element.click());
const input = (element, value) => act(async () => {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(element, value);
  element.dispatchEvent(new Event("input", { bubbles: true }));
});
beforeEach(() => {
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  localStorage.clear(); sessionStorage.clear(); vi.clearAllMocks();
  container = document.createElement("div"); document.body.appendChild(container); root = createRoot(container);
  mocks.app = {
    user: { uid: "vendor" }, db: {}, currency: "EUR", userProfile: {}, collectionItems: [
      { entryId: "stock", name: "First copy", quantity: 1, overridePrice: 70 },
      { entryId: "excluded", name: "Private stock", excludeFromSale: true, overridePrice: 20 },
    ], tradeItems: [], buyItems: [{ entryId: "first", id: "card", name: "Incoming", quantity: 3, isManualEntry: true, manualPrice: 20, manualPriceCurrency: "EUR" }],
    setBuyItems: vi.fn(), setCollectionItems: vi.fn(), setTradeItems: vi.fn(), triggerQuickAddFeedback: vi.fn(),
  };
});
afterEach(async () => { await act(async () => root.unmount()); container.remove(); });

it("reviews three negotiated copies before purchase and posts the exact reviewed allocation", async () => {
  mocks.save.mockResolvedValue([]);
  await act(async () => root.render(<BuyCalculator/>));
  await click(buttons("Select All"));
  await input(container.querySelector('input[placeholder="Use calculated offer"]'), "29.02");
  await click(buttons("Finish as Buy"));
  expect(container.querySelector("[role=dialog]").textContent).toContain("Review purchase");
  expect(mocks.save).not.toHaveBeenCalled();
  await click(buttons("Confirm purchase"));
  const [,before,received,,operation] = mocks.save.mock.calls[0];
  expect(before).toEqual([]); expect(received.map(item => item.buyPrice)).toEqual([9.68, 9.67, 9.67]);
  expect(operation.payload.totalValue).toBe(29.02); expect(operation.payload.itemsIn[0].copyCosts).toEqual([9.68, 9.67, 9.67]);
  expect(container.querySelector("[role=dialog]")).toBeNull();
});

it("scans a stock URL, hides excluded inventory and replays the original checkout after losing its acknowledgement", async () => {
  mocks.postSale.mockRejectedValueOnce(new Error("Connection interrupted")).mockResolvedValueOnce(70);
  await act(async () => root.render(<VendorCheckout/>));
  expect(container.textContent).not.toContain("Private stock");
  const field = container.querySelector("input[aria-label='Find stock']");
  await input(field, stockLabelLink(location.origin, "stock"));
  await act(async () => field.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true })));
  await click(buttons("Confirm sale"));
  expect(container.textContent).toContain("Connection interrupted");
  const submitted = mocks.postSale.mock.calls[0][2];
  expect(submitted).toMatchObject({ submitted: true, reviewedTotal: 70 });
  await act(async () => root.unmount()); root = createRoot(container);
  mocks.app.collectionItems = [];
  await act(async () => root.render(<VendorCheckout/>));
  await click(buttons("Check or retry receipt"));
  expect(mocks.postSale.mock.calls[1][2]).toEqual(submitted);
  expect(container.textContent).toContain("Sale recorded");
  expect(localStorage.getItem("rafchu-counter-basket-v1:vendor")).toBeNull();
});

it("maps a typed stock ID to the same basket and rejects a stale edit from another tab", async () => {
  await act(async () => root.render(<VendorCheckout/>));
  const field = container.querySelector("input[aria-label='Find stock']");
  await input(field, "stock");
  await act(async () => field.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true })));
  const key = "rafchu-counter-basket-v1:vendor";
  expect(JSON.parse(localStorage.getItem(key)).lines[0].entryId).toBe("stock");
  localStorage.removeItem(key);
  await click(buttons("Remove"));
  expect(container.querySelector('[role=alert]').textContent).toMatch(/another tab/);
  expect(localStorage.getItem(key)).toBeNull();
});
