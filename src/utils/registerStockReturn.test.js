import { expect, it } from "vitest";
import { restoreStockUnits } from "./registerStockReturn";

const unitId = "TK-0000000000000001";
const entryId = "legacy";
const original = { entryId, name:"Pikachu", condition:"NM", quantity:2, grade:"9", notes:"Gift from collector", image:"private-original-photo",
  buyPrice:11.42, buyPriceCurrency:"EUR", isGraded:true, gradingCompany:"PSA", certNumber:"old-cert", cardladderData:{ slabSerial:"old-cert", lastSale:31 } };
const data = { originals:[original], packet:{ transferId:"transfer", registerId:"reg", lines:[{ entryId, name:"Pikachu", condition:"NM", kind:"graded",
  gradingCompany:"PSA", grade:"9", certificate:"old-cert", setName:"", number:"",language:"",finish:"",costCents:1142,askCents:2500 }] } };
const priorPrinting = ["Pikachu","","","NM","","","graded","PSA","9","old-cert",1142,2500];
const received = [{unitId,entryId}];

it("retains the original provider and acquisition record for an unchanged printing and refreshes the register ask when changed", () => {
  const printing = [...priorPrinting];
  printing[11] = 2700;
  const {items} = restoreStockUnits([],data,[[unitId,entryId,printing]],"request",received);
  expect(items).toEqual([{...original,quantity:1,overridePrice:27,overridePriceCurrency:"EUR"}]);
  expect(original.quantity).toBe(2);
});

it("uses the current slab certificate on a regrade and keeps its notes, cost and private original transfer record", () => {
  const printing = [...priorPrinting];
  printing[8] = "10"; printing[9] = "new-cert";
  const {items} = restoreStockUnits([],data,[[unitId,entryId,printing]],"request",received);
  expect(items[0]).toMatchObject({entryId, quantity:1, isManualEntry:true,registerSourceTransferId:"transfer",
    notes:original.notes,grade:"10", certNumber:"new-cert",buyPrice:11.42});
  expect(items[0].cardladderData).toBeUndefined();
  expect(data.originals[0].cardladderData).toEqual({slabSerial:"old-cert",lastSale:31});
  expect(() => restoreStockUnits([],data,[[unitId,entryId,printing],[unitId,entryId,printing]],"request",received)).toThrow(/unit/);
});
