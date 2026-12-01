import tempfile
import unittest
import uuid
from pathlib import Path

import accounting
import accounts
import ledger
import rafchu_handoff
import rafchu_return
import server
import valuation


class ReturnCustody(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / 'fixture.sqlite3'
        server.initialize(path)
        self.db = ledger.connect(path)
        self.addCleanup(self.db.close)
        self.user = dict(id='operator', name='Operator', role='owner')
        self.packet = dict(format=rafchu_handoff.FORMAT, transferId=str(uuid.uuid4()),
                           registerId=rafchu_handoff.register_id(self.db), ownerUid='owner-fake',
                           location='Case 1', proofKey='f'*64, lines=[dict(entryId='old-key', quantity=3,
                           name='Fixture', number='0', condition='NM', language='JA', kind='raw',
                           setName='Original printing', costCents=900, askCents=1900)])
        self.packet['contentHash'] = rafchu_handoff.packet_hash(self.packet)
        with accounts.transaction(self.db):
            self.received = rafchu_handoff.receive(self.db, self.user, self.packet)
        self.ids = self.received['inventoryIds']

    def release(self, units, key=None, role='owner'):
        with accounts.transaction(self.db):
            return rafchu_return.release(self.db, dict(self.user,role=role),
                                         dict(unitIds=units,returnId=key or str(uuid.uuid4())))

    def test_round_trip_receipt_and_financial_bridge(self):
        key = str(uuid.uuid4())
        receipt = self.release(self.ids[:2], key)
        self.assertEqual(self.release(self.ids[:2], key), receipt)
        self.assertEqual(rafchu_return.proof(self.db, key), receipt)
        self.assertEqual(receipt['proof'], rafchu_handoff._proof(self.packet, receipt['statement']))
        self.assertEqual(receipt['receiving']['proof'], self.received['proof'])
        self.assertEqual([u['unitId'] for u in rafchu_return.overview(self.db)['units']], self.ids[2:])
        with self.assertRaises(ledger.LedgerError): self.release(self.ids[2:],key)
        with self.assertRaises(ledger.LedgerError): self.release(self.ids[:1])
        with self.assertRaises(ledger.LedgerError): ledger._available(self.db,dict(card_id=self.ids[0]))
        self.assertTrue(ledger.verify_chain(self.db)['ok'])
        report=valuation.report(self.db,{})
        self.assertTrue(report['balanced'])
        self.assertEqual(report['movements']['purchases']['units'],0)
        self.assertEqual(report['movements']['rafchu_arrivals']['cost_cents'],2700)
        self.assertEqual(report['movements']['rafchu_departures']['cost_cents'],1800)
        self.assertEqual(report['closing']['cost_cents'],900)
        self.assertEqual([r['gross_cents'] for r in ledger.accounting_rows(self.db)],[0]*5)
        day=ledger._now()[:10]
        summary=accounting._register_report(self.db,day+'T00:00:00Z',day+'T23:59:59Z')['totals']
        self.assertEqual(summary['purchase_cost_cents'],0)
        self.assertEqual(summary['net_sales_cents'],0)
        self.assertEqual(summary['inventory_delta_cents'],900)

    def test_rejects_held_linked_and_changed_ownership_and_batch_rolls_back(self):
        with self.assertRaises(ledger.LedgerError): self.release(self.ids[:1],role='staff')
        self.db.execute("UPDATE cards SET status='held' WHERE id=?",(self.ids[1],))
        with self.assertRaises(ledger.LedgerError): self.release(self.ids[:2])
        self.assertEqual(ledger.get_card(self.db,self.ids[0])['status'],'in_stock')
        self.db.execute("INSERT INTO cm_bindings(article_id,card_id,active) VALUES ('1234',?,1)",(self.ids[0],))
        with self.assertRaises(ledger.LedgerError): self.release(self.ids[:1])
        self.assertEqual(len(rafchu_return.overview(self.db)['units']),1)
        self.db.execute("UPDATE cards SET stock_class='consigned' WHERE id=?",(self.ids[2],))
        with self.assertRaises(ledger.LedgerError): self.release(self.ids[2:])
        self.assertEqual(rafchu_return.overview(self.db)['returns'],[])
