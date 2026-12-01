import { Button } from "./ui/button";
import { formatCurrency } from "../utils/cardHelpers";

function amounts(values, currency) {
  const groups = new Map();
  for (const value of values) groups.set(value, (groups.get(value) || 0) + 1);
  return [...groups].map(([value, count]) => `${count} × ${formatCurrency(value, currency)}`).join(" + ");
}

export function CounterDealReview({ review, busy, onEdit, onPost }) {
  const deal = review.transaction;
  const money = (value) => formatCurrency(value, deal.currency);
  return (
    <div className="fixed inset-0 z-[60] flex items-center justify-center bg-black/55 p-3">
      <section
        role="dialog"
        aria-modal="true"
        aria-labelledby="counter-review-title"
        className="max-h-[90vh] w-full max-w-xl overflow-auto rounded-2xl bg-white p-5 text-slate-900 shadow-xl"
      >
        <h2 id="counter-review-title" className="text-xl font-bold">
          {deal.type === "buy" ? "Review purchase" : "Review trade"}
        </h2>
        <p className="mt-1 text-sm">
          Suggested offer {money(deal.suggestedTotal)} · Agreed acquisition {money(deal.totalValue)}
        </p>
        {deal.originalCurrency !== deal.currency && (
          <p className="text-sm">
            Agreed in {deal.originalCurrency} · {formatCurrency(deal.originalTotal, deal.originalCurrency)}
          </p>
        )}
        <h3 className="mt-4 font-semibold">Cards received</h3>
        <ul className="divide-y">
          {deal.itemsIn.map((line, i) => (
            <li className="flex flex-wrap justify-between gap-2 py-2 text-sm" key={i}>
              <span>
                {line.name} · {line.set} {line.number} · {line.condition}
              </span>
              <strong>{amounts(line.copyCosts, deal.currency)}</strong>
            </li>
          ))}
        </ul>
        {deal.type === "trade" && (
          <>
            <h3 className="mt-4 font-semibold">
              Stock given · {money(deal.itemsOut.reduce((total, item) => total + item.totalPrice, 0))}
            </h3>
            <ul className="divide-y">
              {deal.itemsOut.map((line) => (
                <li
                  className="flex flex-wrap justify-between gap-2 py-2 text-sm"
                  key={line.inventoryEntryId}
                >
                  <span>
                    {line.name} · {line.inventoryEntryId}
                  </span>
                  <strong>{amounts(line.copyValues, deal.currency)}</strong>
                </li>
              ))}
            </ul>
            <p className="mt-3 font-semibold">
              {deal.cashOriginalAmount
                ? `Cash ${deal.cashDirection === "out" ? "paid" : "received"} · ${formatCurrency(deal.cashOriginalAmount, deal.cashOriginalCurrency)}`
                : "Even trade · no cash"}
            </p>
          </>
        )}
        {review.attempted && (
          <p role="status" className="mt-3 text-sm">
            Checking or retrying uses the original receipt reference.
          </p>
        )}
        <div className="mt-5 flex flex-wrap justify-end gap-2">
          <Button variant="outline" disabled={busy} onClick={onEdit}>
            Back to deal
          </Button>
          <Button disabled={busy} onClick={onPost}>
            {busy
              ? "Saving…"
              : review.attempted
                ? "Check or retry receipt"
                : deal.type === "buy"
                  ? "Confirm purchase"
                  : "Confirm trade"}
          </Button>
        </div>
      </section>
    </div>
  );
}
