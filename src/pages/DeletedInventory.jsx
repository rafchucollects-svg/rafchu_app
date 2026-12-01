import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { getDocs, query, where } from "firebase/firestore";
import { ChevronLeft, ChevronRight, Package, RefreshCw, Search } from "lucide-react";
import { useApp } from "@/contexts/AppContext";
import { workspaceCollection as collection } from "@/utils/workspaceFirestore";
import { Button } from "@/components/ui/button";

const flags = [
  ["isReverseHolo", "Reverse Holo"], ["isFirstEdition", "1st Edition"],
  ["isStampedPromo", "Stamped Promo"], ["isSealed", "Sealed"],
  ["isAutographed", "Autographed"], ["isPokeBall", "Poké Ball"],
  ["isMasterBall", "Master Ball"], ["isUnlimited", "Unlimited"],
];
const inputClass = "min-h-11 w-full min-w-0 rounded-xl border border-input bg-card px-3 py-2 text-sm";
const muted = "text-sm text-muted-foreground";

function timestamp(value) {
  const date = value?.toDate ? value.toDate() : new Date(value ?? NaN);
  return Number.isFinite(date.getTime()) ? date.getTime() : null;
}

function displayDate(ms) {
  return ms == null ? "Date unavailable" : new Date(ms).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

function localDay(ms) {
  const date = new Date(ms);
  return [date.getFullYear(), String(date.getMonth() + 1).padStart(2, "0"), String(date.getDate()).padStart(2, "0")].join("-");
}

function amount(value, currency) {
  if (value == null || value === "" || !Number.isFinite(Number(value))) return "Not recorded";
  return Number(value).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + " " + (currency || "(currency not recorded)");
}

async function loadDeletedInventory(db, uid) {
  const [trash, log, inventory] = await Promise.allSettled([
    getDocs(collection(db, "collections", uid, "trash")),
    getDocs(collection(db, "transactions", uid, "entries")),
    getDocs(query(collection(db, "vendor_transactions"), where("userId", "==", uid))),
  ]);
  if (trash.status === "rejected") throw trash.reason;
  const rows = result => result.status === "fulfilled" ? result.value.docs.map(doc => ({ ...doc.data(), id: doc.id })) : [];
  const matches = new Map();
  function addMatches(transaction, source, items) {
    for (const item of items || []) {
      if (!item.entryId) continue;
      const key = String(item.entryId);
      const references = matches.get(key) || [];
      if (references.some(ref => ref.id === transaction.id && ref.source === source)) continue;
      references.push({ id: transaction.id, source, type: transaction.type || "Unspecified",
        date: timestamp(transaction.ts || transaction.timestamp || transaction.createdAt) });
      matches.set(key, references);
    }
  }
  for (const entry of rows(log)) addMatches(entry, "Transaction log", entry.itemsOut);
  for (const entry of rows(inventory)) {
    if (["sale", "trade"].includes(entry.type)) addMatches(entry, "Inventory sales", entry.cards);
  }
  const entries = rows(trash).map(deletion => ({
    ...deletion, item: deletion.item || {}, deletedTime: timestamp(deletion.deletedAt),
    matches: matches.get(String(deletion.item?.entryId || deletion.id)) || [],
  })).sort((a, b) => (b.deletedTime ?? -Infinity) - (a.deletedTime ?? -Infinity) || a.id.localeCompare(b.id));
  return { entries, matchesAvailable: log.status === "fulfilled" && inventory.status === "fulfilled" };
}

function DeletedRecord({ entry, matchesAvailable }) {
  const { item, matches } = entry;
  const details = [
    ["Purchase price per card", amount(item.buyPrice, item.buyPriceCurrency)],
    ["Asking price override per card", amount(item.overridePrice, item.overridePriceCurrency)],
    ["Inventory entry ID", item.entryId || entry.id],
    ["Acquisition transaction ID", item.acquisitionTransactionId || "Not recorded"],
  ];
  const tags = [item.condition, item.isGraded && ([item.gradingCompany, item.grade].filter(Boolean).join(" ") || "Graded"),
    ...flags.filter(([key]) => item[key]).map(([,label]) => label), item.language].filter(Boolean);
  return <article className="min-w-0 rounded-2xl border border-border bg-card p-4 shadow-sm sm:p-5" aria-label={(item.name || "Unnamed card") + " deleted record"}>
    <div className="flex items-start gap-4">
      {item.image ? <img src={item.image} alt={item.name || "Card"} loading="lazy" className="h-28 w-20 shrink-0 rounded-lg bg-muted object-contain" />
        : <div className="grid h-28 w-20 shrink-0 place-items-center rounded-lg bg-muted"><Package aria-hidden="true" /></div>}
      <div className="min-w-0 flex-1">
        <div className="flex flex-col gap-2 sm:flex-row sm:justify-between">
          <div><h2 className="break-words text-lg font-bold">{item.name || "Unnamed card"}</h2><p className={muted}>{item.set || "Set not recorded"}{item.number != null && item.number !== "" && " #" + item.number}</p></div>
          <span className="h-fit w-fit rounded-lg bg-muted px-2 py-1 text-xs font-semibold">{matchesAvailable ? (matches.length ? "Exact outgoing match" : "No exact outgoing match") : "Match check unavailable"}</span>
        </div>
        <div className="mt-2 flex flex-wrap gap-1.5 text-xs">{tags.map((tag, index) => <span key={index} className="rounded-md bg-muted px-2 py-1">{tag}</span>)}</div>
        <p className="mt-3 text-sm">Qty: {item.quantity ?? 1}</p>
        <p className={muted}>Deleted: <time dateTime={entry.deletedTime == null ? undefined : new Date(entry.deletedTime).toISOString()}>{displayDate(entry.deletedTime)}</time></p>
      </div>
    </div>
    <details className="mt-4 border-t pt-3"><summary className="cursor-pointer text-sm font-semibold">View retained details</summary>
      <dl className="mt-4 grid gap-3 text-sm sm:grid-cols-2">{details.map(([key,value]) => <div key={key}><dt className={muted}>{key}</dt><dd className="break-words font-medium">{value}</dd></div>)}</dl>
      <p className="mt-3 text-xs text-muted-foreground">Prices are the values retained at deletion, not confirmed sale proceeds.</p>
      {item.notes && <div className="mt-3"><strong>Retained notes</strong><p className="whitespace-pre-wrap break-words">{String(item.notes)}</p></div>}
      <h3 className="mt-4 font-semibold">Outgoing transaction matches</h3>
      {!matchesAvailable ? <p className={muted}>Transaction records could not be fully loaded. Refresh to retry.</p> : matches.length ? <ul className="mt-2 space-y-2">{matches.map(match => <li className="rounded-lg bg-muted p-3" key={match.source + ":" + match.id}>
        <p className="capitalize">{match.type} · {displayDate(match.date)}</p><p className={muted}>{match.source}</p><p className="break-all font-mono text-xs">{match.id}</p>
      </li>)}</ul> : <p className={muted}>No outgoing line with this inventory entry ID was found. Compare card details and dates before treating this as a missing sale or trade.</p>}
    </details>
  </article>;
}

export function DeletedInventory() {
  const { db, user } = useApp();
  const uid = user?.uid;
  const [result, setResult] = useState(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [refresh, setRefresh] = useState(0);
  const [filters, setFilters] = useState({ search: "", match: "all", start: "", end: "" });
  const [page, setPage] = useState(1);
  const [perPage, setPerPage] = useState(25);
  useEffect(() => {
    let cancelled = false;
    setResult(null); setError(""); setLoading(Boolean(db && uid));
    if (db && uid) loadDeletedInventory(db, uid)
      .then(data => { if (!cancelled) setResult({ ...data, uid }); })
      .catch(() => { if (!cancelled) setError("Could not load deleted inventory. Please retry."); })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [db, uid, refresh]);
  const entries = useMemo(() => result?.uid === uid && result ? result.entries : [], [result, uid]);
  const matchesAvailable = Boolean(result?.uid === uid && result?.matchesAvailable);
  const filtered = useMemo(() => entries.filter(({ item, id, matches, deletedTime }) => {
    const text = [item.name, item.set, item.number, item.condition, item.gradingCompany, item.grade,
      item.notes, item.entryId, id, ...flags.filter(([key]) => item[key]).map(([, label]) => label)].join(" ").toLowerCase();
    if (!text.includes(filters.search.trim().toLowerCase())) return false;
    if (matchesAvailable && (filters.match === "matched" && !matches.length || filters.match === "unmatched" && matches.length)) return false;
    if (deletedTime == null) return !filters.start && !filters.end;
    const day = localDay(deletedTime);
    return (!filters.start || day >= filters.start) && (!filters.end || day <= filters.end);
  }), [entries, filters, matchesAvailable]);
  const pages = Math.max(1, Math.ceil(filtered.length / perPage));
  const currentPage = Math.min(page, pages);
  const first = (currentPage - 1) * perPage;
  const visible = filtered.slice(first, first + perPage);
  const matched = entries.filter(entry => entry.matches.length).length;
  const active = Boolean(filters.search || filters.match !== "all" || filters.start || filters.end);
  function change(key, value) { setFilters(previous => ({ ...previous, [key]: value })); setPage(1); }
  function clear() { setFilters({ search: "", match: "all", start: "", end: "" }); setPage(1); }
  const reload = () => setRefresh(previous => previous + 1);
  return <div className="mx-auto max-w-6xl space-y-6">
    <header className="flex flex-wrap items-start justify-between gap-4">
      <div><p className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">Vendor Toolkit</p><h1 className="mt-1 text-3xl font-bold">Deleted inventory</h1>
        <p className="mt-2 text-sm text-muted-foreground">Review retained deletions and compare them with your recorded sales and trades.</p></div>
      <Button variant="outline" disabled={loading || !uid} onClick={reload}><RefreshCw className="mr-2 h-4 w-4" />Refresh</Button>
    </header>
    <div className="flex flex-wrap gap-4 text-sm font-semibold"><Link className="underline" to="/vendor/inventory">Back to inventory</Link><Link className="underline" to="/vendor/transaction-log">Open transaction log</Link></div>
    {!uid ? <p>Sign in to view your deleted inventory.</p> : loading ? <p role="status">Loading deleted inventory…</p> : error ? <div role="alert">{error} <Button onClick={reload}>Retry</Button></div> : <>
      <dl className="grid gap-3 sm:grid-cols-3">{[["Deleted records",entries.length],["No exact outgoing match",matchesAvailable ? entries.length - matched : "Unavailable"],["With exact outgoing match",matchesAvailable ? matched : "Unavailable"]].map(([label,value]) => <div key={label} className="rounded-2xl border bg-card p-5"><dt className={muted}>{label}</dt><dd className="mt-2 text-3xl font-bold">{value}</dd></div>)}</dl>
      <div className="rounded-xl border border-amber-200 bg-amber-50 p-4 text-sm text-amber-950"><p>Recorded sales can also appear here. A missing exact match needs review because some transactions omit inventory entry IDs.</p><p>All retained deletion records are available below. Restored cards and older deletions that were never retained may be absent.</p></div>
      {!matchesAvailable && <p role="alert">Your deleted records loaded, but the transaction check is incomplete. Refresh to retry. Match filters are temporarily unavailable.</p>}
      <section aria-label="Filter deleted inventory" className="grid gap-3 rounded-2xl border bg-card p-4 sm:grid-cols-2 lg:grid-cols-4">
        <label className="sm:col-span-2">Search deleted cards<span className="relative block"><Search aria-hidden="true" className="absolute left-3 top-3 h-4 w-4" /><input className={inputClass + " pl-9"} type="search" value={filters.search} placeholder="Name, set, number, tag or entry ID" onChange={event => change("search",event.target.value)} /></span></label>
        <label>Deleted from<input className={inputClass} type="date" value={filters.start} onChange={event => change("start",event.target.value)} /></label>
        <label>Deleted through<input className={inputClass} type="date" value={filters.end} onChange={event => change("end",event.target.value)} /></label>
        <label>Outgoing transaction match<select className={inputClass} value={filters.match} disabled={!matchesAvailable} onChange={event => change("match",event.target.value)}><option value="all">All records</option><option value="unmatched">No exact outgoing match</option><option value="matched">With exact outgoing match</option></select></label>
        {active && <Button variant="ghost" onClick={clear}>Clear filters</Button>}
        {filters.start && filters.end && filters.start > filters.end && <p role="alert">The start date must be on or before the end date.</p>}
      </section>
      <div className="flex flex-wrap items-center justify-between gap-3 text-sm"><p role="status">{filtered.length ? `Showing ${first + 1}–${Math.min(first + perPage, filtered.length)} of ${filtered.length} records` : "0 records"}{active && ` (${entries.length} retained in total)`}</p>
        <label>Per page <select value={perPage} onChange={event => { setPerPage(Number(event.target.value)); setPage(1); }}>{[25,50,100].map(size => <option key={size}>{size}</option>)}</select></label></div>
      <div className="space-y-3">{visible.map(entry => <DeletedRecord key={entry.id} entry={entry} matchesAvailable={matchesAvailable} />)}</div>
      {!visible.length && <div className="rounded-2xl border bg-card p-10 text-center"><h2 className="font-semibold">{entries.length ? "No matching deleted records" : "No retained deletions"}</h2>
        <p className={muted}>{entries.length ? "Try a different search or clear your filters." : "Cards removed from inventory through supported deletion flows will appear here."}</p>{active && <Button variant="outline" onClick={clear}>Clear filters</Button>}</div>}
      {filtered.length > 0 && <nav aria-label="Deleted inventory pages" className="flex items-center justify-between gap-3"><Button variant="outline" disabled={currentPage === 1} onClick={() => setPage(currentPage - 1)}><ChevronLeft />Previous</Button><p>Page {currentPage} of {pages}</p><Button variant="outline" disabled={currentPage === pages} onClick={() => setPage(currentPage + 1)}>Next<ChevronRight /></Button></nav>}
    </>}
  </div>;
}
