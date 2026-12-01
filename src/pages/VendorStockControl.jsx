import { isIidaWorkspace } from "@/utils/vendorWorkspace";
import { useEffect, useMemo, useState } from "react";
import { createPortal } from "react-dom";
import qrcode from "qrcode-generator";
import { MapPin, Printer, ScanLine } from "lucide-react";
import { useApp } from "@/contexts/AppContext";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { formatCurrency } from "@/utils/cardHelpers";
import { isConsignedItem } from "@/utils/consignmentHelpers";
import { itemQuantity, scannedEntry, stockLabelLink, stocktakeRows } from "@/utils/stockControl";
import {
  closeStocktake,
  countStock,
  moveStock,
  startStocktake,
  watchMovements,
  watchStockControl,
} from "@/utils/stockControlStore";

const placeName = (value) => value || "Unassigned";
const stamp = (value) => value?.toDate?.().toLocaleString() || "Saving…";
const panel = "p-4 sm:p-6 space-y-4";
const field = "flex flex-col gap-1 text-sm font-medium";
const sectionTitle = "text-lg font-semibold";
const muted = "text-sm text-muted-foreground";

function Ask({ item, currency }) {
  for (const [amount, code] of [
    [item.overridePrice, item.overridePriceCurrency],
    [item.manualPrice, item.manualPriceCurrency],
    [item.customPrice, item.customPriceCurrency],
  ]) {
    if (amount != null && amount !== "" && Number.isFinite(Number(amount)))
      return formatCurrency(Number(amount), code || currency);
  }
  return "Ask unset";
}

function Label({ item, currency, close }) {
  const code = useMemo(() => {
    const qr = qrcode(0, "M");
    qr.addData(stockLabelLink(window.location.origin, item.entryId));
    qr.make();
    const side = qr.getModuleCount();
    const path = [];
    for (let y = 0; y < side; y++) {
      for (let x = 0; x < side; x++) {
        if (qr.isDark(y, x)) path.push(`M${x + 4} ${y + 4}h1v1h-1z`);
      }
    }
    return { side: side + 8, path: path.join("") };
  }, [item.entryId]);
  const sticker = (
    <div className="rafchu-stock-label">
      <svg
        viewBox={`0 0 ${code.side} ${code.side}`}
        role="img"
        aria-label="Inventory QR code"
        shapeRendering="crispEdges"
      >
        <rect width="100%" height="100%" fill="white" />
        <path d={code.path} fill="black" />
      </svg>
      <div>
        <small>{isIidaWorkspace() ? "IIDA" : "RAFCHU"}</small>
        <strong>{String(item.name || item.entryId)}</strong>
        <span>
          {[item.set, item.number && "#" + item.number, item.condition, item.language]
            .filter((v) => typeof v === "string")
            .join(" · ")}
        </span>
        <b>{item.excludeFromSale ? "Excluded from sale" : <Ask item={item} currency={currency} />}</b>
      </div>
    </div>
  );
  return createPortal(
    <div className="rafchu-label-overlay">
      <style>{`
      .rafchu-label-overlay{position:fixed;inset:0;z-index:1000;background:#0008;display:grid;place-items:center}
      .rafchu-label-dialog{max-width:min(96vw,28rem);border-radius:1rem;background:white;color:#211d19;padding:1.5rem}
      .rafchu-stock-label{box-sizing:border-box;width:50mm;height:25mm;overflow:hidden;background:white;color:black;display:flex;align-items:center;font:7pt/1.12 Arial,sans-serif}
      .rafchu-stock-label svg{width:24mm;height:24mm;flex:none}
      .rafchu-stock-label div{padding:1mm;overflow:hidden;overflow-wrap:anywhere;display:grid;gap:0.6mm}
      .rafchu-stock-label strong{font-size:8pt}
      .rafchu-stock-label small{font-size:5.5pt;letter-spacing:1px}
      @media print{@page{size:50mm 25mm;margin:0}html,body{margin:0!important;padding:0!important}body>*:not(.rafchu-label-overlay){display:none!important}.rafchu-label-overlay,.rafchu-label-dialog{display:block;position:static;background:white;padding:0;margin:0}.rafchu-label-tools{display:none!important}}
    `}</style>
      <div
        className="rafchu-label-dialog"
        role="dialog"
        aria-modal="true"
        aria-label="Print inventory label"
        onKeyDown={(event) => {
          if (event.key === "Escape") close();
        }}
      >
        <div className="rafchu-label-tools mb-3">
          <h2 className={sectionTitle}>Inventory label</h2>
          <p className={muted}>50 × 25 mm · Print at actual size.</p>
        </div>
        {sticker}
        <div className="rafchu-label-tools mt-4 flex gap-2">
          <Button autoFocus onClick={() => window.print()}>
            Print label
          </Button>
          <Button variant="outline" onClick={close}>
            Close
          </Button>
        </div>
      </div>
    </div>,
    document.body,
  );
}

