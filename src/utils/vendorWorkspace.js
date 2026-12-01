// A full page navigation selects a workspace. Pending browser operations stay bound to the page that started them.
const iidaBase = "/w/iida";
const iidaPage = /^\/w\/iida(?:\/|$)/.test(globalThis.location?.pathname || "");

export function isIidaWorkspace() {
  return iidaPage;
}

export function canManageIida(user) {
  return user?.emailVerified === true && user.email?.toLowerCase() === "rafchucollects@gmail.com";
}

export function workspacePath(path) {
  return (iidaPage ? iidaBase : "") + path;
}

export function workspaceStorageKey(key) {
  return iidaPage ? "iida:" + key : key;
}

export function workspaceOfferLink(origin, id, uid) {
  const url = new URL(workspacePath("/trade-offer"), origin);
  url.searchParams.set("id", id);
  if (iidaPage) url.searchParams.set("owner", uid);
  return url.href;
}

export function workspaceFilePath(path, uid) {
  if (!iidaPage) return path;
  const prefix = "iida_workspaces/" + uid + "/";
  const relative = path.startsWith(prefix) ? path.slice(prefix.length) : path;
  const [kind, owner] = relative.split("/");
  if (!uid || owner !== uid || !["manual-cards", "card-images", "card_scans", "tax_receipts", "expense_receipts", "bill_of_sale"].includes(kind))
    throw new Error("Choose a file belonging to this inventory workspace.");
  return prefix + relative;
}
