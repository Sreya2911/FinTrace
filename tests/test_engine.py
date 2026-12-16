import unittest
from engine import simulate
class EngineTests(unittest.TestCase):
    def test_late_financially_matched(self):
        r=simulate(); self.assertEqual(r['selected'],'A'); self.assertEqual(r['reconciliation']['financial'],'matched'); self.assertEqual(r['reconciliation']['intent_status'],'violated'); self.assertIn('Gateway B',r['recommendation']); self.assertFalse(r['replay'][-1]['eligible'])
    def test_shortfall(self):
        r=simulate('short'); self.assertEqual(r['reconciliation']['financial'],'mismatch'); self.assertEqual(r['execution']['credit'],95000)
    def test_unknown_never_retries(self):
        r=simulate('unknown'); self.assertIn('HOLD',r['recommendation']); self.assertIsNone(r['execution']['debit'])
    def test_blocked(self):
        r=simulate('blocked'); self.assertEqual(r['authorization']['status'],'blocked'); self.assertIsNone(r['execution']); self.assertEqual(r['replay'],[])
    def test_normal(self): self.assertEqual(simulate('normal')['reconciliation']['intent_status'],'satisfied')
    def test_fee(self): self.assertEqual(simulate('fee')['reconciliation']['intent_status'],'violated')
    def test_no_route(self): self.assertIsNone(simulate(max_debit=100500)['selected'])
    def test_no_alternative(self): self.assertIn('No safe alternative',simulate(max_debit=101000)['recommendation'])
    def test_determinism(self): self.assertEqual(simulate(),simulate())
    def test_bad_input(self):
        with self.assertRaises(ValueError): simulate(amount=-1)
if __name__=='__main__': unittest.main()
