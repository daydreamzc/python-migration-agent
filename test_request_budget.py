import tempfile
from pathlib import Path
import unittest
from request_budget import RequestLedger,BudgetExhausted


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.folder=tempfile.TemporaryDirectory();self.addCleanup(self.folder.cleanup)
        self.path=Path(self.folder.name)/'limits.db';self.now=1766880000.
    def ledger(self,**kw):return RequestLedger(self.path,'same-account',clock=lambda:self.now,**kw)
    def test_shared_ceiling_includes_failed_attempts(self):
        first=self.ledger(limit=3,reserve=1);other=self.ledger(limit=3,reserve=1)
        first.claim();other.claim()
        with self.assertRaises(BudgetExhausted):first.claim()
        self.assertEqual(other.snapshot()['known_attempts'],2)
    def test_batch_is_shared_between_clients(self):
        first=self.ledger(batch='batch-1',batch_limit=1);first.claim()
        with self.assertRaises(BudgetExhausted):self.ledger(batch='batch-1',batch_limit=1).claim()
        self.assertEqual(self.ledger(batch='batch-2',batch_limit=1).snapshot()['batch_used'],0)
    def test_utc_day_rollover(self):
        ledger=self.ledger(limit=2,reserve=1);ledger.claim();self.now+=86400
        self.assertEqual(ledger.snapshot()['remaining_estimate'],1)
    def test_historical_import_is_idempotent_and_ignores_local_gates(self):
        ledger=self.ledger();events=[{'sent':True,'at':'2025-12-28T00:00:00+00:00','role':'reviewer','attempt':1},
                                    {'sent':False,'at':'2025-12-28T00:00:01+00:00'}]
        self.assertEqual(ledger.import_events(events),1);self.assertEqual(ledger.import_events(events),0)
    def test_reservation_event_is_not_counted_twice(self):
        ledger=self.ledger();identifier=ledger.claim()
        self.assertEqual(ledger.import_events([{'budget_event_id':identifier,'sent':True,
            'at':'2025-12-28T00:00:00+00:00'}]),0)
        ledger.settle(identifier,{'total_tokens':45});self.assertEqual(ledger.snapshot()['reported_tokens'],45)


if __name__=='__main__':unittest.main()
