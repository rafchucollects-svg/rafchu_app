"""Only the owner's named Instinct grant can run the standard Rafchu ledger commands."""
from contextlib import closing
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest

import accounts
import bot_api
import buy_in_agents
import ledger
from server import Store
from test_rafchu_register import Client


class InstinctBusinessTest(unittest.TestCase):
    def test_scoped_business_actions_are_attributed_retryable_and_revocable(self):
        with tempfile.TemporaryDirectory() as directory:
            app = Store(Path(directory)/'register.sqlite3','http://127.0.0.1:8775')
            _, session = Client(app).call('/api/setup', {'name':'Vendor','password':'only-a-fixture-password'})
            owner = session['user']
            with closing(ledger.connect(app.db_path)) as db:
                with self.assertRaises(accounts.AppError):
                    buy_in_agents.change(db, owner, dict(action='issue',id='assistant:different',scopes=['business:write']))
                issued = buy_in_agents.change(db,owner,dict(action='issue',id='assistant:instinct',scopes=['business:write']))
            def command(action, payload, key):
                body=json.dumps(dict(action=action,payload=payload)).encode()
                env=dict(HTTP_AUTHORIZATION='Bearer '+issued['token'],CONTENT_TYPE='application/json',CONTENT_LENGTH=str(len(body)),HTTP_IDEMPOTENCY_KEY=key)
                env['wsgi.input']=BytesIO(body)
                return bot_api.dispatch(app,env,'/api/v1/business/actions','POST')
            payload=dict(name='Sample',reference='test',stock_class='used',price_cents=220,cost_cents=100)
            result=command('receive',payload,'example-receive')
            self.assertEqual(command('receive',payload,'example-receive'),result)
            with self.assertRaises(accounts.AppError):
                command('create_user',{},'example-admin')
            with closing(ledger.connect(app.db_path)) as db:
                event=db.execute("SELECT actor_id,actor_name FROM events WHERE kind='receive'").fetchone()
                self.assertEqual(tuple(event),('bot:assistant:instinct','Instinct'))
                self.assertTrue(ledger.verify_chain(db)['ok'])
                buy_in_agents.change(db,owner,dict(action='revoke',id='assistant:instinct',revision=issued['agent']['revision']))
            with self.assertRaises(accounts.AppError):
                command('receive',payload,'after-revoke')