function StockItem({ item, location, locations, currency, db, uid, run, busy }) {
  const entryId = String(item.entryId);
  const [move, setMove] = useState(null);
  const [label, setLabel] = useState(false);
  const [history, setHistory] = useState([]);
  const [failure, setFailure] = useState("");
  useEffect(
    () => watchMovements(db, uid, entryId, setHistory, (error) => setFailure(error.message)),
    [db, uid, entryId],
  );
  return (
    <Card className={panel}>
      <div className="flex flex-wrap justify-between gap-3">
        <div>
          <h2 className={sectionTitle}>{item.name || entryId}</h2>
          <p className="break-all font-mono text-xs text-muted-foreground">{entryId}</p>
        </div>
        <Button variant="outline" onClick={() => setLabel(true)}>
          <Printer size={16} className="mr-2" />
          Print label
        </Button>
      </div>
      <p>
        {[item.set, item.number, item.condition, item.language]
          .filter((v) => typeof v === "string")
          .join(" · ")}
      </p>
      <dl className="flex flex-wrap gap-5 text-sm">
        {Object.entries({
          Location: placeName(location),
          Quantity: itemQuantity(item) ?? "Check quantity",
          Custody: isConsignedItem(item) ? "Consigned" : "Owned",
          Sale: item.excludeFromSale ? "Excluded" : "Available",
        }).map(([k, v]) => (
          <div key={k}>
            <dt className={muted}>{k}</dt>
            <dd className="font-semibold">{v}</dd>
          </div>
        ))}
        <div>
          <dt className={muted}>Recorded ask</dt>
          <dd>
            <Ask item={item} currency={currency} />
          </dd>
        </div>
      </dl>
      {move ? (
        <form
          className="space-y-3"
          onSubmit={(event) => {
            event.preventDefault();
            run(async () => {
              await moveStock(db, uid, entryId, move.from, move.to, move.reason);
              setMove(null);
            }, "Location saved.");
          }}
        >
          <p className={muted}>
            Move all units from {placeName(move.from)}. Leave the destination empty to clear the assignment.
          </p>
          <label className={field}>
            Destination
            <Input
              list="stock-locations"
              maxLength={80}
              value={move.to}
              onChange={(event) => setMove({ ...move, to: event.target.value })}
            />
          </label>
          <label className={field}>
            Movement reason
            <Input
              required
              maxLength={300}
              value={move.reason}
              onChange={(event) => setMove({ ...move, reason: event.target.value })}
            />
          </label>
          <div className="flex gap-2">
            <Button type="submit" disabled={busy}>
              Save move
            </Button>
            <Button variant="outline" onClick={() => setMove(null)}>
              Cancel
            </Button>
          </div>
        </form>
      ) : (
        <Button onClick={() => setMove({ from: location, to: "", reason: "" })}>
          <MapPin size={16} className="mr-1" />
          Move stock
        </Button>
      )}
      <datalist id="stock-locations">
        {locations.map((v) => (
          <option key={v} value={v} />
        ))}
      </datalist>
      {failure && <p role="alert">{failure}</p>}
      {history.length > 0 && (
        <details>
          <summary className="cursor-pointer font-semibold">Movement history ({history.length})</summary>
          <ul className="mt-2 space-y-2 text-sm">
            {history.map((row) => (
              <li key={row.id}>
                <b>
                  {placeName(row.from)} → {placeName(row.to)}
                </b>{" "}
                · {stamp(row.createdAt)}
                <br />
                {row.reason}
              </li>
            ))}
          </ul>
        </details>
      )}
      {label && <Label item={item} currency={currency} close={() => setLabel(false)} />}
    </Card>
  );
}

