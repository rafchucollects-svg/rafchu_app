import React, { act } from "react";
import { createRoot } from "react-dom/client";
import { beforeEach, afterEach, describe, expect, it, vi } from "vitest";
import { CardPhotoScanner } from "./CardPhotoScanner";

const { search, parse, market } = vi.hoisted(() => ({ search: vi.fn(), parse: vi.fn(), market: vi.fn() }));
vi.mock("@/contexts/AppContext", () => ({ useApp: () => ({ user: { uid: "vendor" }, currency: "EUR" }) }));
vi.mock("firebase/functions", () => ({ getFunctions: vi.fn(), httpsCallable: () => parse }));
vi.mock("@/utils/apiHelpers", () => ({ apiSearchCardsHybrid: search, apiFetchMarketPrices: market, enrichCardWithMarketPrices: vi.fn() }));
vi.mock("framer-motion", async () => {
  const { createElement, Fragment } = await import("react");
  const div = ({ initial: _initial, animate: _animate, exit: _exit, transition: _transition, ...rest }) => createElement("div", rest);
  return { motion: { div }, AnimatePresence: Fragment };
});

let root, host, add, close, manual, stop, getMedia;
const button = (text) => [...host.querySelectorAll("button")].find((item) => item.textContent.trim() === text);
const click = async (item) => { expect(item).toBeTruthy(); await act(async () => { item.click(); }); };
const jsblob = () => new Blob(["frame"], { type: "image/jpeg" });
const setInput = async (element, value) => act(async () => {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(element, value);
  element.dispatchEvent(new Event("input", { bubbles: true }));
});

beforeEach(async () => {
  vi.clearAllMocks();
  stop = vi.fn();
  getMedia = vi.fn(async () => ({ getTracks: () => [{ stop }] }));
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  Object.defineProperty(navigator, "mediaDevices", { value: { getUserMedia: getMedia }, configurable: true });
  Object.defineProperty(URL, "createObjectURL", { configurable: true, value: vi.fn(() => "blob:scan") });
  Object.defineProperty(URL, "revokeObjectURL", { configurable: true, value: vi.fn() });
  vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({ drawImage: vi.fn() });
  vi.spyOn(HTMLCanvasElement.prototype, "toBlob").mockImplementation((cb) => cb(jsblob()));
  vi.stubGlobal("FileReader", class {
    readAsDataURL() { this.result = "data:image/jpeg;base64,ZmFrZQ=="; this.onload(); }
  });
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  add = vi.fn(); close = vi.fn(); manual = vi.fn();
  search.mockResolvedValue([]);
  await act(async () => root.render(<CardPhotoScanner allowQuantity onAddCards={add} onClose={close} onManualEntry={manual} />));
});
afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
  delete navigator.mediaDevices;
  delete URL.createObjectURL;
  delete URL.revokeObjectURL;
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("deal camera and photo review", () => {
  it("scans a camera frame, confirms the exact Japanese printing and adds the reviewed condition and quantity", async () => {
    parse.mockResolvedValue({ data: { cards: [{ name: "Mew", collectorNumber: "009/100", setName: "Promo", language: "JP", confidence: 0.8 }] } });
    search.mockResolvedValue([
      { id: "en", name: "Mew", set: "Promo", number: "9", language: "English" },
      { id: "jp", name: "Mew", set: "Promo", number: "9", isJapanese: true, tcgplayerId: 321, prices: { tcgplayer: { market_price: 50, currency: "USD" } } },
    ]);
    await click(button("Live camera"));
    const video = host.querySelector("video");
    Object.defineProperties(video, { videoWidth: { value: 1280 }, videoHeight: { value: 720 } });
    await act(async () => { video.dispatchEvent(new Event("loadeddata")); });
    await click(button("Scan now"));
    expect(stop).toHaveBeenCalledOnce();
    expect(parse).toHaveBeenCalledWith({ imageBase64: "ZmFrZQ==", mimeType: "image/jpeg" });
    expect(search).toHaveBeenCalledWith("Mew 009/100", expect.objectContaining({ languageScope: "japanese" }));
    expect(market).not.toHaveBeenCalled();
    expect(host.textContent).toContain("TCGplayer market 50.00 USD");
    expect(button("Add 1 Card").disabled).toBe(true);
    await click(button("Confirm this printing"));
    const condition = host.querySelector('[aria-label="Condition"]');
    await act(async () => { condition.value = "LP"; condition.dispatchEvent(new Event("change", { bubbles: true })); });
    await setInput(host.querySelector('input[type="number"]'), "2");
    await click(button("Add 2 Cards"));
    expect(add).toHaveBeenCalledExactlyOnceWith([expect.objectContaining({
      id: "jp", language: "Japanese", isJapanese: true, quantity: 2, condition: "LP",
      tcgplayerId: 321, prices: { tcgplayer: { market_price: 50, currency: "USD" } },
    })]);
  });

  it("keeps an unmatched French scan editable and clears unconfirmed prices", async () => {
    parse.mockResolvedValue({ data: { cards: [{ name: "Mew", setName: "Promo", collectorNumber: "9", language: "FR", confidence: 0.93 }] } });
    const picker = host.querySelector('input[type="file"]');
    Object.defineProperty(picker, "files", { configurable: true, value: [jsblob()] });
    await act(async () => { picker.dispatchEvent(new Event("change", { bubbles: true })); });
    await click(button("Identify Cards"));
    expect(search).not.toHaveBeenCalled();
    await click(button("Confirm this printing"));
    await setInput(host.querySelectorAll("label input")[0], "Mew ex");
    expect(button("Add 1 Card").disabled).toBe(true);
    await click(button("Confirm this printing"));
    await click(button("Add 1 Card"));
    expect(add).toHaveBeenCalledExactlyOnceWith([expect.objectContaining({
      name: "Mew ex", language: "French", prices: {}, isManualEntry: true, manualPriceCurrency: "EUR",
    })]);
  });

  it("lets a cashier continue manually after camera permission is denied", async () => {
    getMedia.mockRejectedValueOnce(new Error("Permission denied"));
    await click(button("Live camera"));
    expect(host.textContent).toContain("Camera unavailable");
    await click(button("Enter card manually"));
    expect(manual).toHaveBeenCalledOnce();
    expect(parse).not.toHaveBeenCalled();
  });

  it("stops a late camera permission result after leaving capture", async () => {
    let finish;
    getMedia.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
    await click(button("Live camera"));
    await click(button("Back to photos"));
    await act(async () => { finish({ getTracks: () => [{ stop }] }); });
    expect(stop).toHaveBeenCalledOnce();
    expect(host.querySelector("video")).toBeNull();
  });
});
