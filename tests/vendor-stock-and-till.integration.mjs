import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { after, before, test } from "node:test";
import { assertFails, initializeTestEnvironment } from "@firebase/rules-unit-testing";
import { collection, deleteDoc, doc, getDoc, getDocs, setDoc, updateDoc } from "firebase/firestore";
import { closeStocktake, countStock, moveStock, startStocktake } from "../src/utils/stockControlStore.js";
import { stocktakeRows } from "../src/utils/stockControl.js";
import { computeClose, dailyTill } from "../src/utils/tillClose.js";
import { saveClose } from "../src/utils/tillCloseStore.js";

let env;
const projectId = "demo-rafchu-stock-and-till";
const uid = "stock-and-till-vendor";
const untouched = { shareEnabled:false, currency:"EUR", cashData:{physical:[{label:"existing float",amount:40}]}, history:[{reference:"existing"}] };
const stock = [
  { entryId:"a", name:"Test card", quantity:3, isConsigned:true, consignment:{consignorId:"existing"}, excludeFromSale:true, customNote:"retained" },
  { entryId:"b", name:"Other", quantity:2, unknownBasis:null },
];
before(async () => {
  env = await initializeTestEnvironment({ projectId, firestore:{host:"127.0.0.1",port:8080,rules:await readFile(new URL("../firestore.rules",import.meta.url), "utf8")} });
  await env.clearFirestore();
});
after(async () => env?.cleanup());

test("stocktake snapshots, movement, concurrent observations and closing preserve inventory and unrelated history", async () => {
  const db = env.authenticatedContext(uid).firestore();
  const inventory = doc(db, "collections", uid);
  await setDoc(inventory,{items:stock,...untouched});
  const i = await startStocktake(db,uid,"");
  assert.equal(await startStocktake(db,uid,""),i);
  const c = doc(inventory,"stockControl",i);
  await Promise.all([countStock(db,uid,i,"a","3"),countStock(db,uid,i,"b","1")]);
  await assert.rejects(countStock(db,uid,i,"b","1"),/already/);
  await moveStock(db,uid,"a","","Show table","To front table");
  await assert.rejects(moveStock(db,uid,"a","","Back room","stale"),/moved/);
  await assert.rejects(closeStocktake(db,uid,i,0),/changed/);
  assert.deepEqual((await getDoc(inventory)).data(),{items:stock,...untouched});
  await closeStocktake(db,uid,i,2);
  const closed=(await getDoc(c)).data();
  assert.equal(closed.status,"closed");
  await assertFails(updateDoc(c, { observations: [] }));
  await assertFails(deleteDoc(c));
  assert.deepEqual(stocktakeRows(closed.opening,closed.observations,closed.closing).map(row=>[row.entryId,row.counted,row.difference,row.changed]),[["a",3,0,true],["b",1,-1,false]]);
  await assert.rejects(countStock(db,uid,i,"a","2",1),/closed/);
  const bob=env.authenticatedContext("outside-vendor").firestore();
  await assertFails(getDoc(doc(bob,c.path)));
  await assertFails(setDoc(doc(bob,c.path),{status:"closed"}));
  assert.deepEqual((await getDoc(inventory)).data(),{items:stock,...untouched});
});

test("drawer close rechecks the reviewed log, saves once, isolates accounts and preserves old transactions", async () => {
  const db=env.authenticatedContext(uid).firestore();
  const ref=doc(db,"transactions",uid,"entries","sale");
  const tx={ts:Date.parse("2026-11-30T12:00:00Z"),type:"sale",totalValue:10,currency:"EUR",payment:{method:"cash",status:"completed"},unknownBasis:null};
  await setDoc(ref,tx);
  const inputs={opening:"15",counted:"25",adjustment:"",note:""};
  const report=computeClose(dailyTill([{...tx,id:"sale"}],"2026-11-30"),"2026-11-30","EUR",inputs);
  await updateDoc(ref,{totalValue:12});
  await assert.rejects(saveClose(db,uid,report,inputs),/changed/);
  await updateDoc(ref,{totalValue:10});
  await saveClose(db,uid,report,inputs);
  await assert.rejects(saveClose(db,uid,report,inputs),/already saved/);
  const [closed]=(await getDocs(collection(db,"collections",uid,"tillCloses"))).docs;
  assert.equal(closed.data().varianceMinor,0);
  assert.deepEqual((await getDoc(ref)).data(),tx);
  await assertFails(updateDoc(closed.ref,{countedMinor:0}));
  await assertFails(deleteDoc(closed.ref));
  await assertFails(getDoc(doc(env.authenticatedContext("outside-vendor").firestore(),closed.ref.path)));
});