function CountDetail({ count, db, uid, run, busy }) {
  const [scan, setScan] = useState("");
  const [quantity, setQuantity] = useState("1");
  const [recount, setRecount] = useState(null);
  const [closingRevision, setClosingRevision] = useState(null);
  const open = count.status === "open";
  const rows = stocktakeRows(count.opening, count.observations, count.closing);
  return (
    <Card className={panel}>
      <div>
        <h2 className={sectionTitle}>{placeName(count.location)} stocktake</h2>
        <p className={muted}>
          {open ? "Open" : "Closed"} · {stamp(open ? count.createdAt : count.closedAt)}
        </p>
      </div>
      {open && (
        <form
          className="space-y-3"
          onSubmit={(event) => {
            event.preventDefault();
            run(async () => {
              const id = scannedEntry(scan, window.location.origin);
              await countStock(
                db,
                uid,
                count.id,
                id,
                quantity,
                recount?.entryId === id ? recount.revision : null,
              );
              setScan("");
              setQuantity("1");
              setRecount(null);
            }, "Count saved.");
          }}
        >
          <div className="grid gap-3 sm:grid-cols-[1fr_7rem]">
            <label className={field}>
              Scan label or enter inventory ID
              <Input
                required
                autoComplete="off"
                value={scan}
                onChange={(event) => {
                  setScan(event.target.value);
                  setRecount(null);
                }}
              />
            </label>
            <label className={field}>
              Units counted
              <Input
                type="number"
                min="0"
                step="1"
                required
                value={quantity}
                onChange={(event) => setQuantity(event.target.value)}
              />
            </label>
          </div>
          <Button disabled={busy} type="submit">
            {recount ? "Save recount" : "Record count"}
          </Button>
        </form>
      )}
      <div>
        <h3 className="font-semibold">{open ? "Scanned entries" : "Count report"}</h3>
        {open && !count.observations.length && <p className={muted}>No entries scanned yet.</p>}
        {!open && (
          <p className={muted}>
            {rows.filter((row) => row.difference !== 0).length} differences against opening stock ·{" "}
            {rows.filter((row) => row.changed).length} inventory changes during the count
          </p>
        )}
        <ul className="divide-y">
          {(open ? rows.filter((row) => row.scanned) : rows).map((row) => (
            <li className="py-2 text-sm" key={row.entryId}>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <b>{row.name}</b> · counted {row.counted}
                  <small className="block break-all text-muted-foreground">{row.entryId}</small>
                </div>
                {open && (
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => {
                      const prior = count.observations.find((obs) => obs.entryId === row.entryId);
                      setRecount(prior);
                      setScan(row.entryId);
                      setQuantity(String(row.counted));
                    }}
                  >
                    Recount
                  </Button>
                )}
              </div>
              {!open && (
                <p>
                  Opening {row.expected} · Closing {row.current} ·{" "}
                  {row.difference === 0
                    ? "Matched opening"
                    : (row.difference > 0 ? "+" : "") + row.difference + " vs opening"}
                  {row.changed && " · Inventory changed"}
                  {!row.scanned && " · Unscanned"}
                </p>
              )}
            </li>
          ))}
        </ul>
      </div>
      {open &&
        (closingRevision != null ? (
          <div className="space-y-2">
            <p className={muted}>
              Unscanned entries will show zero counted. Closing saves this report and ends scanning.
            </p>
            <div className="flex flex-wrap gap-2">
              <Button
                disabled={busy}
                onClick={() =>
                  run(async () => {
                    try {
                      await closeStocktake(db, uid, count.id, closingRevision);
                    } finally {
                      setClosingRevision(null);
                    }
                  }, "Stocktake closed.")
                }
              >
                Confirm close
              </Button>
              <Button variant="outline" onClick={() => setClosingRevision(null)}>
                Keep counting
              </Button>
            </div>
          </div>
        ) : (
          <Button variant="outline" onClick={() => setClosingRevision(count.revision)}>
            Close stocktake
          </Button>
        ))}
    </Card>
  );
}

