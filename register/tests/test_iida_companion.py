"""Both native tabs can reach their own companion using the existing register owner's login."""
from contextlib import closing
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import uuid

import ledger
import rafchu_handoff
from server import Store
from test_rafchu_register import Client


class IidaCompanionTest(unittest.TestCase):
    def test_owner_session_inventory_handoffs_and_logout(self):
        with tempfile.TemporaryDirectory() as folder:
            primary = Path(folder) / 'register.sqlite3'
            main = Client(Store(primary, 'http://127.0.0.1:8775'))
            code, owner = main.call('/api/setup', {'name': 'Vendor', 'password': 'synthetic-only-password'})
            self.assertEqual(code, 200)
            separate = Path(folder) / 'iida.sqlite3'
            with patch.dict('os.environ', {'RAFCHU_MANAGED_WORKSPACE': 'iida', 'RAFCHU_MANAGING_DB': str(primary)}):
                managed = Client(Store(separate, 'http://127.0.0.1:8776'))
                managed.cookies.update(main.cookies)
                code, session = managed.call('/api/session')
                self.assertEqual((code, session['user']['id'], session['workspace']), (200, owner['user']['id'], 'iida'))
                self.assertNotEqual(owner['csrf'], session['csrf'])
                reg = managed.call('/api/rafchu/register-id')[1]['registerId']
                packet = dict(format=rafchu_handoff.FORMAT,registerId=reg,transferId=str(uuid.uuid4()),
                              ownerUid='fixture',proofKey='c'*64,location='Fixture booth',lines=[dict(
                                  entryId='one',name='Test',quantity=1,askCents=450,costCents=220,kind='raw')])
                packet['contentHash'] = rafchu_handoff.packet_hash(packet)
                self.assertEqual(managed.call('/api/rafchu/receive-handoff',packet)[0],409)
                packet['workspace'] = 'iida'
                packet['contentHash'] = rafchu_handoff.packet_hash(packet)
                self.assertEqual(managed.call('/api/rafchu/receive-handoff',packet,csrf=owner['csrf'])[0],403)
                self.assertEqual(managed.call('/api/rafchu/receive-handoff',packet)[0],200)
                with closing(ledger.connect(primary)) as db:
                    self.assertEqual(db.execute('SELECT count(*) FROM cards').fetchone()[0],0)
                with closing(ledger.connect(separate)) as db:
                    self.assertEqual(db.execute('SELECT count(*) FROM cards').fetchone()[0],1)
                    self.assertEqual(db.execute('SELECT password FROM operators').fetchone()[0],'')
                    self.assertTrue(ledger.verify_chain(db)['ok'])
                self.assertEqual(managed.call('/api/logout',{})[0],200)
                self.assertIsNone(main.call('/api/session')[1]['user'])
                with self.assertRaises(ValueError):
                    Store(primary, 'http://127.0.0.1:8776')
