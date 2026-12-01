import React, { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, expect, it, vi } from "vitest";
import { InstinctConnection } from "./InstinctConnection";

const owner = vi.hoisted(() => ({ uid:"fixture", email:"rafchucollects@gmail.com", emailVerified:true, getIdToken:async()=>"fixture-owner-token" }));
vi.mock("@/contexts/AppContext", () => ({ useApp: () => ({ user: owner }) }));
vi.mock("@/components/ui/ConfirmDialog", () => ({ confirm: async () => true }));

let root, host;
afterEach(() => {
  if (root) act(() => root.unmount());
  host?.remove();
  vi.unstubAllGlobals();
});

it("shows the setup token on explicit request, hides it on Done, and supports revocation", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT",true);
  const settings={active:false,issued:false,revision:0,openapi:"https://service.test/openapi.json",mcp:"https://service.test/mcp"};
  const requests=[];
  vi.stubGlobal("fetch", async (url, opts) => {
    const action=url.split("/").pop();
    expect(opts.cache).toBe("no-store");
    expect(opts.headers.Authorization).toBe("Bearer fixture-owner-token");
    requests.push(action);
    if(action==="issue") Object.assign(settings,{active:true,issued:true,revision:1});
    if(action==="revoke") Object.assign(settings,{active:false,revision:2});
    return {ok:true,json:async()=>({...settings,...(action==="issue"?{token:"synthetic-one-time-value"}:{})})};
  });
  host=document.createElement("div");document.body.append(host);root=createRoot(host);
  await act(async()=>root.render(<InstinctConnection/>));
  const click=async text=>{const el=[...host.querySelectorAll("button")].find(b=>b.textContent===text);expect(el).toBeTruthy();await act(async()=>el.click());};
  expect(requests).toEqual(["status"]);
  await click("Create connection token");
  expect([...host.querySelectorAll('input')].at(-1).value).toBe("synthetic-one-time-value");
  await click("Done");
  expect(host.querySelector("input")).toBeNull();
  await click("Revoke access");
  expect(host.textContent).toContain("Access revoked");
  expect(requests).toEqual(["status","issue","revoke"]);
});
