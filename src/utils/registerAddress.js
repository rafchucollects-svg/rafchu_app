export const LOCAL_REGISTER = "http://127.0.0.1:8775";

export function sharedRegisterOrigin(value) {
  const text = value.trim();
  if (!/^https:\/\/[^/\\?#\s@]+\/?$/i.test(text))
    throw new Error("Enter the HTTPS address of your register, including only its host and optional port.");
  const url = new URL(text);
  if (!url.hostname || url.username || url.password)
    throw new Error("Use a register address without login details.");
  return url.origin;
}

export function readRegisterOrigin(uid) {
  if (!uid) return "";
  try {
    const saved = localStorage.getItem("rafchu:shop-register:" + uid);
    return saved ? sharedRegisterOrigin(saved) : "";
  } catch {
    return "";
  }
}

export function saveRegisterOrigin(uid, origin) {
  const key = "rafchu:shop-register:" + uid;
  if (origin) localStorage.setItem(key, sharedRegisterOrigin(origin));
  else localStorage.removeItem(key);
}
