import { useEffect, useMemo, useState } from "react";
import { useApp } from "@/contexts/AppContext";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { SUPPORTED_CURRENCIES } from "@/utils/cardHelpers";
import { computeClose, dailyTill, minorScale, tillDay, tillLine } from "@/utils/tillClose";
import { saveClose, watchTill } from "@/utils/tillCloseStore";

const field = "flex flex-col gap-1 text-sm font-medium";
const panel = "space-y-4 p-4 sm:p-6";
const minorMoney = (value, currency) =>
  value == null || !currency
    ? "—"
    : new Intl.NumberFormat(undefined, { style: "currency", currency }).format(
        value / minorScale(currency),
      );
const methodName = (method) =>
  ({
    cash: "Cash",
    card: "Card",
    bank_transfer: "Bank transfer",
    mobilepay: "MobilePay",
    paypal: "PayPal",
    wise: "Wise",
  })[method] || method;

function ReceiptBreakdown({ lines, currency }) {
  const net = new Map();
  const review = [];
  for (const row of lines) {
    if (row.reason) review.push(row);
    else net.set(row.method, (net.get(row.method) || 0) + row.signedMinor);
  }
  return (
    <div className="space-y-3">
      <h3 className="font-semibold">Recorded payments</h3>
      {net.size ? (
        <dl className="divide-y">
          {[...net].map(([method, total]) => (
            <div key={method} className="flex justify-between gap-2 py-1">
              <dt>{methodName(method)}</dt>
              <dd>{minorMoney(total, currency)}</dd>
            </div>
          ))}
        </dl>
      ) : (
        <p className="text-sm text-muted-foreground">No classified payments in this currency.</p>
      )}
      {review.length > 0 && (
        <details>
          <summary className="cursor-pointer font-semibold">
            Outside payment totals ({review.length})
          </summary>
          <ul className="divide-y text-sm">
            {review.map((row) => (
              <li className="py-2" key={row.id}>
                <b>{row.reason}</b> · {row.type || "Unknown type"} · {minorMoney(row.minor, row.currency)}
                <small className="block break-all">{row.id}</small>
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

function DrawerTotals({ report }) {
  return (
    <dl className="grid gap-3 text-sm sm:grid-cols-3">
      {Object.entries({
        "Opening float": report.openingMinor,
        "Recorded cash, net": report.cashMinor,
        "Other cash movement": report.adjustmentMinor,
        "Expected in drawer": report.expectedMinor,
        "Counted in drawer": report.countedMinor,
        "Over / short": report.varianceMinor,
      }).map(([label, amount]) => (
        <div key={label}>
          <dt className="text-muted-foreground">{label}</dt>
          <dd className="text-lg font-semibold">{minorMoney(amount, report.currency)}</dd>
        </div>
      ))}
    </dl>
  );
}

function DrawerForm({ db, uid, day, currency, lines, saved }) {
  const [values, setValues] = useState({ opening: "", counted: "", adjustment: "", note: "" });
  const [reviewed, setReviewed] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const input = (key, value) => {
    setReviewed(null);
    setValues({ ...values, [key]: value });
  };
  const relevant = lines.filter((row) => row.currency === currency || !row.currency);
  const sourceProjection = (row) => [
    row.id,
    row.type,
    row.method,
    row.status,
    row.day,
    row.currency,
    row.minor,
    row.direction,
    row.reason,
    row.signedMinor,
  ];
  const changedSince = (snapshot) =>
    JSON.stringify(snapshot.lines.map(sourceProjection)) !== JSON.stringify(relevant.map(sourceProjection));
  if (saved)
    return (
      <Card className={panel}>
        <h2 className="text-xl font-semibold">
          Saved drawer close · {saved.day} · {saved.currency}
        </h2>
        <p className="text-sm text-muted-foreground">
          Saved {saved.createdAt?.toDate?.().toLocaleString() || "just now"} · {saved.lines.length} log
          entries captured
        </p>
        <DrawerTotals report={saved} />
        {saved.note && <p className="whitespace-pre-wrap">{saved.note}</p>}
        <ReceiptBreakdown lines={saved.lines} currency={saved.currency} />
        {changedSince(saved) && (
          <p role="status" className="rounded border border-amber-300 p-3 text-sm">
            The transaction log has changed since this close. The figures above are the saved snapshot.
          </p>
        )}
      </Card>
    );
  async function submit(event) {
    event.preventDefault();
    setError("");
    try {
      if (!reviewed) {
        setReviewed(computeClose(lines, day, currency, values));
        return;
      }
      setBusy(true);
      await saveClose(db, uid, reviewed, values);
    } catch (e) {
      setError(e.message);
      setReviewed(null);
    } finally {
      setBusy(false);
    }
  }
  return (
    <Card className={panel}>
      <h2 className="text-xl font-semibold">Drawer · {currency}</h2>
      <ReceiptBreakdown lines={relevant} currency={currency} />
      <form className="space-y-4" onSubmit={submit}>
        <div className="grid gap-3 sm:grid-cols-3">
          {[
            ["opening", "Opening float"],
            ["counted", "Closing cash count"],
            ["adjustment", "Other cash in (+) / out (−)"],
          ].map(([key, label]) => (
            <label key={key} className={field}>
              {label}
              <Input
                inputMode="decimal"
                placeholder={key === "adjustment" ? "0" : undefined}
                required={key !== "adjustment"}
                value={values[key]}
                onChange={(e) => input(key, e.target.value)}
              />
            </label>
          ))}
        </div>
        <label className={field}>
          Drawer note
          <Input
            maxLength={500}
            placeholder="For example, cash taken to the bank"
            value={values.note}
            onChange={(e) => input("note", e.target.value)}
          />
        </label>
        {reviewed && <DrawerTotals report={reviewed} />}
        {reviewed && changedSince(reviewed) && (
          <p role="status">The transaction log has changed. Review the updated figures before saving.</p>
        )}
        {error && (
          <p role="alert" className="text-red-700">
            {error}
          </p>
        )}
        {reviewed && changedSince(reviewed) ? (
          <Button onClick={() => setReviewed(null)}>Revise close</Button>
        ) : (
          <Button type="submit" disabled={busy}>
            {busy ? "Saving…" : reviewed ? "Save drawer close" : "Review close"}
          </Button>
        )}
      </form>
    </Card>
  );
}

function TillWorkspace({ db, uid, primary }) {
  const [day, setDay] = useState(() => tillDay(new Date()));
  const [currency, setCurrency] = useState(primary || "EUR");
  const [source, setSource] = useState({});
  const [error, setError] = useState("");
  useEffect(
    () =>
      watchTill(
        db,
        uid,
        (patch) => setSource((old) => ({ ...old, ...patch })),
        (e) => setError(e.message),
      ),
    [db, uid],
  );
  const lines = useMemo(() => dailyTill(source.entries || [], day), [source.entries, day]);
  const undated = useMemo(
    () => (source.entries || []).filter((row) => !tillLine(row).day).length,
    [source.entries],
  );
  const currencies = [
    ...new Set([
      currency,
      ...SUPPORTED_CURRENCIES.map((row) => row.code),
      ...lines.map((row) => row.currency).filter(Boolean),
    ]),
  ];
  const history = (source.saved || [])
    .slice()
    .sort((a, b) => b.day.localeCompare(a.day) || a.currency.localeCompare(b.currency));
  const saved = history.find((row) => row.day === day && row.currency === currency);
  return (
    <main className="mx-auto max-w-4xl space-y-5">
      <header>
        <h1 className="text-3xl font-bold tracking-tight">Till close</h1>
        <p className="mt-1 text-muted-foreground">
          Compare the physical drawer with payments in your Rafchu Transaction Log. Business dates use
          Helsinki time.
        </p>
      </header>
      <Card className={panel}>
        <div className="flex flex-wrap gap-3">
          <label className={field}>
            Business date
            <Input type="date" value={day} onChange={(event) => setDay(event.target.value)} />
          </label>
          <label className={field}>
            Drawer currency
            <select
              className="h-11 rounded border bg-card px-2"
              value={currency}
              onChange={(e) => setCurrency(e.target.value)}
            >
              {currencies.map((code) => (
                <option key={code}>{code}</option>
              ))}
            </select>
          </label>
        </div>
        {history.length > 0 && (
          <label className={field}>
            Saved closes
            <select
              className="h-11 rounded border bg-card px-2"
              value={saved?.id || ""}
              onChange={(e) => {
                const selected = history.find((row) => row.id === e.target.value);
                if (selected) {
                  setDay(selected.day);
                  setCurrency(selected.currency);
                }
              }}
            >
              <option value="">Select a saved close</option>
              {history.map((row) => (
                <option key={row.id} value={row.id}>
                  {row.day} · {row.currency}
                </option>
              ))}
            </select>
          </label>
        )}
      </Card>
      {error ? (
        <p role="alert">{error}</p>
      ) : !source.entries || !source.saved ? (
        <p>Loading transaction history…</p>
      ) : (
        day && <DrawerForm key={day + currency} {...{ db, uid, day, currency, lines, saved }} />
      )}
      {undated > 0 && (
        <p className="text-sm text-muted-foreground">
          {undated} log entries have no usable date and could not be assigned to a day.
        </p>
      )}
    </main>
  );
}

export function TillClose() {
  const { db, user, currency } = useApp();
  return db && user?.uid ? (
    <TillWorkspace key={user.uid} db={db} uid={user.uid} primary={currency} />
  ) : null;
}
