import { before, after, beforeEach, test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { initializeTestEnvironment, assertFails, assertSucceeds } from '@firebase/rules-unit-testing';
import { collection, doc, documentId, getDoc, getDocs, limit, orderBy, query, setDoc, updateDoc, deleteDoc, serverTimestamp, where, writeBatch } from 'firebase/firestore';
import { getBytes, ref, uploadBytes } from 'firebase/storage';

const owner = 'workspace-owner';
const agentId = 'rafchu-agent-instinct-v1';
const grant = 'rafchu_agent_grants/instinct';
const iida = 'iida_workspaces/' + owner + '/';
const email = { email: 'rafchucollects@gmail.com', email_verified: true };
const projectId = 'demo-rafchu-managed-workspaces';
const storagePort = Number(process.env.IIDA_STORAGE_TEST_PORT || 0);
let env;
const dbFor = (uid, claims) => env.authenticatedContext(uid, claims).firestore();
const adminSet = (path, data) => env.withSecurityRulesDisabled(ctx => setDoc(doc(ctx.firestore(), path), data));
const grantScopes = (workspaces, active=true) => adminSet(grant, { ownerUid: owner, agentUid: agentId, active, workspaces });

before(async () => {
  env = await initializeTestEnvironment({
    projectId, firestore: { rules: readFileSync('firestore.rules','utf8'), host:'127.0.0.1', port: Number(process.env.IIDA_FIRESTORE_TEST_PORT || 8080) },
    ...(storagePort ? { storage: { rules: readFileSync('storage.rules','utf8'), host: '127.0.0.1', port: storagePort } } : {})
  });
});
beforeEach(() => env.clearFirestore());
after(() => env?.cleanup());

test('one verified manager can hold the same inventory and receipt IDs independently', async () => {
  const db = dbFor(owner, email);
  for (const [prefix,name] of [['','Rafchu'],[iida,'Iida']]) {
    await assertSucceeds(setDoc(doc(db,prefix+'collections/'+owner), {items:[{name}]}));
    await assertSucceeds(setDoc(doc(db,prefix+'transactions/'+owner+'/entries/sale-1'), {name}));
  }
  assert.equal((await getDoc(doc(db,'collections/'+owner))).data().items[0].name, 'Rafchu');
  assert.equal((await getDoc(doc(db,iida+'transactions/'+owner+'/entries/sale-1'))).data().name, 'Iida');
  for (const unauthorized of [dbFor('other',email), dbFor(owner,{...email,email_verified:false}), env.unauthenticatedContext().firestore()]) {
    await assertFails(getDoc(doc(unauthorized,iida+'collections/'+owner)));
  }
  await assertFails(setDoc(doc(db,iida+'collections/other'), {items:[]}));
  await assertSucceeds(setDoc(doc(db,iida+'collections/'+owner+'/tillCloses/date'), {total:700}));
  await assertFails(updateDoc(doc(db,iida+'collections/'+owner+'/tillCloses/date'), {total:0}));
});

test('Instinct grants apply to individual workspaces, are immediately revocable and preserve append-only records', async () => {
  const db = dbFor(agentId);
  const own = 'collections/'+owner;
  const receiptPath = 'rafchu_agent_operations/rafchu/entries/test-request';
  await grantScopes(['rafchu']);
  await assertSucceeds(setDoc(doc(db,own), {items:[{name:'fixture'}]}));
  await assertFails(setDoc(doc(db,iida+own), {items:[]}));
  await assertFails(setDoc(doc(db,'collections/someone-else'), {items:[]}));
  await assertFails(setDoc(doc(db,'users/'+agentId),{name:'unexpected'}));
  await assertFails(updateDoc(doc(db,own), {shareEnabled:true}));
  await assertFails(getDoc(doc(db,grant)));
  await assertSucceeds(setDoc(doc(db,receiptPath), {actor:'instinct',workspace:'rafchu',createdAt:serverTimestamp()}));
  await assertFails(updateDoc(doc(db,receiptPath), {result:'edited'}));
  await assertFails(deleteDoc(doc(db,receiptPath)));
  await grantScopes(['iida']);
  await assertSucceeds(setDoc(doc(db,iida+own),{items:[]}));
  await assertFails(setDoc(doc(db,own),{items:[]}));
  await grantScopes(['rafchu','iida'],false);
  await assertFails(getDoc(doc(db,iida+own)));
});

test('only the manager and Iida-scoped agent can list the manager’s Iida trade offers', async () => {
  const offersPath = iida + 'tradeOffers';
  await adminSet(offersPath + '/own', {vendorId: owner});
  await adminSet(offersPath + '/other', {vendorId: 'other'});
  const scopedOffers = (db, vendorId = owner) => getDocs(query(collection(db, offersPath),
    where('vendorId', '==', vendorId), orderBy(documentId()), limit(100)));
  const manager = dbFor(owner, email);
  const agent = dbFor(agentId);
  const guest = env.unauthenticatedContext().firestore();
  await grantScopes(['rafchu']);
  await assertFails(scopedOffers(agent));
  await grantScopes(['iida']);
  for (const db of [manager, agent]) {
    const offers = await assertSucceeds(scopedOffers(db));
    assert.deepEqual(offers.docs.map(offer => offer.id), ['own']);
    await assertFails(getDocs(collection(db, offersPath)));
    await assertFails(scopedOffers(db, 'other'));
  }
  await assertFails(scopedOffers(dbFor('other', email)));
  await assertFails(scopedOffers(guest));
  await assertSucceeds(getDoc(doc(guest, offersPath + '/own')));
});

test('explicit agent publishing requires a new receipt from the same commit, while account privileges remain fixed', async () => {
  const agent = dbFor(agentId);
  const scope = 'rafchu';
  await grantScopes([scope]);
  await adminSet('users/'+owner,{displayName:'Old name',vendorAccess:{enabled:true}});
  await assertSucceeds(updateDoc(doc(agent,'users/'+owner),{defaultBuyPct:65}));
  await assertFails(updateDoc(doc(agent,'users/'+owner),{displayName:'Unreviewed publication'}));
  await assertFails(updateDoc(doc(agent,'users/'+owner),{isAdmin:true}));
  const key='publish-fixture';
  const batch=writeBatch(agent);
  batch.set(doc(agent,'rafchu_agent_operations/'+scope+'/entries/'+key),{actor:'instinct',workspace:scope,operation:'publish',createdAt:serverTimestamp()});
  batch.set(doc(agent,'tradeOffers/example'),{vendorId:owner,_agentPublishRequest:key});
  batch.update(doc(agent,'users/'+owner),{displayName:'Managed vendor',_agentPublishRequest:key});
  await assertSucceeds(batch.commit());
  await assertFails(setDoc(doc(agent,'tradeOffers/replay'),{vendorId:owner,_agentPublishRequest:key}));
});

test('Iida shared inventory requires explicit publication while private evidence stays private', async () => {
  const guest = env.unauthenticatedContext().firestore();
  const pub = iida+'public_inventories/'+owner;
  await adminSet(pub,{items:[{name:'Published fixture'}]});
  await adminSet(iida+'collections/'+owner,{shareEnabled:false});
  await assertFails(getDoc(doc(guest,pub)));
  await adminSet(iida+'collections/'+owner,{shareEnabled:true});
  await assertSucceeds(getDoc(doc(guest,pub)));
  await assertFails(getDoc(doc(guest,iida+'collections/'+owner)));
});

test('workspace files obey the owning identity and active agent scope', {skip: !storagePort}, async () => {
  const file = 'card-images/'+owner+'/fixture.png';
  const image = new Uint8Array([0x89,0x50,0x4e,0x47]);
  const storage = env.authenticatedContext(owner,email).storage();
  await assertSucceeds(uploadBytes(ref(storage,iida+file), image, {contentType:'image/png'}));
  const other = env.authenticatedContext('other').storage();
  await assertFails(getBytes(ref(other,iida+file)));
  const agent = env.authenticatedContext(agentId).storage();
  await grantScopes(['rafchu']);
  await assertFails(uploadBytes(ref(agent,iida+file),image,{contentType:'image/png'}));
  await assertSucceeds(uploadBytes(ref(agent,file),image,{contentType:'image/png'}));
  for (const [prefix, suffix, type] of [
    ['manual-cards','fixture.png','image/png'], ['expense_receipts','fixture.png','image/png'],
    ['card_scans','fixture.png','image/png'], ['tax_receipts','entry/fixture.png','image/png'],
    ['bill_of_sale','fixture.pdf','application/pdf']
  ]) {
    const object = prefix+'/'+owner+'/'+suffix;
    await assertSucceeds(uploadBytes(ref(agent,object),image,{contentType:type}));
    await assertFails(uploadBytes(ref(agent,iida+object),image,{contentType:type}));
  }
  await grantScopes(['iida']);
  await assertSucceeds(uploadBytes(ref(agent,iida+file),image,{contentType:'image/png'}));
  await assertFails(uploadBytes(ref(agent,iida+file),image,{contentType:'text/html'}));
});
