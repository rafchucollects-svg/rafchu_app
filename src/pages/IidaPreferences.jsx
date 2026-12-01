import { useState } from "react";
import { setDoc } from "firebase/firestore";
import { useApp } from "@/contexts/AppContext";
import { workspaceDoc } from "@/utils/workspaceFirestore";
import { SUPPORTED_CURRENCIES } from "@/utils/cardHelpers";
import { Button } from "@/components/ui/button";

export function IidaPreferences() {
  const { db, user, userProfile, currency, secondaryCurrency, marketSource } = useApp();
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  async function save(event) {
    event.preventDefault();
    const values = new FormData(event.currentTarget);
    const primary = values.get("currency");
    const secondary = values.get("secondaryCurrency");
    if (primary === secondary) { setMessage("Choose different primary and secondary currencies."); return; }
    setBusy(true);
    try {
      await setDoc(workspaceDoc(db, "collections", user.uid), {
        currency: primary, secondaryCurrency: secondary || null, marketSource: values.get("marketSource"),
        defaultBuyPct: Number(values.get("defaultBuyPct")), defaultTradePct: Number(values.get("defaultTradePct")),
      }, { merge: true });
      setMessage("Iida’s preferences saved.");
    } catch { setMessage("Could not save Iida’s preferences. Try again."); }
    finally { setBusy(false); }
  }
  const controls = "mt-1 h-11 w-full rounded-lg border bg-background px-3";
  const currencies = SUPPORTED_CURRENCIES.map(c => <option key={c.code} value={c.code}>{c.name} ({c.code})</option>);
  return <section className="max-w-xl space-y-5">
    <h1 className="text-2xl font-bold">Iida’s pricing preferences</h1>
    <form key={[currency, secondaryCurrency, marketSource, userProfile?.defaultBuyPct, userProfile?.defaultTradePct].join(":")} onSubmit={save} className="grid gap-4 rounded-xl border bg-card p-5 sm:grid-cols-2">
      <label>Primary currency<select name="currency" defaultValue={currency} className={controls}>{currencies}</select></label>
      <label>Secondary currency<select name="secondaryCurrency" defaultValue={secondaryCurrency || ""} className={controls}><option value="">None</option>{currencies}</select></label>
      <label>Price source<select name="marketSource" defaultValue={marketSource} className={controls}><option value="cardmarket">Cardmarket</option><option value="tcg">TCGPlayer</option></select></label>
      <div />
      <label>Default buy percentage<input name="defaultBuyPct" defaultValue={userProfile?.defaultBuyPct ?? 70} type="number" min="0" max="100" step="1" required className={controls} /></label>
      <label>Default trade percentage<input name="defaultTradePct" defaultValue={userProfile?.defaultTradePct ?? 90} type="number" min="0" max="100" step="1" required className={controls} /></label>
      <Button type="submit" disabled={busy}>Save preferences</Button><p role="status">{message}</p>
    </form>
  </section>;
}
