import { isIidaWorkspace } from "./vendorWorkspace";

export function localRegisterOrigin() {
  return isIidaWorkspace() ? "http://127.0.0.1:8776" : "http://127.0.0.1:8775";
}

export function sharedRegisterOrigin(value) {
  const text = value.trim();
  if (!/^https:\/\/[^/\\?#\s@]+\/?$/i.test(text))
    throw new Error("Enter the HTTPS address of your register, including only its host and optional port.");
  const url = new URL(text);
  if (!url.hostname || url.username || url.password)
    throw new Error("Use a register address without login details.");
  return url.origin;
}

function addressKey(uid, iida = isIidaWorkspace()) {
  return (iida ? "iida:" : "") + "rafchu:shop-register:" + uid;
}

export function readRegisterOrigin(uid) {
  if (!uid) return "";
  try {
    const saved = localStorage.getItem(addressKey(uid));
    return saved ? sharedRegisterOrigin(saved) : "";
  } catch {
    return "";
  }
}

export function saveRegisterOrigin(uid, origin) {
  const key = addressKey(uid);
  if (!origin) {
    localStorage.removeItem(key);
    return;
  }
  const register = sharedRegisterOrigin(origin);
  if (localStorage.getItem(addressKey(uid, !isIidaWorkspace())) === register)
    throw new Error("This address is already assigned to the other inventory. Enter this workspace’s own register address.");
  localStorage.setItem(key, register);
}