function StockWorkspace({ db, uid }) {
  const [state, setState] = useState({});
  const [failed, setFailed] = useState("");
  const [status, setStatus] = useState("");
  const [busy, setBusy] = useState(false);
  const [tab, setTab] = useState("stock");
  const [search, setSearch] = useState("");
  const [place, setPlace] = useState(null);
  const [selected, setSelected] = useState(
    () => new URLSearchParams(window.location.search).get("entry") || "",
  );
  const [countId, setCountId] = useState("");
  const [countLocation, setCountLocation] = useState("");
  useEffect(
    () =>
      watchStockControl(
        db,
        uid,
        (patch) => setState((old) => ({ ...old, ...patch })),
        (error) => setFailed(error.message),
      ),
    [db, uid],
  );
  async function run(action, message) {
    if (busy) return;
    setBusy(true);
    setStatus("");
    setFailed("");
    try {
      await action();
      setStatus(message);
    } catch (error) {
      setFailed(error.message);
    } finally {
      setBusy(false);
    }
  }
  const { items, assignments, counts, currency } = state;
  const places = new Map((assignments || []).map((row) => [row.entryId, row.location]));
  const locations = [...new Set(places.values())].sort();
  const item = items?.find((row) => String(row.entryId) === selected);
  const term = search.trim().toLowerCase();
  const matches = (items || []).filter((row) => {
    const loc = places.get(String(row.entryId)) || "";
    return (
      (place === null || place === loc) &&
      [row.name, row.set, row.number, row.entryId, loc].some((value) =>
        String(value || "")
          .toLowerCase()
          .includes(term),
      )
    );
  });
  const count = counts?.find((row) => row.id === countId);
  const ready = items && assignments && counts;
  return (
    <div className="mx-auto max-w-5xl space-y-5 p-4 sm:p-6">
      <header>
        <h1 className="text-3xl font-bold tracking-tight">Stock control</h1>
        <p className="mt-1 text-muted-foreground">
          Locate inventory, print labels and count physical stock.
        </p>
      </header>
      <div className="flex gap-2" aria-label="Stock control tools">
        {[
          ["stock", "Find stock"],
          ["counts", "Stocktakes"],
        ].map(([key, title]) => (
          <Button
            key={key}
            aria-pressed={tab === key}
            variant={tab === key ? "default" : "outline"}
            onClick={() => setTab(key)}
          >
            {title}
          </Button>
        ))}
      </div>
      {failed && (
        <p role="alert" className="rounded-lg bg-red-50 p-3 text-red-900">
          {failed}
        </p>
      )}
      {status && (
        <p role="status" className={muted}>
          {status}
        </p>
      )}
      {!ready && !failed && <p>Loading your stock…</p>}
      {ready &&
        (tab === "stock" ? (
          <>
            <Card className={panel}>
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  run(async () => {
                    const id = scannedEntry(search, window.location.origin);
                    if (!items.some((row) => String(row.entryId) === id))
                      throw new Error("No inventory entry matches that ID.");
                    setSelected(id);
                    setPlace(null);
                    setSearch("");
                  }, "Inventory entry opened.");
                }}
                className="flex flex-wrap items-end gap-3"
              >
                <label className={field + " min-w-0 flex-1"}>
                  Find a card or scan its label
                  <Input
                    placeholder="Name, set, location or ID"
                    value={search}
                    onChange={(event) => setSearch(event.target.value)}
                  />
                </label>
                <Button type="submit" variant="outline">
                  <ScanLine size={16} className="mr-2" />
                  Open ID
                </Button>
              </form>
              <div className="flex flex-wrap items-center justify-between gap-3">
                <label className={field}>
                  Location
                  <select
                    className="rounded border bg-card p-2"
                    value={place === null ? "-1" : place === "" ? "-2" : locations.indexOf(place)}
                    onChange={(e) =>
                      setPlace(e.target.value === "-1" ? null : locations[Number(e.target.value)] || "")
                    }
                  >
                    <option value="-1">All locations</option>
                    <option value="-2">Unassigned</option>
                    {locations.map((name, i) => (
                      <option key={name} value={i}>
                        {name}
                      </option>
                    ))}
                  </select>
                </label>
                <span className={muted}>{matches.length} inventory entries</span>
              </div>
              <div className="max-h-72 overflow-auto divide-y">
                {matches.map((row) => (
                  <button
                    key={row.entryId}
                    type="button"
                    className="flex w-full flex-wrap justify-between gap-1 py-2 text-left text-sm hover:bg-accent"
                    onClick={() => setSelected(String(row.entryId))}
                  >
                    <span>
                      <b>{String(row.name || row.entryId)}</b> ·{" "}
                      {typeof row.set === "string" ? row.set : row.condition}
                    </span>
                    <span>
                      {placeName(places.get(String(row.entryId)))} · {itemQuantity(row) ?? "?"} units
                    </span>
                  </button>
                ))}
              </div>
            </Card>
            {item ? (
              <StockItem
                key={selected}
                {...{ item, locations, db, uid, currency, run, busy }}
                location={places.get(selected) || ""}
              />
            ) : (
              selected && <p role="status">This entry is no longer in your inventory.</p>
            )}
          </>
        ) : (
          <>
            <Card className={panel}>
              <h2 className={sectionTitle}>Count a location</h2>
              <form
                className="flex flex-wrap items-end gap-2"
                onSubmit={(event) => {
                  event.preventDefault();
                  run(
                    async () => setCountId(await startStocktake(db, uid, countLocation)),
                    "Stocktake opened.",
                  );
                }}
              >
                <label className={field + " grow"}>
                  Location
                  <Input
                    list="count-locations"
                    maxLength={80}
                    placeholder="Unassigned"
                    value={countLocation}
                    onChange={(event) => setCountLocation(event.target.value)}
                  />
                </label>
                <datalist id="count-locations">
                  {locations.map((v) => (
                    <option key={v} value={v} />
                  ))}
                </datalist>
                <Button type="submit" disabled={busy}>
                  Start or resume
                </Button>
              </form>
              {counts.length > 0 && (
                <label className={field}>
                  Saved stocktakes
                  <select
                    className="rounded border bg-card p-2"
                    value={countId}
                    onChange={(event) => setCountId(event.target.value)}
                  >
                    <option value="">Select a stocktake</option>
                    {[...counts]
                      .sort((a, b) => (b.createdAt?.toMillis() || 0) - (a.createdAt?.toMillis() || 0))
                      .map((row) => (
                        <option key={row.id} value={row.id}>
                          {placeName(row.location)} · {row.status} · {stamp(row.createdAt)}
                        </option>
                      ))}
                  </select>
                </label>
              )}
            </Card>
            {count && <CountDetail key={count.id} {...{ count, db, uid, run, busy }} />}
          </>
        ))}
    </div>
  );
}

export function VendorStockControl() {
  const { user, db } = useApp();
  return user?.uid && db ? <StockWorkspace db={db} uid={user.uid} key={user.uid} /> : null;
}
