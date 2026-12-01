import { getDocsFromServer, onSnapshot, runTransaction, serverTimestamp } from "firebase/firestore";
import { workspaceCollection as collection, workspaceDoc as doc } from "./workspaceFirestore.js";
import { computeClose, dailyTill } from "./tillClose.js";

const transactions = (db, uid) => collection(db, "transactions", uid, "entries");
const closes = (db, uid) => collection(db, "collections", uid, "tillCloses");
const rows = (snap) => snap.docs.map((row) => ({ ...row.data(), id: row.id }));

export function watchTill(db, uid, onData, onError) {
  const stopEntries = onSnapshot(transactions(db, uid), (snap) => onData({ entries: rows(snap) }), onError);
  const stopCloses = onSnapshot(closes(db, uid), (snap) => onData({ saved: rows(snap) }), onError);
  return () => {
    stopEntries();
    stopCloses();
  };
}

export async function saveClose(db, uid, reviewed, inputs) {
  const snap = await getDocsFromServer(transactions(db, uid));
  const lines = dailyTill(rows(snap), reviewed.day);
  const fresh = computeClose(lines, reviewed.day, reviewed.currency, inputs);
  if (JSON.stringify(fresh) !== JSON.stringify(reviewed))
    throw new Error("The transaction log changed. Review the current drawer figures and try again.");
  const ref = doc(closes(db, uid), reviewed.day + "-" + reviewed.currency);
  await runTransaction(db, async (tx) => {
    const previous = await tx.get(ref);
    if (previous.exists()) throw new Error("This drawer close is already saved. Open it in Saved closes.");
    tx.set(ref, { ...fresh, createdAt: serverTimestamp() });
  });
}
