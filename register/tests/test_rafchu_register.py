"""Rafchu register custody, account isolation and physical ledger regressions."""
from contextlib import closing
from http.cookies import SimpleCookie
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
import uuid
from unittest.mock import patch

import shared_store
import artwork_review

import ledger
import maintenance
import rafchu_handoff
from server import Store


class Client:
    def __init__(self, app):
        self.app, self.cookies, self.csrf = app, {}, ''

    def call(self, path, payload=None, key='', csrf=None):
        raw = json.dumps(payload).encode() if payload is not None else b''
        route, _, query = path.partition('?')
        env = dict(PATH_INFO=route, QUERY_STRING=query, HTTP_HOST=self.app.host,
                   REMOTE_ADDR='127.0.0.1', HTTP_ORIGIN=self.app.origin,
                   REQUEST_METHOD='POST' if payload is not None else 'GET',
                   HTTP_COOKIE='; '.join(k+'='+v for k,v in self.cookies.items()),
                   CONTENT_TYPE='application/json', CONTENT_LENGTH=str(len(raw)),
                   HTTP_X_CSRF_TOKEN=self.csrf if csrf is None else csrf, HTTP_IDEMPOTENCY_KEY=key)
        env['wsgi.input'] = BytesIO(raw)
        response={}
        def start(status, headers):
            response.update(status=int(status.split()[0]), headers=dict(headers))
            for name,value in headers:
                if name == 'Set-Cookie':
                    self.cookies.update({k:v.value for k,v in SimpleCookie(value).items()})
        data=b''.join(self.app(env,start))
        if response['headers']['Content-Type'].startswith('application/json'):
            data=json.loads(data)
            if 'csrf' in data: self.csrf=data['csrf']
        return response['status'],data


