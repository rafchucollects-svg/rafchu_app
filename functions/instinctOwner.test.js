const { test } = require("node:test");
const assert = require("node:assert/strict");
const { ownerConnectionHandler } = require("./instinctOwner");
const { validateGrant, AGENT_UID, GRANT } = require("./instinctBusiness");

function fixture() {
  const grant = { active: false, agentUid: AGENT_UID, ownerUid: "owner", workspaces: ["rafchu","iida"], internalPassword: "internal-fixture" };
  const events = [];
  const ref = { get: async () => ({ data: () => ({ ...grant }) }), collection: () => ({ doc: id => id }) };
  const db = { doc: path => { assert.equal(path, GRANT); return ref; }, runTransaction: async fn => fn({
    get: () => ref.get(), update: (_, data) => Object.assign(grant, data), create: (_, data) => events.push(data),
  }) };
  const handler = ownerConnectionHandler({
    firestore: () => db,
    auth: () => ({ verifyIdToken: async (id, checkRevoked) => {
      assert.equal(checkRevoked, true);
      if (id === "expired") throw Error("expired fixture");
      return { uid: id, email: "rafchucollects@gmail.com", email_verified: true };
    } }),
  });
  async function call(action, revision, id="owner", origin="https://rafchu-tcg-app.web.app") {
    const res = { code: 200, headers: {}, status(code) { this.code=code;return this; }, set(k,v) {this.headers[k]=v;}, json(v) {this.value=v;return this;}, end() {return this;} };
    await handler({ path: "/owner/"+action, method: action==="status"?"GET":"POST", body:{revision},
      get:k=>({Authorization:"Bearer "+id,Origin:origin})[k] },res);
    return res;
  }
  return {grant, events, call};
}

test("only the verified owner can issue, see once, rotate and revoke Instinct access", async()=>{
  const {grant,events,call}=fixture();
  assert.equal((await call("issue",0,"someone-else")).code,403);
  assert.equal((await call("issue",0,AGENT_UID)).code,403);
  assert.equal((await call("issue",0,"expired")).code,401);
  assert.equal((await call("issue",0,"owner","https://unrelated.example")).code,403);
  const created=await call("issue",0);
  assert.equal(created.code,200);assert.equal(created.headers["Cache-Control"],"private, no-store");
  for(const scope of ["rafchu","iida"]) validateGrant(created.value.token, grant, scope);
  assert.ok(!JSON.stringify(grant).includes(created.value.token));
  const view=(await call("status")).value;
  assert.equal(view.issued,true);
  for(const key of ["internalPassword","token","tokenSha256"]) assert.ok(!(key in view));
  assert.equal((await call("issue",0)).code,409);
  const replacement=await call("issue",1);
  assert.notEqual(created.value.token,replacement.value.token);
  assert.throws(()=>validateGrant(created.value.token,grant,"iida"));
  assert.equal((await call("revoke",2)).value.active,false);
  assert.throws(()=>validateGrant(replacement.value.token,grant,"rafchu"));
  assert.equal(grant.internalPassword,"internal-fixture");
  assert.deepEqual(events.map(x=>x.action),["issue","issue","revoke"]);
});
