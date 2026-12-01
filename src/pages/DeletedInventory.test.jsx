import { act } from "react";
import { createRoot } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { DeletedInventory } from "./DeletedInventory";

const fixtures = vi.hoisted(() => ({ uid: "vendor", failSales: false, db: {} }));
vi.mock("@/contexts/AppContext", () => ({ useApp: () => ({ db: fixtures.db, user: { uid: fixtures.uid } }) }));
vi.mock("@/utils/workspaceFirestore", () => ({ workspaceCollection: (_db, ...parts) => parts.join("/") }));
vi.mock("firebase/firestore", () => ({
  where: vi.fn(), query: ref => ref,
  getDocs: async ref => {
    const snapshot = (id, value) => ({ id, data: () => value });
    if (ref.includes("/trash")) return { docs: [
      snapshot("removed-a", { item: { entryId: "a", name: "Card A", quantity: 2, isReverseHolo: true }, deletedAt: "2026-11-02T10:00:00Z" }),
      snapshot("removed-b", { item: { entryId: "b", name: "Card B" }, deletedAt: "2026-11-02T11:00:00Z" }),
    ] };
    if (ref.includes("/entries")) return { docs: [snapshot("receipt-a", { itemsOut: [{ entryId:"a" }], type: "Sale" })] };
    if (fixtures.failSales) throw new Error("Missing read");
    return { docs: [] };
  },
}));
let host, root;
beforeEach(() => {
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  fixtures.failSales = false;
  host = document.createElement("div"); document.body.append(host); root = createRoot(host);
});
afterEach(() => { act(() => root.unmount()); host.remove(); delete globalThis.IS_REACT_ACT_ENVIRONMENT; });
async function render() { await act(async () => root.render(<MemoryRouter><DeletedInventory /></MemoryRouter>)); }

it("retains all deleted copies and filters on exact outgoing inventory IDs", async () => {
  await render();
  expect([...host.querySelectorAll("article h2")].map(node => node.textContent)).toEqual(["Card B","Card A"]);
  const matchFilter = host.querySelector("section select");
  await act(async () => { matchFilter.value = "matched"; matchFilter.dispatchEvent(new Event("change", { bubbles:true })); });
  expect(host.querySelectorAll("article")).toHaveLength(1);
  expect(host.querySelector("article").textContent).toContain("receipt-a");
  expect(host.querySelector("article").textContent).toContain("Reverse Holo");
});

it("keeps retained records visible when the transaction lookup is incomplete", async () => {
  fixtures.failSales = true;
  await render();
  expect(host.querySelectorAll("article")).toHaveLength(2);
  expect(host.querySelector("section select").disabled).toBe(true);
  expect(host.querySelector('[role="alert"]').textContent).toContain("incomplete");
});
