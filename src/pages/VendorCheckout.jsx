import { getDocFromServer } from "firebase/firestore";
import { workspaceDoc as doc } from "@/utils/workspaceFirestore";
import { minorUnitScale, priceInput } from "@/utils/registerMoney";
import { scannedEntry } from "@/utils/stockControl";
import { useState, useRef } from "react";
import { useApp } from "@/contexts/AppContext";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { TransactionDetailsFields } from "@/components/TransactionDetailsFields";
import { readBasket, emptyBasket, basketKey } from "@/utils/checkoutBasket";
import { formatCurrency, convertCurrency } from "@/utils/cardHelpers";
import { availableUnits, basketLine, postSale, prepareSale, saleAsk } from "@/utils/vendorCheckout";

export function VendorCheckout() {
  const app = useApp();
  return app.user && <Counter key={app.user.uid} {...app} />;
}
function Counter({ user, db, collectionItems, currency, secondaryCurrency }) {
  const [basket, setBasket] = useState(() => {
    try {
      return readBasket(user.uid, currency);
    } catch (e) {
      return { ...emptyBasket(currency), loadError: e.message };
    }
  });
  const persisted = useRef(Boolean(basket.lines.length || basket.submitted));
  const writing = useRef(false);
  const [query, setQuery] = useState("");
  const [error, setError] = useState("");
  const [receipt, setReceipt] = useState("");
  const [busy, setBusy] = useState(false);
  const save = (next) => {
    try {
      const current = localStorage.getItem(basketKey(user.uid));
      if (current !== null ? current !== JSON.stringify(basket) : persisted.current)
        throw new Error("This basket changed in another tab. Reload to review it.");
      localStorage.setItem(basketKey(user.uid), JSON.stringify(next));
      persisted.current = true;
      setBasket(next);
      setError("");
      setReceipt("");
      return true;
    } catch (e) {
      setError(e.message);
    }
  };
  const change = (index, update) =>
    save({
      ...basket,
      agreedTotal: "",
      lines: basket.lines.map((l, i) => (i === index ? { ...l, ...update } : l)),
    });
  const switchCurrency = (next) => {
    const convert = (value) =>
      value === "" ? "" : priceInput(convertCurrency(Number(value), next, basket.inputCurrency), next);
    save({
      ...basket,
      inputCurrency: next,
      agreedTotal: convert(basket.agreedTotal),
      lines: basket.lines.map((l) => ({ ...l, unitPrice: convert(l.unitPrice) })),
    });
  };
  const add = (item) => {
    try {
      const existing = basket.lines.findIndex((l) => l.entryId === item.entryId);
      if (existing >= 0) {
        const qty = Number(basket.lines[existing].quantity) + 1;
        if (qty > availableUnits(item)) throw new Error("All available copies are in this basket.");
        change(existing, { quantity: qty });
      } else {
        const line = basketLine(item, basket.currency);
        if (line.unitPrice !== "" && basket.inputCurrency !== basket.currency)
          line.unitPrice = priceInput(
            convertCurrency(Number(line.unitPrice), basket.inputCurrency, basket.currency),
            basket.inputCurrency,
          );
        save({ ...basket, agreedTotal: "", lines: [...basket.lines, line] });
      }
    } catch (e) {
      setError(e.message);
    }
  };
  const submit = async () => {
    if (writing.current) return;
    writing.current = true;
    setBusy(true);
    setError("");
    try {
      if (localStorage.getItem(basketKey(user.uid)) !== JSON.stringify(basket))
        throw new Error("Reload to review the latest basket.");
      const submitted = basket.submitted
        ? basket
        : { ...basket, submitted: true, reviewedTotal: preview?.total };
      if (!basket.submitted && (!preview || !save(submitted))) return;
      const paid = await postSale(db, user.uid, submitted);
      if (localStorage.getItem(basketKey(user.uid)) === JSON.stringify(submitted))
        localStorage.removeItem(basketKey(user.uid));
      const next = readBasket(user.uid, currency);
      persisted.current = Boolean(next.lines.length || next.submitted);
      setBasket(next);
      setReceipt("Sale recorded · " + formatCurrency(paid, basket.currency) + " · " + basket.id);
    } catch (e) {
      setError(e.message);
    } finally {
      writing.current = false;
      setBusy(false);
    }
  };
  const editAfterCheck = async () => {
    if (writing.current) return;
    setBusy(true);
    try {
      const receipt = await getDocFromServer(doc(db, "transactions", user.uid, "entries", basket.id));
      if (receipt.exists()) {
        await submit();
        return;
      }
      save({ ...basket, submitted: false, reviewedTotal: null });
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  };
  const rawSearch = query.trim();
  let search = rawSearch.toLowerCase(),
    scanned = false;
  if (/^https?:/i.test(rawSearch)) {
    try {
      search = scannedEntry(rawSearch, window.location.origin);
      scanned = true;
    } catch {
      search = rawSearch;
    }
  }
  const matches = collectionItems.filter(
    (i) =>
      !i.excludeFromSale &&
      Number.isSafeInteger(availableUnits(i)) &&
      availableUnits(i) > 0 &&
      (scanned
        ? String(i.entryId) === search
        : [i.entryId, i.name, i.set, i.number, i.certNumber, i.barcode].some((v) =>
            String(v ?? "")
              .toLowerCase()
              .includes(search),
          )),
  );
  let preview, problem;
  try {
    if (basket.lines.length) preview = prepareSale(collectionItems, basket);
  } catch (e) {
    problem = e.message;
  }
  const unitSum = basket.lines.reduce((a, l) => a + Number(l.unitPrice || 0) * Number(l.quantity || 0), 0);
  if (basket.loadError)
    return (
      <main>
        <h1 className="text-3xl font-bold">Counter checkout</h1>
        <p role="alert">Your saved basket could not be opened. {basket.loadError}</p>
        <Button
          onClick={() => {
            try {
              const key = basketKey(user.uid),
                raw = localStorage.getItem(key);
              if (raw != null) {
                localStorage.setItem(key + ":recovery:" + Date.now(), raw);
                localStorage.removeItem(key);
              }
              persisted.current = false;
              setBasket(emptyBasket(currency));
              setError("");
            } catch (e) {
              setError(e.message);
            }
          }}
        >
          Keep a copy and start a new basket
        </Button>
        {error && <p role="alert">{error}</p>}
      </main>
    );
  const step = 1 / minorUnitScale(basket.inputCurrency);
  const oldCurrency = currency !== basket.currency && !basket.submitted;
  const startInCurrentCurrency = () => {
    try {
      const current = localStorage.getItem(basketKey(user.uid));
      if (current && current !== JSON.stringify(basket))
        throw new Error("Reload to review the latest basket.");
      if (basket.lines.length)
        localStorage.setItem(basketKey(user.uid) + ":prior:" + basket.id, JSON.stringify(basket));
      save(emptyBasket(currency));
    } catch (e) {
      setError(e.message);
    }
  };
  return (
    <main className="mx-auto max-w-5xl space-y-4">
      <h1 className="text-3xl font-bold">Counter checkout</h1>
      <p className="text-sm text-muted-foreground">
        Your open basket is saved on this browser. Completed sales appear in your transaction log.
      </p>
      {receipt && (
        <p role="status" className="rounded-lg bg-green-50 p-3">
          {receipt}
        </p>
      )}
      {error && (
        <p role="alert" className="rounded-lg bg-red-50 p-3">
          {error}
        </p>
      )}
      {oldCurrency && (
        <div className="space-y-2 rounded-lg border p-3">
          <p>
            Your primary currency is now {currency}. This basket uses {basket.currency}.
          </p>
          <Button variant="outline" onClick={startInCurrentCurrency}>
            {basket.lines.length ? "Keep a copy and start" : "Start"} in {currency}
          </Button>
        </div>
      )}
      {basket.submitted && (
        <section className="rounded-lg border p-3" aria-label="Pending receipt">
          <p>Check this receipt before changing the sale.</p>
          <div className="mt-2 flex gap-2">
            <Button disabled={busy} onClick={submit}>
              Check or retry receipt
            </Button>
            <Button variant="outline" disabled={busy} onClick={editAfterCheck}>
              Back to basket
            </Button>
          </div>
        </section>
      )}
      <fieldset disabled={busy || basket.submitted || oldCurrency} className="grid gap-4 md:grid-cols-2">
        <section className="space-y-3 rounded-xl border bg-white p-4">
          <h2 className="text-lg font-semibold">Find stock</h2>
          <Input
            aria-label="Find stock"
            placeholder="Name, set, number or inventory ID"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key !== "Enter" || !rawSearch) return;
              const exact = matches.filter(
                (item) => String(item.entryId) === rawSearch || String(item.barcode || "") === rawSearch,
              );
              const match = exact.length === 1 ? exact[0] : matches.length === 1 ? matches[0] : null;
              if (match) {
                add(match);
                setQuery("");
              }
            }}
          />
          <ul className="max-h-96 divide-y overflow-auto">
            {matches.slice(0, 40).map((i) => {
              const ask = saleAsk(i, basket.currency);
              return (
                <li key={i.entryId} className="flex items-center justify-between gap-2 py-2">
                  <div>
                    <strong>{i.name}</strong>
                    <p className="text-xs">
                      {[i.set, i.number, i.condition, i.language, i.grade].filter(Boolean).join(" · ")}
                    </p>
                    <p className="text-xs">
                      {availableUnits(i)} available ·{" "}
                      {ask == null ? "Ask unknown" : formatCurrency(ask, basket.currency)}
                    </p>
                  </div>
                  <Button size="sm" onClick={() => add(i)}>
                    Add
                  </Button>
                </li>
              );
            })}
          </ul>
          {!matches.length && <p>No matching stock.</p>}
        </section>
        <section className="space-y-3 rounded-xl border bg-white p-4">
          <h2 className="text-lg font-semibold">Basket</h2>
          {!!secondaryCurrency && (
            <label>
              Sale currency{" "}
              <select value={basket.inputCurrency} onChange={(e) => switchCurrency(e.target.value)}>
                {[...new Set([basket.currency, secondaryCurrency, basket.inputCurrency])].map((c) => (
                  <option key={c}>{c}</option>
                ))}
              </select>
            </label>
          )}
          {!basket.lines.length && <p>Add a card to start a sale.</p>}
          {basket.lines.map((line, i) => (
            <div key={line.entryId} className="space-y-1 border-b pb-3">
              <div className="flex justify-between">
                <strong>{line.name}</strong>
                <button
                  className="text-sm underline"
                  onClick={() =>
                    save({ ...basket, agreedTotal: "", lines: basket.lines.filter((_, n) => n !== i) })
                  }
                >
                  Remove
                </button>
              </div>
              <div className="grid grid-cols-2 gap-2">
                <label className="text-xs">
                  Quantity
                  <Input
                    type="number"
                    min="1"
                    value={line.quantity}
                    onChange={(e) => change(i, { quantity: e.target.value })}
                  />
                </label>
                <label className="text-xs">
                  Price per copy ({basket.inputCurrency})
                  <Input
                    type="number"
                    min="0"
                    step={step}
                    value={line.unitPrice}
                    onChange={(e) => change(i, { unitPrice: e.target.value })}
                  />
                </label>
              </div>
            </div>
          ))}
          {basket.lines.length > 0 && (
            <>
              <label className="block text-sm">
                Agreed basket total ({basket.inputCurrency})
                <Input
                  type="number"
                  min={step}
                  step={step}
                  placeholder={priceInput(unitSum, basket.inputCurrency)}
                  value={basket.agreedTotal}
                  onChange={(e) => save({ ...basket, agreedTotal: e.target.value })}
                />
              </label>
              <TransactionDetailsFields
                value={basket.details}
                type="sale"
                onChange={(details) => save({ ...basket, details })}
              />
              {preview?.breakdown.hasConsignment && (
                <p className="text-sm">
                  Consignor payout {formatCurrency(preview.breakdown.consignorPayoutTotal, basket.currency)}{" "}
                  · Your proceeds {formatCurrency(preview.breakdown.vendorTakeHome, basket.currency)}
                </p>
              )}
              {problem && <p className="text-sm text-amber-800">{problem}</p>}
              <Button onClick={submit} disabled={busy || !preview}>
                {busy
                  ? "Recording…"
                  : "Confirm sale" +
                    (preview ? " · " + formatCurrency(preview.originalTotal, basket.inputCurrency) : "")}
              </Button>
            </>
          )}
        </section>
      </fieldset>
    </main>
  );
}
