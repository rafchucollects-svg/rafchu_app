import { useState } from "react";
import { useApp } from "@/contexts/AppContext";
import {
  sharedRegisterOrigin,
  readRegisterOrigin,
  saveRegisterOrigin,
  localRegisterOrigin,
} from "@/utils/registerAddress";
import { canManageIida, isIidaWorkspace } from "@/utils/vendorWorkspace";
import { Link } from "react-router-dom";
import { Download, ExternalLink, PackageOpen } from "lucide-react";
import { Card, CardContent } from "@/components/ui/card";

export function ShopRegister() {
  const { user } = useApp();
  return user ? <RegisterLinks key={user.uid} uid={user.uid} canConfigureInstinct={canManageIida(user)} /> : null;
}

function RegisterLinks({ uid, canConfigureInstinct }) {
  const [origin, setOrigin] = useState(() => readRegisterOrigin(uid));
  const [input, setInput] = useState(origin);
  const [message, setMessage] = useState("");
  const iida = isIidaWorkspace();
  const address = origin || localRegisterOrigin();
  function save(value) {
    let next;
    try {
      next = value.trim() ? sharedRegisterOrigin(value) : "";
      saveRegisterOrigin(uid, next);
    } catch (error) {
      setMessage(error.message || "This browser could not save the register address.");
      return;
    }
    setOrigin(next);
    setInput(next);
    setMessage(
      next ? "Shared register saved on this device." : "This device now opens the local register.",
    );
  }
  return (
    <main className="mx-auto max-w-3xl space-y-5 p-4 md:p-6">
      <header>
        <h1 className="text-2xl font-bold">{iida ? "Iida’s shop register" : "Shop register"}</h1>
        <p className="mt-2 text-muted-foreground">
          Run {iida ? "Iida’s" : "Rafchu’s"} shop counter locally or on your own shared server. Each register keeps its own stock,
          tills, receipts and staff logins.
        </p>
      </header>
      {canConfigureInstinct && <Link className="inline-flex min-h-11 items-center font-semibold text-primary underline" to="/vendor/instinct">Configure Instinct for Rafchu and Iida</Link>}
      <Card>
        <CardContent className="space-y-4 p-5">
          <h2 className="text-lg font-semibold">Open your register</h2>
          {!origin && (
            <p className="text-sm">
              Download and extract the register on your Mac, then open{" "}
              <strong>{iida ? "Start Iida Register.command" : "Start Rafchu Register.command"}</strong>. {iida ? "Use the same Rafchu Register owner login." : "Create your owner login the first time."} Keep
              the launcher open during the shift.
            </p>
          )}
          <div className="flex flex-wrap gap-3">
            <a
              className="inline-flex items-center gap-2 rounded-md bg-primary px-4 py-2 text-primary-foreground"
              href={address + "/"}
              target="_blank"
              rel="noreferrer"
            >
              <ExternalLink size={16} /> {origin ? "Open shared register" : "Open on this computer"}
            </a>
            <a
              className="inline-flex items-center gap-2 rounded-md border px-4 py-2"
              href="/rafchu-register.zip"
              download
            >
              <Download size={16} /> Download register
            </a>
          </div>
          <details className="rounded-md border p-3">
            <summary className="cursor-pointer font-semibold">Shared register address</summary>
            <form
              className="mt-3 space-y-3"
              onSubmit={(event) => {
                event.preventDefault();
                save(input);
              }}
            >
              <label className="block text-sm">
                HTTPS address
                <input
                  type="url"
                  value={input}
                  onChange={(event) => setInput(event.target.value)}
                  placeholder="https://register.example.com"
                  className="mt-1 block w-full rounded border p-2"
                />
              </label>
              <p className="text-sm text-muted-foreground">
                Use the address configured by your register owner. This choice is saved for your account on
                this device.
              </p>
              <div className="flex flex-wrap gap-3">
                <button type="submit" className="rounded-md border px-3 py-2">
                  Save address
                </button>
                {origin && (
                  <button type="button" onClick={() => save("")} className="underline">
                    Use local register
                  </button>
                )}
              </div>
              {message && (
                <p role="status" className="text-sm">
                  {message}
                </p>
              )}
            </form>
          </details>
          {origin && (
            <a
              className="inline-block text-sm text-primary underline"
              href={origin + "/sell-trade"}
              target="_blank"
              rel="noreferrer"
            >
              Open customer sell or trade form
            </a>
          )}
        </CardContent>
      </Card>
      <Card>
        <CardContent className="space-y-3 p-5">
          <h2 className="text-lg font-semibold">Stock transfer</h2>
          <p className="text-sm">
            Copy the ID from <strong>Receive Rafchu stock</strong> in your register. Transfer the copies you
            want to sell there and bring completed sales back into Rafchu.
          </p>
          <Link
            className="inline-flex items-center gap-2 font-semibold text-primary underline"
            to="/vendor/stock-transfer"
          >
            <PackageOpen size={16} /> Open stock transfer
          </Link>
        </CardContent>
      </Card>
      <p className="text-sm text-muted-foreground">
        The register includes sealed products and purchase orders, consignments, store credit, pickups,
        shipping, grading, labels and weekly close. Keep your register backups on this computer or private
        storage.
      </p>
    </main>
  );
}
