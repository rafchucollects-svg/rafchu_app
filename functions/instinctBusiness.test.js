"use strict";
const {test}=require("node:test");
const assert=require("node:assert/strict");
const {validateGrant,operation,resourcePath,objectPath,receiptWrite,receiptPath,sha,AGENT_UID,businessHandler}=require("./instinctBusiness");
const credential="raf_ins_"+"a".repeat(43);
const grant={active:true,ownerUid:"owner-42",agentUid:AGENT_UID,workspaces:["rafchu","iida"],tokenSha256:sha(credential),internalPassword:"synthetic"};
const version="2026-12-01T22:00:00.123456Z";
test("grant always checks actor, secret, revocation and explicit workspace",()=>{
  assert.doesNotThrow(()=>validateGrant(credential,grant,"iida"));
  for(const g of [{...grant,active:false},{...grant,workspaces:["rafchu"]},{...grant,agentUid:"somebody-else"}])
    assert.throws(()=>validateGrant(credential,g,"iida"));
  assert.throws(()=>validateGrant(credential+"x",grant,"rafchu"));
});
test("business and storage resources use fixed owner/workspace paths and protect access settings",()=>{
  assert.equal(resourcePath("rafchu","U","inventory"),"collections/U");
  assert.equal(resourcePath("iida","U","expenses","E1"),"iida_workspaces/U/expenses/U/entries/E1");
  assert.equal(objectPath("iida","U","taxReceipts","bill/file.jpg"),"iida_workspaces/U/tax_receipts/U/bill/file.jpg");
  for(const id of ["../private","..","__bad__","some/other"]){assert.throws(()=>resourcePath("rafchu","U","expenses",id));}
  assert.throws(()=>resourcePath("iida","U","admins","U"));
  assert.equal(resourcePath("iida","U","wishlist"),"iida_workspaces/U/collector_wishlists/U");
  for(const field of ["shareEnabled","isAdmin","vendorAccess","publicSettings","role"]){
    assert.throws(()=>operation("rafchu","U",{op:"patch",resource:"inventory",version,fields:{[field]:{booleanValue:true}}}));
  }
});
test("updates and deletes require exact Firestore versions; creates and audit are create-only",()=>{
  const row={op:"patch",resource:"expenses",id:"entry",fields:{amount:{doubleValue:3.14}},version};
  const patch=operation("iida","U",row);
  assert.deepEqual(patch.currentDocument,{updateTime:version});assert.deepEqual(patch.updateMask.fieldPaths,["amount"]);
  assert.throws(()=>operation("iida","U",{...row,version:undefined}));
  const receipt=receiptWrite(receiptPath("iida","fixture-001"),"iida",sha("fixture"),[row]);
  assert.deepEqual(receipt.currentDocument,{exists:false});assert.equal(receipt.update.fields.actor.stringValue,"instinct");
});
test("authenticated commits use agent ID token, append one receipt and replay safely",async()=>{
  let original,commits=0;
  const fetchImpl=async(url,o)=>{
    url=String(url);
    if(url.includes("accounts:signInWithPassword"))return Response.json({localId:AGENT_UID,idToken:"synthetic-id-token"});
    assert.equal(o.headers.Authorization,"Bearer synthetic-id-token");
    if(o.method==="POST"){commits++;const sent=JSON.parse(o.body);assert.equal(sent.writes.length,2);
      assert.match(sent.writes[0].update.name,/iida_workspaces\/owner-42\/expenses\/owner-42\/entries\/E1$/);
      original=sent.writes[1].update;return Response.json({});}
    return original?Response.json(original):new Response("",{status:404});
  };
  const handler=businessHandler({grantProvider:async()=>grant,fetchImpl,log:()=>{}});
  const payload={operations:[{op:"create",resource:"expenses",id:"E1",fields:{amount:{integerValue:"700"}}}]};
  const call=async(body)=>{
    const req={method:"POST",path:"/v1/iida/commit",body,is:()=>true,get:name=>name==="authorization"?"Bearer "+credential:"fixture-001"};
    const res={statusCode:200,set(){},status(s){this.statusCode=s;return this;},json(v){this.value=v;return this;}};
    await handler(req,res);return res;
  };
  assert.equal((await call(payload)).value.replayed,false);
  assert.equal((await call(payload)).value.replayed,true);
  assert.equal((await call({operations:[{...payload.operations[0],id:"E2"}]})).statusCode,409);
  assert.equal(commits,1);
});
const {buildDeal,encode,decode}=require("./instinctDeals");
const inventoryDoc=items=>({updateTime:version,fields:{currency:{stringValue:"EUR"},items:encode(items)}});
test("sale uses native checkout allocation, full history, publication-safe projection and remaining quantities",()=>{
  const existing={entryId:"copy-A",name:"One card",quantity:2,buyPrice:1.75,overridePrice:4,overridePriceCurrency:"EUR"};
  const doc=inventoryDoc([existing,{entryId:"copy-B",name:"Other card",quantity:1}]);
  doc.fields.items.arrayValue.values[0].mapValue.fields.sourceTime={timestampValue:version};
  const body={kind:"sale",version,currency:"EUR",lines:[{entryId:"copy-A",unitPrice:"3.50",quantity:1}]};
  const rows=buildDeal({body,uid:"owner",doc,id:"instinct-12345",now:1750000000000});
  assert.deepEqual(rows.map(r=>r.resource),["inventory","transactions","vendorSales"]);
  assert.deepEqual(rows[0].fields.items.arrayValue.values[0].mapValue.fields.sourceTime,{timestampValue:version});
  assert.deepEqual(decode(rows[0].fields.items).map(r=>[r.entryId,r.quantity]),[["copy-A",1],["copy-B",1]]);
  assert.equal(decode(rows[1].fields.totalValue),3.5);
  assert.equal(decode(rows[2].fields.userId),"owner");
  assert.throws(()=>buildDeal({body:{...body,lines:[{...body.lines[0],quantity:3}]},uid:"owner",doc,id:"test"}));
  assert.throws(()=>buildDeal({body:{...body,version:"old"},uid:"owner",doc,id:"test"}));
  assert.throws(()=>buildDeal({body,uid:"owner",doc:inventoryDoc([{...existing,excludeFromSale:true}]),id:"test"}));
});
test("buy and trade use native per-copy acquisition costs and keep unrelated stock intact",()=>{
  const incoming=[{item:{name:"Incoming",entryId:"reviewed-card",quantity:2},market:7,offer:3}];
  const base={kind:"buy",version:"new",currency:"EUR",incoming,agreedTotal:"6.50"};
  const purchase=buildDeal({body:base,uid:"owner",doc:null,id:"instinct-purchase",now:1750000000000});
  const received=decode(purchase[0].fields.items);assert.equal(received.length,2);
  assert.equal(received.reduce((n,r)=>n+r.buyPrice,0),6.5);assert.equal(purchase[0].op,"create");
  const doc=inventoryDoc([{entryId:"existing",name:"Owned",quantity:2,overridePrice:10},{entryId:"U",name:"Leave alone",quantity:1}]);
  const trade=buildDeal({body:{...base,kind:"trade",version,agreedTotal:"",outgoing:[{entryId:"existing",quantity:1,unitAmount:6}]},uid:"owner",doc,id:"trade"});
  assert.equal(decode(trade[0].fields.items).find(r=>r.entryId==="existing").quantity,1);
  assert.ok(decode(trade[0].fields.items).some(r=>r.entryId==="U"));
  assert.equal(decode(trade[1].fields.type),"trade");
  assert.throws(()=>buildDeal({body:{...base,kind:"trade",version,outgoing:[{entryId:"existing",quantity:3,unitAmount:6}]},uid:"owner",doc,id:"bad"}));
});
test("ordinary document commits cannot forge a sale receipt or upload invalid stock quantities",()=>{
  assert.throws(()=>operation("iida","U",{op:"create",resource:"transactions",id:"s",fields:{type:{stringValue:"sale"}}}));
  assert.throws(()=>operation("rafchu","U",{op:"patch",resource:"inventory",version,fields:{items:encode([{entryId:"A",quantity:0}])}}));
  assert.throws(()=>operation("rafchu","U",{op:"patch",resource:"inventory",version,fields:{items:encode([{entryId:"A"},{entryId:"A"}])}}));
});
test("remote MCP uses the same explicit workspaces and exactly-once business writes",async()=>{
  let original,commits=0;
  const fetchImpl=async(url,o)=>{
    url=String(url);
    if(url.includes("accounts:signInWithPassword"))return Response.json({localId:AGENT_UID,idToken:"verified"});
    assert.equal(o.headers.Authorization,"Bearer verified");
    if(o.method==="POST"){commits++;const sent=JSON.parse(o.body);assert.match(sent.writes[0].update.name,/iida_workspaces\/owner-42\/expenses\/owner-42\/entries\/E1$/);
      original=sent.writes.at(-1).update;return Response.json({});}
    return original?Response.json(original):new Response("",{status:404});
  };
  const handler=businessHandler({grantProvider:async()=>grant,fetchImpl,log:()=>{}});
  const call=async(method,params,id=1)=>{
    const headers={authorization:"Bearer "+credential,accept:"application/json, text/event-stream"};
    const req={method:"POST",path:"/mcp",body:{jsonrpc:"2.0",...(id!==null?{id}:{}),method,params},is:m=>m==="application/json",get:n=>headers[n.toLowerCase()]};
    const res={statusCode:200,set(){return this;},status(v){this.statusCode=v;return this;},json(value){this.value=value;},end(){}};
    await handler(req,res);return res;
  };
  assert.equal((await call("initialize",{protocolVersion:"2025-11-25"})).value.result.serverInfo.name,"rafchu-instinct");
  assert.equal((await call("notifications/initialized",{},null)).statusCode,202);
  assert.ok((await call("tools/list",{})).value.result.tools.some(t=>t.name==="postCounterDeal"));
  const payload={name:"commitBusinessChanges",arguments:{workspace:"iida",idempotencyKey:"mcp-fixture-001",body:{operations:[{op:"create",resource:"expenses",id:"E1",fields:{amount:{integerValue:"700"}}}]}}};
  assert.equal((await call("tools/call",payload)).value.result.structuredContent.replayed,false);
  assert.equal((await call("tools/call",payload)).value.result.structuredContent.replayed,true);
  assert.equal(commits,1);
});
test("file uploads are workspace-bound and reserve a generation before writing; successful retries do not upload again",async()=>{
  const receipts=new Map();let file=null,uploads=0;
  const fetchImpl=async(url,o)=>{
    url=String(url);
    if(url.includes("accounts:signInWithPassword"))return Response.json({localId:AGENT_UID,idToken:"verified"});
    if(url.includes("firestore.googleapis.com")){
      if(url.endsWith(":commit")){const [w]=JSON.parse(o.body).writes;receipts.set(w.update.name,w.update);return Response.json({});}
      const saved=receipts.get(url.split("/v1/")[1]);return saved?Response.json(saved):new Response("",{status:404});
    }
    assert.equal(o.headers.Authorization,"Firebase verified");
    assert.ok(decodeURIComponent(url).includes("iida_workspaces/owner-42/expense_receipts/owner-42/sample.png"));
    if(o.method==="POST"){uploads++;assert.match(url,/ifGenerationMatch=0/);file={generation:"1"};return Response.json(file);}
    return file?Response.json(file):new Response("",{status:404});
  };
  const handler=businessHandler({grantProvider:async()=>grant,fetchImpl,log:()=>{}});
  const put=async key=>{
    const req={method:"PUT",path:"/v1/iida/file",query:{category:"expenseReceipts",file:"sample.png",generation:"new"},rawBody:Buffer.from("synthetic image"),get:n=>({authorization:"Bearer "+credential,"idempotency-key":key,"content-type":"image/png"}[n.toLowerCase()])};
    const res={statusCode:200,set(){},status(s){this.statusCode=s;return this;},json(v){this.value=v;}};
    await handler(req,res);return res;
  };
  assert.equal((await put("file-example")).value.replayed,false);
  assert.equal((await put("file-example")).value.replayed,true);
  assert.equal((await put("different-file-key")).statusCode,409);
  assert.equal(uploads,1);
});
test("managed values and timestamp transforms preserve inventory and receipt schema",()=>{
  for(const name of ["items","quantity","type","vendorId","source","shareEnabled"])
    assert.throws(()=>operation("rafchu","U",{op:"patch",resource:"inventory",version,fields:{},serverTimestamps:[name]}));
  for(const name of ["type","amount","items","actor"])
    assert.throws(()=>operation("rafchu","U",{op:"patch",resource:"expenses",id:"e",version,fields:{},serverTimestamps:[name]}));
  assert.throws(()=>operation("iida","U",{op:"create",resource:"transactions",id:"s",fields:{notes:{stringValue:"untyped"}}}));
  assert.throws(()=>operation("iida","U",{op:"patch",resource:"transactions",id:"s",version,fields:{type:{stringValue:"sale"}}}));
  assert.throws(()=>operation("iida","U",{op:"patch",resource:"inventory",version,fields:{currency:{integerValue:"9"}}}));
  const good=operation("iida","U",{op:"create",resource:"reconciliationSources",id:"s",fields:{id:{stringValue:"s"}},serverTimestamps:["importedAt"]});
  assert.equal(good.updateTransforms[0].fieldPath,"importedAt");
});
test("largest supported PDF fits one MCP HTTPS response without duplicating base64",async()=>{
  const length=20*1024*1024-1;
  const fetchImpl=async(url,o)=>{
    url=String(url);
    if(url.includes("accounts:signInWithPassword"))return Response.json({localId:AGENT_UID,idToken:"verified"});
    assert.equal(o.headers.Authorization,"Firebase verified");
    return new Response(Buffer.alloc(length,0x77),{headers:{"content-type":"application/pdf"}});
  };
  const handler=businessHandler({grantProvider:async()=>grant,fetchImpl,log:()=>{}});
  const headers={authorization:"Bearer "+credential,accept:"application/json, text/event-stream"};
  const req={method:"POST",path:"/mcp",body:{jsonrpc:"2.0",id:2,method:"tools/call",params:{name:"readBusinessFile",arguments:{workspace:"iida",category:"billPdfs",file:"fixture.pdf"}}},is:m=>m==="application/json",get:n=>headers[n.toLowerCase()]};
  const res={statusCode:200,set(){return this;},status(v){this.statusCode=v;return this;},json(v){this.value=v;}};
  await handler(req,res);
  assert.equal(res.value.result.structuredContent.base64.length,4*Math.ceil(length/3));
  assert.ok(res.value.result.content[0].text.length<120);
  assert.ok(Buffer.byteLength(JSON.stringify(res.value))<32*1024*1024);
});
