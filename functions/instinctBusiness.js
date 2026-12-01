"use strict";

// Business reads and commits use a dedicated Firebase user and are evaluated by Security Rules.
// Only the private connection settings are read with the function's service identity.
const crypto = require("node:crypto");

const PROJECT = "rafchu-tcg-app";
const AGENT_UID = "rafchu-agent-instinct-v1";
const BUCKET = PROJECT + ".firebasestorage.app";
const BASE = "https://us-central1-" + PROJECT + ".cloudfunctions.net/instinctBusiness";
const DOCUMENTS = "projects/" + PROJECT + "/databases/(default)/documents";
const FIRESTORE = "https://firestore.googleapis.com/v1/" + DOCUMENTS;
const GRANT = "rafchu_agent_grants/instinct";
const WORKSPACES = ["rafchu", "iida"];
const RESOURCES = {
  inventory: ["collections"], pendingDeals: ["pendingDeals"], expensePreferences: ["expense_preferences"],
  taxConfig: ["tax_config"], collectorInventory: ["collector_collections"], wishlist: ["collector_wishlists"],
  transactions: ["transactions","entries"], reconciliationSources: ["reconciliation_sources","entries"],
  reconciliations: ["reconciliations","entries"], reconciliationClaims: ["reconciliation_claims","entries"],
  reconciliationDrafts: ["reconciliation_drafts","entries"], snapshots: ["inventory_snapshots","snapshots"],
  expenses: ["expenses","entries"], shows: ["expense_shows","entries"], payouts: ["expense_payouts","entries"],
  recurringExpenses: ["expense_recurring","entries"], purchases: ["tax_purchases","entries"],
  shareholder: ["tax_shareholder","entries"], bankTransactions: ["bank_transactions","entries"],
  billsOfSale: ["bill_of_sale","entries"], otherRevenue: ["other_revenue","entries"],
  consignors: ["consignors","entries"], consignmentPayouts: ["consignor_payouts","entries"],
  lossCarry: ["tax_loss_carry","years"], mileage: ["tax_mileage","trips"], benefits: ["tax_benefits","entries"],
  stockControl: ["collections","stockControl"], tillCloses: ["collections","tillCloses"],
  registerTransfers: ["collections","registerTransfers"], registerReceipts: ["collections","registerReceipts"],
  inventoryTrash: ["collections","trash"], collectorTrash: ["collector_collections","trash"],
  vendorSales: ["vendor_transactions",null], tradeOffers:["tradeOffers",null], profile:["users"]
};
const RAFCHU_ONLY = new Set(["profile"]);
const FILES = {
  cardArt: ["card-images", 5], manualCardArt: ["manual-cards",5],
  expenseReceipts: ["expense_receipts",10], scans: ["card_scans",10],
  taxReceipts: ["tax_receipts",10], billPdfs: ["bill_of_sale",20]
};
const PROFILE = ["username","displayName","photoURL","country","businessName","bio","socialLinks","defaultTradePct","defaultBuyPct"];
const SERVER_FIELDS = /^(share|public|marketplace|isAdmin$|admin$|vendorAccess$|role$|permissions$|agentUid$|ownerUid$)/i;
const safeId = /^[\p{L}\p{M}\p{N}_. @:+-]{1,240}$/u;
class ApiError extends Error {
  constructor(status, message) { super(message); this.status = status; }
}
function requireValue(value, message, status = 400) {
  if (!value) throw new ApiError(status, message);
}
function segment(value) {
  requireValue(typeof value === "string" && safeId.test(value) && value !== "." && value !== ".." &&
    !value.startsWith("__") && !value.endsWith("__"), "Invalid record or file identifier.");
  return value;
}
function member(object,key) { return Object.hasOwn(object,key); }
function scopePrefix(scope, uid) {
  requireValue(WORKSPACES.includes(scope), "Unknown workspace.",404);
  segment(uid);
  return scope === "iida" ? "iida_workspaces/" + uid + "/" : "";
}
function resourcePath(scope, ownerUid, resource, id, list = false) {
  const prefix=scopePrefix(scope,ownerUid);
  requireValue(member(RESOURCES,resource) && !(scope==="iida" && RAFCHU_ONLY.has(resource)), "Unknown resource for this workspace.",404);
  const [collection, subcollection]=RESOURCES[resource];
  if(subcollection === undefined) {
    requireValue(!list && id === undefined, "This resource is one document. Omit the record ID.");
    return prefix + collection + "/" + ownerUid;
  }
  const folder=prefix + (subcollection === null ? collection : collection + "/" + ownerUid + "/" + subcollection);
  if(list) return folder;
  return folder + "/" + segment(id);
}
function objectPath(scope, owner, category, file) {
  const prefix=scopePrefix(scope,owner);
  requireValue(member(FILES,category),"Unknown file category.",404);
  const parts=typeof file === "string" ? file.split("/") : [];
  requireValue(parts.length === (category === "taxReceipts" ? 2 : 1),"Incorrect file path for category.");
  return prefix+FILES[category][0]+"/"+owner+"/"+parts.map(segment).join("/");
}
const sha = value => crypto.createHash("sha256").update(value).digest("hex");
function canonical(value) {
  if(Array.isArray(value)) return "["+value.map(canonical).join(",")+"]";
  if(value!==null && typeof value==="object") return "{"+Object.keys(value).sort().map(k=>JSON.stringify(k)+":"+canonical(value[k])).join(",")+"}";
  return JSON.stringify(value);
}
function validateGrant(token, grant, workspace) {
  requireValue(/^raf_ins_[A-Za-z0-9_-]{43}$/.test(token || "") && grant?.active === true &&
    grant.agentUid === AGENT_UID && /^[a-f0-9]{64}$/.test(grant.tokenSha256 || "") &&
    crypto.timingSafeEqual(Buffer.from(grant.tokenSha256,"hex"), Buffer.from(sha(token),"hex")),
    "A valid Instinct connection is required.",401);
  requireValue(typeof grant.ownerUid === "string" && grant.ownerUid !== AGENT_UID,"Invalid connection settings.",503);
  requireValue(WORKSPACES.includes(workspace) && grant.workspaces.includes(workspace),"Workspace access is not granted.",403);
}
function field(name) {
  requireValue(typeof name==="string" && /^[A-Za-z_][A-Za-z0-9_]{0,127}$/.test(name) &&
    !SERVER_FIELDS.test(name) && !["__proto__","constructor","prototype"].includes(name),"Unsupported field or owner-managed setting.");
  return name;
}
const timestampFields = new Set(["approvedAt","cancelledAt","closedAt","createdAt","deletedAt",
  "importedAt","receivedAt","recordedAt","reviewedAt","submittedAt","timestamp","updatedAt"]);
