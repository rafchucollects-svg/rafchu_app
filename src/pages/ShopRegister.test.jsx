import React, { act } from "react";
import { createRoot } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ShopRegister } from "./ShopRegister";
import { sharedRegisterOrigin } from "@/utils/registerAddress";

const user = vi.hoisted(() => ({ uid: "vendor-a" }));
vi.mock("@/contexts/AppContext", () => ({ useApp: () => ({ user }) }));
let root, host;
const render = () => act(() => root.render(<MemoryRouter><ShopRegister/></MemoryRouter>));
const text = (value) => [...host.querySelectorAll("a,button")].find((item) => item.textContent.trim() === value);
beforeEach(() => {
  user.uid = "vendor-a";
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  localStorage.clear();
  host=document.createElement("div"); document.body.append(host); root=createRoot(host);
  render();
});
afterEach(() => {act(() => root.unmount());host.remove();vi.unstubAllGlobals();});
it("remembers a shared register on this device for one user and can switch back", () => {
  expect(text("Open on this computer").href).toBe("http://127.0.0.1:8775/");
  const input=host.querySelector('input[type="url"]');
  act(() => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,"value").set.call(input,"https://cards.example.test:8443/");
    input.dispatchEvent(new Event("input",{bubbles:true}));
  });
  act(() => host.querySelector("form").dispatchEvent(new Event("submit",{bubbles:true,cancelable:true})));
  expect(text("Open shared register").href).toBe("https://cards.example.test:8443/");
  expect(text("Open customer sell or trade form").href).toBe("https://cards.example.test:8443/sell-trade");
  user.uid="vendor-b";render(); expect(text("Open shared register")).toBeUndefined();
  user.uid="vendor-a";render(); expect(text("Open shared register")).toBeDefined();
  act(() => text("Use local register").click());expect(text("Open on this computer")).toBeDefined();
});
it.each(["http://register.example.test","https://user:pass@shop.test","https://shop.test/checkout","https://shop.test?tracking=yes","https://shop.test/#", "javascript:alert(1)", "https://shop.test\\@elsewhere.test"])("rejects non-origin address %s", (value) => {
  expect(() => sharedRegisterOrigin(value)).toThrow();
});