class RegisterFlows(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder=Path(self.temp.name)
        self.path=self.folder/'test.sqlite3'
        self.app=Store(self.path,'http://127.0.0.1:8775')
        self.client=Client(self.app)
        self.assertEqual(self.client.call('/api/rafchu/register-id')[0],401)
        self.assertEqual(self.client.call('/api/rafchu/sales-export')[0],401)
        self.assertEqual(self.client.call('/api/setup',dict(name='Test operator',password='Temporary isolated account'))[0],200)

    def request(self,path,payload=None,key=''):
        status,body=self.client.call(path,payload,key)
        self.assertLess(status,300,body)
        return body

    def test_isolated_store_agreement_cash_checkout_and_ticket(self):
        session=self.request('/api/session')
        self.assertEqual(session['app'],'rafchu-register')
        self.assertFalse(session['demo_available'])
        self.assertFalse(list(self.folder.glob('*.demo.sqlite3')))
        self.assertTrue(session['can_manage_founder_tickets'])
        self.assertEqual(self.request('/api/state')['cards'],[])
        card=self.request('/api/actions/receive',dict(name='Test promo',kind='raw',set_name='Test set',
            reference='Agreement A',stock_class='consigned',owner_bps=8245,agreement_ref='agreement-A',
            consignor_ref='VENDOR',cost_cents=0,price_cents=499),'receive')['card']
        self.request('/api/actions/open_shift',dict(till_name='Booth'),'shift')
        sale=dict(reference='show-sale',lines=[dict(card_id=card['id'],expected_price_cents=499)],
                  tenders=[dict(method='cash',amount_cents=499)])
        receipt=self.request('/api/actions/checkout',sale,'sale')
        self.assertEqual(receipt,self.request('/api/actions/checkout',sale,'sale'))
        accounts=self.request('/api/consignments?consignor_ref=VENDOR')['accounts']
        self.assertEqual(accounts[0]['owner_due_cents'],411)
        self.assertEqual(accounts[0]['keep_retained_cents'],88)
        ticket=dict(title='Pack pick-ups',description='',assignees=['team'])
        self.assertEqual(self.client.call('/api/founder-tickets',ticket,'ticket',csrf='wrong')[0],403)
        self.assertEqual(self.request('/api/founder-tickets',ticket,'ticket')['ticket']['assignees'],['team'])
        with closing(ledger.connect(self.path)) as db:
            self.assertTrue(ledger.verify_chain(db)['ok'])

    def test_transfer_sale_export_and_backup_restore(self):
        register=self.request('/api/rafchu/register-id')['registerId']
        payload=dict(format=rafchu_handoff.FORMAT,registerId=register,transferId=str(uuid.uuid4()),
                     ownerUid='fixture',proofKey='c'*64,location='Fixture booth',lines=[dict(
                         entryId='stock-1',quantity=2,name='Sample',kind='raw',costCents=190,askCents=450)])
        payload['contentHash']=rafchu_handoff.packet_hash(payload)
        self.assertEqual(self.client.call('/api/rafchu/receive-handoff',payload,csrf='wrong')[0],403)
        batch=self.request('/api/rafchu/receive-handoff',payload)
        self.assertEqual(batch,self.request('/api/rafchu/receive-handoff',payload))
        self.assertEqual(batch['received'],2)
        self.assertEqual(self.client.call('/api/rafchu/cancel-handoff',payload)[0],409)
        self.request('/api/actions/checkout',dict(reference='R1',lines=[dict(card_id=batch['inventoryIds'][0],expected_price_cents=450)],
                     tenders=[dict(method='card',amount_cents=450)]),'stock-sale')
        sales=self.request('/api/rafchu/sales-export')
        self.assertEqual(len(sales['sales']),1)
        cancelled=dict(payload,transferId=str(uuid.uuid4()))
        cancelled['contentHash']=rafchu_handoff.packet_hash(cancelled)
        proof=self.request('/api/rafchu/cancel-handoff',cancelled)
        self.assertEqual(proof,self.request('/api/rafchu/cancel-handoff',cancelled))
        self.assertEqual(self.client.call('/api/rafchu/receive-handoff',cancelled)[0],409)
        manifest=maintenance.backup(self.path,self.folder/'backup')
        restored=self.folder/'restored.sqlite3'
        maintenance.restore(manifest,restored)
        with closing(ledger.connect(restored)) as db:
            self.assertEqual(rafchu_handoff.register_id(db),register)
            self.assertEqual(rafchu_handoff.sales_export(db),sales)
            self.assertEqual(db.execute('SELECT count(*) FROM rafchu_transfers').fetchone()[0],2)
            self.assertEqual(db.execute('SELECT count(*) FROM sessions').fetchone()[0],0)

    def test_owner_return_proof_and_held_copy_remain_distinct(self):
        register=self.request('/api/rafchu/register-id')['registerId']
        payload=dict(format=rafchu_handoff.FORMAT,registerId=register,transferId=str(uuid.uuid4()),
                     ownerUid='fixture',proofKey='d'*64,location='Fixture booth',lines=[dict(
                        entryId='stock-2',quantity=2,name='Sample',kind='raw',costCents=190,askCents=450)])
        payload['contentHash']=rafchu_handoff.packet_hash(payload)
        units=self.request('/api/rafchu/receive-handoff',payload)['inventoryIds']
        self.assertEqual(len(self.request('/api/rafchu/returns')['units']),2)
        op=dict(returnId=str(uuid.uuid4()),unitIds=[units[0]])
        self.assertEqual(self.client.call('/api/rafchu/return-stock',op,csrf='bad')[0],403)
        proof=self.request('/api/rafchu/return-stock',op)
        self.assertEqual(self.request('/api/rafchu/return-stock',op),proof)
        self.assertEqual(self.request('/api/rafchu/return-proof?id='+op['returnId']),proof)
        overview=self.request('/api/rafchu/returns')
        self.assertEqual([u['unitId'] for u in overview['units']],[units[1]])
        self.assertEqual(overview['returns'][0]['count'],1)
        self.assertEqual(self.request('/api/rafchu/sales-export')['sales'],[])

    def test_shared_origin_existing_owner_and_phone_access(self):
        with patch.dict('os.environ',{'RAFCHU_REGISTER_DB':str(self.path),'RAFCHU_REGISTER_ORIGIN':'https://register.example.test'}):
            app=shared_store.create_app()
            remote=Client(app)
            self.assertTrue(app.secure)
            self.assertFalse(app.local)
            self.assertEqual(remote.call('/api/setup',dict(name='New owner',password='Another private fixture'))[0],403)
            self.assertEqual(remote.call('/sell-trade')[0],200)
            result=remote.call('/api/login',dict(name='Test operator',password='Temporary isolated account'))
            self.assertEqual(result[0],200)
            self.assertEqual(remote.call('/api/rafchu/register-id'),self.client.call('/api/rafchu/register-id'))
            self.assertEqual(remote.call('/api/state')[0],200)
            with patch.dict('os.environ',{'RAFCHU_REGISTER_ORIGIN':'http://public.example.test'}):
                with self.assertRaises(ValueError): shared_store.create_app()
            with patch.dict('os.environ',{'RAFCHU_REGISTER_DB':str(self.folder/'new.sqlite3')}):
                with self.assertRaises(ValueError): shared_store.create_app()

    def test_separate_daily_camera_and_artwork_allowances(self):
        with closing(ledger.connect(self.path)) as db, patch.dict('os.environ',{},clear=True):
            self.assertEqual(artwork_review.photo_allowance(db)['daily_limit'],1000)
            artwork_review.reserve_checker_scan(db)
            self.assertEqual(artwork_review.photo_allowance(db)['remaining_today'],999)
            self.assertEqual(artwork_review._remaining(db,0),(20,20))


if __name__ == '__main__':
    unittest.main()
