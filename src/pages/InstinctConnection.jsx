import { useCallback, useEffect, useState } from "react";
import { getApp } from "firebase/app";
import { Copy, KeyRound } from "lucide-react";
import { useApp } from "@/contexts/AppContext";
import { canManageIida } from "@/utils/vendorWorkspace";
import { confirm } from "@/components/ui/ConfirmDialog";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";

const project = "rafchu-tcg-app";
const publicUrl = "https://us-central1-" + project + ".cloudfunctions.net/instinctBusiness";

async function ownerRequest(user, action, revision, signal) {
  const local = import.meta.env.VITE_USE_EMULATORS === "true";
  const base = local ? "http://localhost:5001/" + getApp().options.projectId + "/us-central1/instinctBusiness" : publicUrl;
  const headers = { Authorization: "Bearer " + await user.getIdToken() };
  const mutation = action !== "status";
  if (mutation) headers["Content-Type"] = "application/json";
  const response = await fetch(base + "/owner/" + action, {
    method: mutation ? "POST" : "GET",
    headers, signal, cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer",
    ...(mutation ? { body: JSON.stringify({ revision }) } : {}),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || "Could not update the Instinct connection.");
  return result;
}

export function InstinctConnection() {
  const { user } = useApp();
  if (!canManageIida(user)) return <main className="p-6">Sign in with the Rafchu owner account to configure Instinct.</main>;
  return <ConnectionForm key={user.uid} user={user} />;
}

function ConnectionForm({ user }) {
  const [settings, setSettings] = useState(null);
  const [secret, setSecret] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const load = useCallback(async (signal) => {
    setError("");
    try { setSettings(await ownerRequest(user, "status", undefined, signal)); }
    catch (e) { if (!signal?.aborted) setError(e.message); }
  }, [user]);
  useEffect(() => {
    const controller = new AbortController();
    load(controller.signal);
    return () => controller.abort();
  }, [load]);

  async function change(action) {
    if (busy || !settings) return;
    if (action === "revoke" || (settings.issued && settings.active)) {
      const revoke = action === "revoke";
      const proceed = await confirm(
        revoke ? "End Instinct’s access to both inventories?" : "The current token will stop working. Give the replacement to your Instinct.",
        { title: revoke ? "Revoke Instinct access" : "Replace connection token", confirmText: revoke ? "Revoke access" : "Replace token" },
      );
      if (!proceed) return;
    }
    setBusy(true); setError(""); setMessage(""); setSecret("");
    try {
      const { token, ...result } = await ownerRequest(user, action, settings.revision);
      setSettings(result);
      if (token) setSecret(token);
      else setMessage("Access revoked for Rafchu and Iida.");
    } catch (e) { setError(e.message); }
    finally { setBusy(false); }
  }

  async function copySetup() {
    try {
      await navigator.clipboard.writeText("MCP URL: " + settings.mcp + "\nOpenAPI URL: " + settings.openapi + "\nAuthentication: Bearer\nToken: " + secret);
      setMessage("Connection details copied.");
    } catch { setError("Select and copy the URL and token below."); }
  }

  return <main className="mx-auto max-w-2xl space-y-5 p-4 md:p-6">
    <header><h1 className="text-2xl font-bold">Instinct connection</h1>
      <p className="mt-2 text-muted-foreground">Manage Instinct’s business write access to your Rafchu and Iida inventories.</p>
    </header>
    <Card><CardContent className="space-y-4 p-5">
      <h2 className="flex items-center gap-2 text-lg font-semibold"><KeyRound size={18} /> Connection settings</h2>
      {!settings && !error && <p role="status">Loading connection…</p>}
      {settings && <>
        <p>{settings.issued && settings.active ? "A connection token is active." : settings.issued ? "Access is revoked." : "Create a token to give to your Instinct."}</p>
        <div className="flex flex-wrap gap-2">
          <Button disabled={busy} onClick={() => change("issue")}>{settings.issued && settings.active ? "Replace token" : "Create connection token"}</Button>
          {settings.issued && settings.active && <Button variant="outline" disabled={busy} onClick={() => change("revoke")}>Revoke access</Button>}
        </div>
        {secret && <section className="space-y-3 rounded-lg border p-4" aria-label="Instinct setup details">
          <p>Copy these details to your Instinct. The token is shown once.</p>
          <label className="block text-sm font-medium">MCP server URL<input className="mt-1 w-full rounded border p-2" readOnly value={settings.mcp} /></label>
          <label className="block text-sm font-medium">OpenAPI URL<input className="mt-1 w-full rounded border p-2" readOnly value={settings.openapi} /></label>
          <label className="block text-sm font-medium">Bearer token<input className="mt-1 w-full rounded border p-2 font-mono" autoComplete="off" spellCheck={false} readOnly value={secret} /></label>
          <div className="flex flex-wrap gap-2"><Button onClick={copySetup}><Copy size={16}/> Copy connection details</Button>
            <Button variant="outline" onClick={()=>{setSecret("");setMessage("Token hidden.");}}>Done</Button></div>
        </section>}
      </>}
      {error && <div role="alert" className="space-y-2"><p>{error}</p><Button variant="outline" disabled={busy} onClick={() => load()}>Refresh status</Button></div>}
      {message && <p role="status">{message}</p>}
    </CardContent></Card>
  </main>;
}
