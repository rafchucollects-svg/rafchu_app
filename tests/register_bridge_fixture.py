"""Exercise the actual register ledger from the cross-runtime emulator test."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'register'))
import accounts
import ledger
import rafchu_handoff
import rafchu_return
import server

path, action = sys.argv[1:]
server.initialize(path)
actor = dict(id='test-operator', name='Test operator', role='owner')
with ledger.connect(path) as db:
    if action == 'initialize':
        result = rafchu_handoff.register_id(db)
    elif action == 'receive' or action == 'cancel':
        with accounts.transaction(db):
            result = getattr(rafchu_handoff, action)(db, actor, json.load(sys.stdin))
    elif action == 'return':
        with accounts.transaction(db):
            result = rafchu_return.release(db, actor, json.load(sys.stdin))
    elif action == 'sell':
        unit = json.load(sys.stdin)
        ledger.run(db, actor, 'sell', {'card_id': unit, 'amount_cents': 2450, 'channel': 'store',
                                      'tender_method': 'card', 'reference': 'SALE-' + unit}, 'bridge-sale-' + unit)
        result = rafchu_handoff.sales_export(db)
    else:
        raise ValueError('Unknown fixture operation')
print(json.dumps(result, ensure_ascii=False))
