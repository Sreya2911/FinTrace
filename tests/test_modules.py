import unittest, tempfile
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from spendcontrol import authorize
from payroute import candidates
from payreconcile import reconcile_csv
from engine import simulate, PROVIDERS
import app
INTENT={'recipient':'Supplier One','amount':100000,'max_debit':102000,'deadline':24}
ROOT=Path(__file__).resolve().parents[1]
class ModuleTests(unittest.TestCase):
    def test_auth_changed_amount(self): self.assertEqual(authorize(INTENT,{'recipient':'Supplier One','amount':100001})['status'],'blocked')
    def test_auth_invalid(self):
        with self.assertRaises(ValueError): authorize({**INTENT,'deadline':0},{})
    def test_custom_recipient(self): self.assertEqual(simulate(recipient='Store X')['execution']['recipient'],'Store X')
    def test_outage(self): self.assertEqual(simulate('outage')['selected'],'B')
    def test_recipient_mismatch(self): self.assertEqual(simulate('recipient')['reconciliation']['intent_status'],'violated')
    def test_route_duplicate_id(self):
        with self.assertRaises(ValueError): candidates(INTENT,[PROVIDERS[0],PROVIDERS[0]])
    def test_route_budget(self): self.assertFalse(candidates(INTENT,PROVIDERS)[-1]['eligible'])
    def test_csv_examples(self):
        r = reconcile_csv(
            (ROOT / 'samples/gateway.csv').read_text(),
            (ROOT / 'samples/settlement.csv').read_text(),
            (ROOT / 'samples/approved-intent.csv').read_text(),
        )
        self.assertEqual(r['summary'], {'total':6,'matched':2,'exceptions':5,'intent_violations':2})
        self.assertEqual([x['financial'] for x in r['rows']], ['matched','matched','mismatch','missing','duplicate','orphan'])
    def test_bad_csv(self):
        with self.assertRaises(ValueError): reconcile_csv('wrong,header\n1,2','')
    def test_bad_money(self):
        with self.assertRaises(ValueError): reconcile_csv('reference,recipient,expected_credit,expected_debit,max_debit,deadline_hours\na,b,1.001,1,1,2','')
class PersistenceTests(unittest.TestCase):
    def setUp(self): self.temp=tempfile.TemporaryDirectory(); self.old=app.DB; app.DB=Path(self.temp.name)/'test.db'; self.data={'scenario':'late','amount':100000,'max_debit':102000,'deadline':24,'request_key':'same'}
    def tearDown(self): app.DB=self.old; self.temp.cleanup()
    def test_idempotency(self):
        first=app.save_simulation(self.data); second=app.save_simulation(self.data); self.assertEqual(first['run_id'],second['run_id']); self.assertTrue(second['reused'])
        with self.assertRaises(ValueError): app.save_simulation({**self.data,'deadline':25})
    def test_concurrent_same_key(self):
        with app.connect(): pass
        with ThreadPoolExecutor(max_workers=4) as ex: results=list(ex.map(app.save_simulation,[self.data]*4))
        self.assertEqual(len({r['run_id'] for r in results}),1); self.assertEqual(sum(not r['reused'] for r in results),1)
    def test_audit(self): self.assertEqual(app.save_simulation(self.data)['audit'][-1]['stage'],'PayReplay')
