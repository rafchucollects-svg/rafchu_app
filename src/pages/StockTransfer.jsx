import { importStockReturn } from "@/utils/registerStockReturn";
import { useEffect, useState } from "react";
import { onSnapshot, orderBy, query } from "firebase/firestore";
import { workspaceCollection as collection } from "@/utils/workspaceFirestore";
import { Link } from "react-router-dom";
import { useApp } from "@/contexts/AppContext";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  dispatchStock,
  importCancellation,
  importReceiveReceipt,
  importRegisterSale,
  newTransferIdentity,
  transferPrices,
} from "@/utils/registerTransfer";
import { isConsignedItem } from "@/utils/consignmentHelpers";

function download(packet) {
  const blob = new Blob([JSON.stringify(packet)], { type: "application/json" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "rafchu-transfer-" + packet.transferId + ".json";
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}
export function StockTransfer() {
  const app = useApp();
  return app.user && <TransferForm key={app.user.uid} {...app} />;
}
function TransferForm({ user, db, collectionItems, currency }) {
  const [target, setTarget] = useState(""),
    [location, setLocation] = useState("");
  const [search, setSearch] = useState(""),
    [selected, setSelected] = useState([]);
  const [history, setHistory] = useState([]),
    [identity, setIdentity] = useState(newTransferIdentity);
  const [notice, setNotice] = useState(""),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  useEffect(
    () =>
      onSnapshot(
        query(collection(db, "collections", user.uid, "registerTransfers"), orderBy("createdAt", "desc")),
        (snap) => setHistory(snap.docs.map((d) => d.data())),
        (e) => setError(e.message),
      ),
    [db, user.uid],
  );
  const matches = collectionItems.filter(
    (i) =>
      !i.excludeFromSale &&
      !isConsignedItem(i) &&
      !i.isSealed &&
      !selected.some((s) => s.item.entryId === i.entryId) &&
      [i.name, i.set, i.number, i.entryId].some((v) =>
        String(v ?? "")
          .toLowerCase()
          .includes(search.trim().toLowerCase()),
      ),
  );
  const dispatch = async () => {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const packet = await dispatchStock(db, user.uid, target.trim(), location, selected, identity);
      setSelected([]);
      setIdentity(newTransferIdentity());
      setNotice(
        "Transfer saved. Open the file in the destination register to receive the copies. You can download it again from transfer history.",
      );
      download(packet);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  };
  const recover = async (file) => {
    if (!file) return;
    setBusy(true);
    setError("");
    setNotice("");
    let added = 0;
    try {
      const receipt = JSON.parse(await file.text());
      if (receipt.format === "rafchu-stock-return-v1") {
        const restored = await importStockReturn(db, user.uid, receipt);
        setNotice(
          restored
            ? "Returned physical copies are back in your inventory."
            : "This return was already recorded.",
        );
      } else if (receipt.format === "rafchu-stock-received-v1") {
        const updated = await importReceiveReceipt(db, user.uid, receipt);
        setNotice(
          updated ? "Received copies matched to their register IDs." : "This receipt was already recorded.",
        );
      } else if (receipt.format === "rafchu-stock-cancel-v1") {
        const restored = await importCancellation(db, user.uid, receipt);
        setNotice(
          restored
            ? "Transfer cancelled. The original stock is back in inventory."
            : "This cancellation was already recorded.",
        );
      } else if (receipt.format === "rafchu-register-sales-v1" && Array.isArray(receipt.sales)) {
        for (const row of receipt.sales) if (await importRegisterSale(db, user.uid, row)) added++;
        setNotice(
          added + " new sale lines recorded. " + (receipt.sales.length - added) + " already recorded.",
        );
      } else
        throw new Error(
          "Choose a return receipt, receiving receipt, sales export or cancellation receipt from the shop register.",
        );
    } catch (e) {
      setError((added ? added + " sale lines recorded. You can retry this file. " : "") + e.message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <main className="mx-auto max-w-3xl space-y-4">
      <Link className="text-sm underline" to="/vendor/shop-register">
        Shop register
      </Link>
      <h1 className="text-3xl font-bold">Transfer stock to the register</h1>
      <p>
        Dispatch moves the selected copies out of your web inventory. Receive the transfer file in your
        register before selling them there. Rafchu keeps the original stock records and their acquisition
        details.
      </p>
      {notice && (
        <p role="status" className="rounded-lg bg-green-50 p-3">
          {notice}
        </p>
      )}
      {error && (
        <p role="alert" className="rounded-lg bg-red-50 p-3">
          {error}
        </p>
      )}
      <fieldset disabled={busy} className="space-y-3 rounded-xl border bg-white p-4">
        <label className="block">
          Destination register ID
          <Input
            value={target}
            placeholder="Copy from your register’s Rafchu transfers screen"
            onChange={(e) => setTarget(e.target.value)}
          />
        </label>
        <label className="block">
          Receiving location
          <Input
            value={location}
            placeholder="Show case or shop shelf"
            onChange={(e) => setLocation(e.target.value)}
          />
        </label>
        <label className="block">
          Find owned singles
          <Input
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Search name, set or inventory ID"
          />
        </label>
        <ul className="max-h-44 divide-y overflow-auto">
          {matches.slice(0, 40).map((i) => (
            <li key={i.entryId} className="flex items-center justify-between gap-2 py-1">
              <span>
                {i.name} <small>{[i.set, i.number, i.condition].filter(Boolean).join(" · ")}</small>
              </span>
              <Button
                size="sm"
                onClick={() => setSelected([...selected, { item: i, values: transferPrices(i, currency) }])}
              >
                Select
              </Button>
            </li>
          ))}
        </ul>
        {selected.length > 0 && (
          <>
            <p className="text-sm">
              Confirm the EUR acquisition cost and ask for each copy. Keep a card here if its cost is still
              unknown. Review linked marketplace listings before dispatch.
            </p>
            {selected.map(({ item, values }, i) => (
              <div key={item.entryId} className="border-t py-2">
                <div className="flex justify-between">
                  <strong>
                    {item.name} × {item.quantity ?? 1}
                  </strong>
                  <button
                    type="button"
                    className="underline"
                    onClick={() => setSelected(selected.filter((_, n) => n !== i))}
                  >
                    Remove
                  </button>
                </div>
                <div className="grid grid-cols-2 gap-3">
                  {[
                    ["cost", "Acquisition cost (€)"],
                    ["ask", "Asking price (€)"],
                  ].map(([key, label]) => (
                    <label key={key} className="text-sm">
                      {label}
                      <Input
                        type="number"
                        step=".01"
                        min="0"
                        value={values[key]}
                        onChange={(e) =>
                          setSelected(
                            selected.map((s, n) =>
                              n === i ? { ...s, values: { ...s.values, [key]: e.target.value } } : s,
                            ),
                          )
                        }
                      />
                    </label>
                  ))}
                </div>
              </div>
            ))}
            <Button onClick={dispatch}>
              Dispatch {selected.reduce((sum, s) => sum + Number(s.item.quantity ?? 1), 0)} copies and
              download
            </Button>
          </>
        )}
      </fieldset>
      <section className="space-y-3 rounded-xl border bg-white p-4">
        <h2 className="text-lg font-semibold">Register receipts</h2>
        <p className="text-sm">
          Receive unsold stock back from the register, confirm transfers, import sold lines into Rafchu’s
          transaction log, or restore a transfer cancelled at its destination. Each receipt can be applied
          once.
        </p>
        <label className="block text-sm">
          Import receipt file{" "}
          <Input
            type="file"
            accept=".json,application/json"
            disabled={busy}
            onChange={(e) => {
              recover(e.target.files[0]);
              e.target.value = "";
            }}
          />
        </label>
      </section>
      <section className="space-y-2 rounded-xl border bg-white p-4">
        <h2 className="text-lg font-semibold">Transfer history</h2>
        {!history.length && <p>No transfers yet.</p>}
        {history.map(({ packet, status }) => (
          <div key={packet.transferId} className="border-t py-2">
            <strong>{packet.location}</strong> · {status} ·{" "}
            {packet.lines.map((l) => l.name + " × " + l.quantity).join(", ")}
            <p className="break-all text-xs">{packet.transferId}</p>
            {status === "dispatched" && (
              <button className="underline" onClick={() => download(packet)}>
                Download transfer again
              </button>
            )}
          </div>
        ))}
      </section>
    </main>
  );
}