function checkSourceFields(resource,fields) {
  if(!["inventory","collectorInventory","wishlist"].includes(resource) || !fields)return;
  if(member(fields,"currency"))requireValue(/^[A-Z]{3}$/.test(fields.currency?.stringValue||""),"Supply a currency code.");
  if(member(fields,"secondaryCurrency"))requireValue(member(fields.secondaryCurrency||{},"nullValue") ||
    /^[A-Z]{3}$/.test(fields.secondaryCurrency?.stringValue||""),"Supply a secondary currency or null.");
  if(member(fields,"roundUp"))requireValue(typeof fields.roundUp?.booleanValue==="boolean","Supply a boolean rounding setting.");
  if(member(fields,"marketSource"))requireValue(typeof fields.marketSource?.stringValue==="string","Supply a market source name.");
}
function operation(scope,owner,row, semantic="") {
  requireValue(row && typeof row==="object" && !Array.isArray(row),"Invalid business operation.");
  const {resource,id,op,version,fields,serverTimestamps=[]}=row;
  requireValue(Object.keys(row).every(k=>["resource","id","op","version","fields","serverTimestamps"].includes(k)), "Unknown operation field.");
  const name=DOCUMENTS + "/" + resourcePath(scope,owner,resource,id);
  requireValue(["create","patch","delete"].includes(op),"Choose create, patch or delete.");
  if(op==="create") requireValue(version===undefined, "New documents have no prior version.");
  else requireValue(typeof version==="string" && /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,9})?Z$/.test(version),"Read the document first and supply its exact updateTime as version.");
  if(resource==="profile"){
    const allowed=semantic==="publish" ? [...PROFILE,"_agentPublishRequest"] : ["defaultTradePct","defaultBuyPct"];
    requireValue(op==="patch" && !serverTimestamps.length && fields && Object.keys(fields).every(k=>allowed.includes(k)),"Only editable business profile fields are supported.");
  }
  if(resource==="tradeOffers"){
    requireValue(op==="delete" || semantic==="publish","Use publish to issue or update an offer link.");
    if(fields && member(fields,"vendorId"))requireValue(fields.vendorId?.stringValue===owner,"Offer ownership cannot change.");
  }
  checkSourceFields(resource,fields);
  if(!semantic) {
    requireValue(!["inventory","collectorInventory"].includes(resource) || op!=="delete","Use a reviewed inventory edit to remove selected copies.");
    if(["inventory","collectorInventory"].includes(resource) && fields?.items) {
      try { require("./instinctDeals").checkedItems(fields.items); } catch(e) {throw new ApiError(400,e.message);}
    }
    requireValue(resource!=="vendorSales" && !(resource==="transactions" && (op==="create" || member(fields||{},"type"))),
      "Use the deal operation to post the stock movement and its transaction together.");
  }
  const currentDocument=op==="create" ? {exists:false} : {updateTime:version};
  if(op==="delete") {
    requireValue(!fields && !serverTimestamps.length,"Deletes accept only resource, id and version.");
    return {delete:name,currentDocument};
  }
  requireValue(fields && typeof fields === "object" && !Array.isArray(fields) && Array.isArray(serverTimestamps),"Supply Firestore typed fields and optional server timestamps.");
  const keys=Object.keys(fields).map(k=>{
    if(semantic==="publish" && ["shareEnabled","shareUsername","_agentPublishRequest"].includes(k))return k;
    requireValue(k!=="_agentPublishRequest","Use the explicit publish operation for sharing.");
    return field(k);
  });
  const times=serverTimestamps.map(k=>{
    requireValue(timestampFields.has(k) && !["inventory","collectorInventory","wishlist","profile"].includes(resource),
      "Choose a documented server timestamp field for this resource.");
    return k;
  });
  requireValue(keys.length+times.length>0 && new Set([...keys,...times]).size===keys.length+times.length,"Use each field once.");
  if(resource==="vendorSales") {
    requireValue(op==="create" && fields.userId?.stringValue===owner,"Vendor sale attribution must match the managing owner.");
  }
  const write={update:{name,fields},currentDocument};
  if(op==="patch") write.updateMask={fieldPaths:keys};
  if(times.length) write.updateTransforms=times.map(fieldPath=>({fieldPath,setToServerValue:"REQUEST_TIME"}));
  return write;
}
function receiptPath(scope, key) {
  requireValue(typeof key==="string" && /^[A-Za-z0-9][A-Za-z0-9_.:-]{7,120}$/.test(key),"Supply a stable Idempotency-Key of 8 to 121 characters.");
  return "rafchu_agent_operations/"+scope+"/entries/"+key;
}
function receiptWrite(path,scope,digest,writes,operation="commit") {
  return {update:{name:DOCUMENTS+"/"+path,fields:{
    actor:{stringValue:"instinct"},operation:{stringValue:operation},workspace:{stringValue:scope},requestHash:{stringValue:digest},
    count:{integerValue:String(writes.length)},resources:{arrayValue:{values:[...new Set(writes.map(r=>r.resource))].map(stringValue=>({stringValue}))}}
  }},currentDocument:{exists:false},updateTransforms:[{fieldPath:"createdAt",setToServerValue:"REQUEST_TIME"}]};
}
function encodePath(path) {return path.split("/").map(encodeURIComponent).join("/");}
async function request(fetchImpl, url, options={}) {
  const r=await fetchImpl(url,{...options,redirect:"error",signal:AbortSignal.timeout(24000)});
  if(!r.ok) {
    const detail=await r.json().catch(()=>({}));
    const conflict=["ALREADY_EXISTS","ABORTED","FAILED_PRECONDITION"].includes(detail?.error?.status);
    const status=conflict ? 409 : {400:400,401:401,403:403,404:404,409:409,412:409,429:429}[r.status] || 502;
    throw new ApiError(status, {400:"Invalid data or obsolete document version.",401:"Service identity could not authenticate.",403:"The workspace rules do not allow this operation.",404:"Record or file not found.",409:"The record changed. Read the latest version before retrying.",429:"Try again after the rate limit clears."}[status] || "The data service is unavailable.");
  }
  return r;
}
function businessHandler({grantProvider, fetchImpl=fetch, log=console.info}) {
  let serviceToken;
  async function idToken(grant) {
    const marker=sha(grant.agentUid+":"+grant.internalPassword);
    if(serviceToken?.marker===marker && serviceToken.expires>Date.now()) return serviceToken.token;
    const r=await request(fetchImpl,"https://identitytoolkit.googleapis.com/v1/accounts:signInWithPassword?key="+encodeURIComponent(grant.webApiKey),
      {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({email:"instinct-native@rafchu.invalid",password:grant.internalPassword,returnSecureToken:true})});
    const v=await r.json();requireValue(v.localId===AGENT_UID && typeof v.idToken==="string","Invalid agent service identity.",503);
    serviceToken={marker,token:v.idToken,expires:Date.now()+240000};return v.idToken;
  }
  return async function serve(req,res) {
    res.set("Cache-Control","private, no-store");
    let audit;
    try {
      if(req.path==="/mcp")return await require("./instinctMcp").handleMcp(req,res,{
        business:serve,verify:async()=>{
          const bearer=/^Bearer (raf_ins_[A-Za-z0-9_-]{43})$/.exec(req.get("Authorization")||"")?.[1];
          requireValue(bearer,"A valid Instinct connection is required.",401);
          const grant=await grantProvider();
          validateGrant(bearer,grant,grant?.workspaces?.[0]);
        }
      });
      if(req.method==="GET" && req.path==="/openapi.json")return res.json(require("./instinctOpenapi"));
      const match=/^\/v1\/(rafchu|iida)\/(capabilities|read|list|commit|deal|publish|operation|file)$/.exec(req.path);
      requireValue(match,"Unknown agent route.",404);
      const [,scope,action]=match;
      const bearer=/^Bearer (raf_ins_[A-Za-z0-9_-]{43})$/.exec(req.get("authorization") || "")?.[1];
      requireValue(bearer,"A valid Instinct connection is required.",401);
      const grant=await grantProvider();
      validateGrant(bearer,grant,scope);
      const uid=grant.ownerUid;
      if(action==="capabilities") {
        requireValue(req.method==="GET","Use GET.",405);
        return res.json({actor:"instinct",workspace:scope,ownerUid:uid,resources:Object.keys(RESOURCES).filter(k=>scope==="rafchu"||!RAFCHU_ONLY.has(k)),fileCategories:Object.keys(FILES)});
      }
      const token=await idToken(grant), headers={Authorization:"Bearer "+token};
      const read=async p=>(await request(fetchImpl,FIRESTORE+"/"+encodePath(p),{headers})).json();
      if(action==="read" || action==="list") {
        requireValue(req.method==="GET","Use GET.",405);
        const p=resourcePath(scope,uid,req.query.resource,req.query.id,action==="list");
        if(action==="read") {
          const doc=await read(p);
          if(["vendorSales","tradeOffers"].includes(req.query.resource))requireValue(doc.fields?.[req.query.resource==="tradeOffers"?"vendorId":"userId"]?.stringValue===uid,"Record not found.",404);
          if(req.query.resource==="profile")doc.fields=Object.fromEntries(Object.entries(doc.fields||{}).filter(([k])=>PROFILE.includes(k)));
          return res.json(doc);
        }
        // The flat sales log is shared across vendors. Query it with an owner predicate.
        if(["vendorSales","tradeOffers"].includes(req.query.resource)){
          const parent=scopePrefix(scope,uid).replace(/\/$/,"");
          const query={from:[{collectionId:RESOURCES[req.query.resource][0]}],where:{fieldFilter:{field:{fieldPath:req.query.resource==="tradeOffers"?"vendorId":"userId"},op:"EQUAL",value:{stringValue:uid}}},orderBy:[{field:{fieldPath:"__name__"},direction:"ASCENDING"}],limit:100};
          if(req.query.pageToken)query.startAt={values:[{referenceValue:DOCUMENTS+"/"+p+"/"+segment(req.query.pageToken)}],before:false};
          const rows=await(await request(fetchImpl,FIRESTORE+(parent ? "/"+encodePath(parent) : "")+":runQuery",{method:"POST",headers:{...headers,"Content-Type":"application/json"},body:JSON.stringify({structuredQuery:query})})).json();
          const docs=rows.map(r=>r.document).filter(Boolean);
          return res.json({documents:docs,nextPageToken:docs.length===100?docs.at(-1).name.split("/").at(-1):null});
        }
        const url=new URL(FIRESTORE+"/"+encodePath(p));url.searchParams.set("pageSize","100");
        if(req.query.pageToken)url.searchParams.set("pageToken",String(req.query.pageToken));
        return res.json(await(await request(fetchImpl,url,{headers})).json());
      }
      if(action==="operation"){
        requireValue(req.method==="GET","Use GET.",405);
        return res.json(await read(receiptPath(scope,req.query.key)));
      }
      if(["commit","deal","publish"].includes(action)) {
        requireValue(req.method==="POST" && req.is("application/json"),"POST a JSON operation.",405);
        const key=req.get("Idempotency-Key"),path=receiptPath(scope,key),digest=sha(canonical({action,body:req.body}));
        const check=async()=>{
          try{const receipt=await read(path);requireValue(receipt.fields.requestHash.stringValue===digest,"This key already refers to another commit.",409);return receipt;}
          catch(e){if(e.status===404)return null;throw e;}
        };
        let prior=await check();
        if(prior)return res.json({replayed:true,receipt:prior});
        let rows=req.body?.operations;
        if(action==="deal"){
          let stock;
          try{stock=await read(resourcePath(scope,uid,"inventory"));}
          catch(e){if(e.status!==404)throw e;}
          try{rows=require("./instinctDeals").buildDeal({body:req.body,uid,doc:stock,id:"instinct-"+key});}
          catch(e){throw new ApiError(400,e.message);}
        }
        if(action==="publish"){
          const r=req.body?.record;
          requireValue(req.body?.confirmPublication===true && r && r.fields && ["inventory","collectorInventory","tradeOffers","profile"].includes(r.resource),"Confirm the intended publication and choose the owning inventory or offer.");
          if(r.resource==="tradeOffers")requireValue(r.fields.vendorId?.stringValue===uid && ["create","patch"].includes(r.op),"Issue or update an offer in the managing owner's name.");
          else if(r.resource==="profile")requireValue(scope==="rafchu" && r.op==="patch" && Object.keys(r.fields).every(k=>PROFILE.includes(k)),"Choose editable Rafchu business profile fields.");
          else requireValue(Object.keys(r.fields).every(k=>["shareEnabled","shareUsername"].includes(k)) &&
            typeof r.fields.shareEnabled?.booleanValue==="boolean" && (r.fields.shareUsername===undefined || typeof r.fields.shareUsername?.stringValue==="string"),
            "Provide shareEnabled and optionally shareUsername.");
          rows=[{...r,fields:{...r.fields,_agentPublishRequest:{stringValue:key}}}];
        }
        requireValue(Array.isArray(rows) && rows.length>=1 && rows.length<=20,"Submit 1 to 20 business operations.");
        const writes=rows.map(r=>operation(scope,uid,r,action==="commit"?"":action));
        requireValue(new Set(writes.map(w=>w.delete || w.update.name)).size===writes.length,"Write each record once per commit.");
        audit={actor:"instinct",workspace:scope,operation:action,requestId:key,resources:rows.map(r=>r.resource)};
        writes.push(receiptWrite(path,scope,digest,rows,action));
        try{await request(fetchImpl,FIRESTORE+":commit",{method:"POST",headers:{...headers,"Content-Type":"application/json"},body:JSON.stringify({writes})});}
        catch(error){prior=await check();if(prior)return res.json({replayed:true,receipt:prior});throw error;}
        return res.json({replayed:false,receipt:await read(path)});
      }
      const {category,file}=req.query;
      const p=objectPath(scope,uid,category,file),url="https://firebasestorage.googleapis.com/v0/b/"+BUCKET+"/o";
      const fileUrl=url+"/"+encodeURIComponent(p);
      const fileHeaders={Authorization:"Firebase "+token};
      const metadata=async()=>{
        try{return await(await request(fetchImpl,fileUrl,{headers:fileHeaders})).json();}
        catch(e){if(e.status===404)return null;throw e;}
      };
      if(req.method==="GET"){
        if(req.query.metadata==="true"){
          const m=await metadata();requireValue(m,"File not found.",404);
          return res.json({file,category,generation:m.generation,size:m.size,contentType:m.contentType});
        }
        const r=await request(fetchImpl,fileUrl+"?alt=media",{headers:fileHeaders});
        return res.type(r.headers.get("content-type")||"application/octet-stream").send(Buffer.from(await r.arrayBuffer()));
      }
      requireValue(req.method==="PUT" || req.method==="DELETE","Use GET, PUT or DELETE.",405);
      const put=req.method==="PUT", key=req.get("Idempotency-Key"),receipt=receiptPath(scope,key),expected=req.query.generation;
      requireValue(!key.startsWith("file-guard-"),"Choose another operation key.");
      requireValue(typeof expected==="string" && (/^[1-9][0-9]{0,20}$/.test(expected) || (put && expected==="new")),
        "Read file metadata first and supply its generation, or use new to create a file.");
      const mime=(req.get("content-type") || "").split(";")[0],blob=req.rawBody;
      if(put){
        requireValue(Buffer.isBuffer(blob) && blob.length>0 && blob.length<FILES[category][1]*1024*1024,"Unsupported file size.");
        requireValue(category==="billPdfs" ? mime==="application/pdf" : /^image\/[a-z0-9+.-]+$/i.test(mime),"Unsupported file type.");
      }
      const kind=put?"file.write":"file.delete",digest=sha(canonical([kind,p,expected,put?mime:"",put?sha(blob):""]));
      audit={actor:"instinct",workspace:scope,operation:kind,category,objectHash:sha(p),requestId:key};
      const checkReceipt=async location=>{
        try{
          const r=await read(location);
          requireValue(r.fields.requestHash.stringValue===digest && r.fields.requestId.stringValue===key,"Another operation already claimed this key or file generation.",409);
          return r;
        }catch(e){if(e.status===404)return null;throw e;}
      };
      const record=async(location,action)=>{
        const write=receiptWrite(location,scope,digest,[{resource:category}],action);
        write.update.fields.requestId={stringValue:key};
        try{await request(fetchImpl,FIRESTORE+":commit",{method:"POST",headers:{...headers,"Content-Type":"application/json"},body:JSON.stringify({writes:[write]})});}
        catch(e){if(!await checkReceipt(location))throw e;}
      };
      if(await checkReceipt(receipt))return res.json({file,category,requestId:key,replayed:true});
      const lock="rafchu_agent_operations/"+scope+"/entries/file-guard-"+sha(p+"|"+expected);
      const previousAttempt=await checkReceipt(lock);
      const current=await metadata();
      const landed=previousAttempt && (put ? current?.metadata?.rafchuInstinctId===key && current?.metadata?.rafchuDigest===digest : !current);
      if(!landed){
        requireValue(expected==="new" ? !current : current?.generation===expected,"The file changed. Read the current generation.",409);
        if(!previousAttempt)await record(lock,"file.reserve");
        if(put){
          const boundary="rafchu_"+crypto.randomBytes(16).toString("hex");
          const data=JSON.stringify({name:p,contentType:mime,metadata:{rafchuInstinctId:key,rafchuDigest:digest}});
          const body=Buffer.concat([Buffer.from("--"+boundary+"\r\nContent-Type: application/json; charset=utf-8\r\n\r\n"+data+"\r\n--"+boundary+"\r\nContent-Type: "+mime+"\r\n\r\n"),blob,Buffer.from("\r\n--"+boundary+"--")]);
          await request(fetchImpl,url+"?name="+encodeURIComponent(p)+"&ifGenerationMatch="+(expected==="new"?"0":expected),{method:"POST",headers:{...fileHeaders,"Content-Type":"multipart/related; boundary="+boundary,"X-Goog-Upload-Protocol":"multipart"},body});
        }else{
          await request(fetchImpl,fileUrl+"?ifGenerationMatch="+expected,{method:"DELETE",headers:fileHeaders});
        }
      }
      await record(receipt,kind);
      return res.json({file,category,requestId:key,replayed:Boolean(landed)});
    } catch(e) {
      return res.status(e instanceof ApiError ? e.status : 503).json({error:e instanceof ApiError ? e.message:"The agent service is unavailable."});
    } finally {if(audit)log(JSON.stringify({...audit,status:res.statusCode}));}
  };
}
module.exports={BASE,AGENT_UID,GRANT,RESOURCES,FILES,WORKSPACES,businessHandler,validateGrant,operation,resourcePath,objectPath,receiptWrite,receiptPath,sha};
