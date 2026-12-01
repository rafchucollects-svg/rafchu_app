"use strict";
const {basketLine,prepareSale,reviewCounterDeal,buildTaxReadyTransaction,mergeItemChanges}=require("./generated/instinctDomain.cjs");
const detailsFields=new Set(["transactionDate","counterpartyName","counterpartyType","counterpartyBusinessId","counterpartyVatId","counterpartyAddress","counterpartyCountry","paymentMethod","paymentReference","documentNumber","documentUrl","channel","location","marginSchemeEligibility","taxTreatment","marginSchemeApplied","notes"]);
const currencies=new Set(["EUR","USD","GBP","SEK","NOK","DKK","ISK"]);
function check(ok,msg){if(!ok)throw new Error(msg);}
function decode(value){
  if("integerValue" in value || "doubleValue" in value)return Number(value.integerValue??value.doubleValue);
  if("mapValue" in value)return Object.fromEntries(Object.entries(value.mapValue.fields||{}).map(([k,v])=>[k,decode(v)]));
  if("arrayValue" in value)return (value.arrayValue.values||[]).map(decode);
  return value.nullValue === null ? null : Object.values(value)[0];
}
function encode(value){
  if(value===null)return {nullValue:null};
  if(typeof value==="number"){check(Number.isFinite(value),"Invalid monetary value.");return Number.isSafeInteger(value)?{integerValue:String(value)}:{doubleValue:value};}
  if(typeof value==="boolean")return {booleanValue:value};
  if(typeof value==="string")return {stringValue:value};
  if(Array.isArray(value))return {arrayValue:{values:value.map(encode)}};
  check(value && typeof value==="object","Unsupported record value.");
  return {mapValue:{fields:Object.fromEntries(Object.entries(value).filter(([,v])=>v!==undefined).map(([k,v])=>[k,encode(v)]))}};
}
function checkedItems(value){
  check(value?.arrayValue && typeof value.arrayValue==="object","Inventory must contain an items array.");
  const rows=value.arrayValue.values||[];
  const seen=new Set();
  for(const record of rows){
    const row=record.mapValue?.fields, key=row?.entryId?.stringValue, qty=row?.quantity ? decode(row.quantity):1;
    check(typeof key==="string" && key.trim() && !seen.has(key),"Inventory must contain a distinct entryId for each row.");
    check(Number.isSafeInteger(qty) && qty>=1,"Inventory quantities must be positive whole numbers.");
    seen.add(key);
  }
  return rows;
}
function buildDeal({body,uid,doc,id,now=Date.now()}){
  const {kind,currency,version,details={},lines=[],incoming=[],outgoing=[],agreedTotal=""}=body;
  check(["sale","buy","trade"].includes(kind) && currencies.has(currency),"Select a valid deal type and register currency.");
  check(Object.keys(details).every(k=>detailsFields.has(k)),"Unknown sale details.");
  check(Array.isArray(lines) && Array.isArray(incoming) && Array.isArray(outgoing) &&
    lines.length+incoming.length+outgoing.length<=200,"Limit a deal to 200 lines.");
  check((doc ? doc.updateTime===version : version==="new") && (!doc?.fields.currency || doc.fields.currency.stringValue===currency),
    "The inventory or primary currency changed. Reopen the deal.");
  const originals=checkedItems(doc?.fields.items||{arrayValue:{values:[]}});
  const byId=new Map(originals.map(x=>[x.mapValue.fields.entryId.stringValue,x]));
  const items=originals.map(decode);
  function lookup(line){
    const item=items.find(r=>r.entryId===line.entryId);
    check(item,"The selected inventory copy is unavailable.");return item;
  }
  let remaining,entry,legacy;
  if(kind==="sale"){
    check(lines.length && !incoming.length && !outgoing.length,"Supply only sale lines.");
    const saleLines=lines.map(l=>{
      const line=basketLine(lookup(l),currency,l.quantity);
      check(l.unitPrice!=null && l.unitPrice!=="","Specify the agreed unit price in the primary currency.");
      return {...line,unitPrice:String(l.unitPrice)};
    });
    const result=prepareSale(items,{lines:saleLines,currency,inputCurrency:currency,agreedTotal:String(agreedTotal)});
    remaining=result.remaining;
    const shared={...details,...result.breakdown,currency,type:kind,originalTotal:result.originalTotal,originalCurrency:currency,inputCurrency:currency,checkoutId:id};
    entry={...shared,totalValue:result.total,itemsIn:[],itemsOut:result.itemsOut,source:"inventory_sale",notes:details.notes||"Counter sale"};
    legacy={...shared,userId:uid,cards:result.itemsOut,totalAmount:result.total};
  }else{
    check(!lines.length && incoming.length && (kind==="trade" || !outgoing.length),"Use incoming cards for a purchase; include outgoing stock only for a trade.");
    check(incoming.every(l=>l.item && typeof l.item.name==="string" && l.item.name.trim() &&
        typeof l.item.entryId==="string" && l.item.entryId && Number.isFinite(l.market) && l.market>=0),
      "Incoming lines require a named printing, unique entryId, market value and offer.");
    const checkedOut=outgoing.map(l=>({...l,item:lookup(l)}));
    const deal=reviewCounterDeal({type:kind,currency,inputCurrency:currency,negotiated:String(agreedTotal),incoming,outgoing:checkedOut,
      cashAmount:String(body.cashAmount??""),cashCurrency:currency,cashDirection:body.cashDirection||"in",details,id,uid,now});
    const taken=new Set(deal.before.map(r=>r.entryId));
    check(deal.received.every(r=>!byId.has(r.entryId)),"An incoming card ID has already been used.");
    remaining=mergeItemChanges(deal.before,[...deal.remaining,...deal.received],items);
    check(items.filter(r=>!taken.has(r.entryId)).every(r=>remaining.some(x=>x.entryId===r.entryId)),"An unrelated card changed.");
    entry=deal.transaction;
  }
  const retained=remaining.map(row=>{
    const raw=byId.get(row.entryId);
    if(!raw)return encode(row);
    const oldQuantity=raw.mapValue.fields.quantity ? decode(raw.mapValue.fields.quantity):1;
    if(oldQuantity===row.quantity || row.quantity==null)return raw;
    return {mapValue:{fields:{...raw.mapValue.fields,quantity:encode(row.quantity)}}};
  });
  const inventory={arrayValue:{values:retained}};
  checkedItems(inventory);
  const rows=[{resource:"inventory",op:doc?"patch":"create",...(doc?{version}:{ }),fields:{items:inventory,...(doc?{}:{currency:encode(currency)})}},
    {resource:"transactions",id,op:"create",fields:encode(buildTaxReadyTransaction(entry,{uid,id,now})).mapValue.fields}];
  if(legacy)rows.push({resource:"vendorSales",id,op:"create",fields:encode(legacy).mapValue.fields,serverTimestamps:["timestamp","createdAt"]});
  return rows;
}
module.exports={checkedItems,buildDeal,encode,decode};
