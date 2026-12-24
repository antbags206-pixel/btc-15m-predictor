import unittest
from datetime import datetime, timezone
from exchange_comparison import compare, forecast
from research_signal import transition, evaluate_signal


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        self.quotes = [dict(slot_utc=iso(300), observed_utc=iso(306),
                            source=source, pair="BTC/USD", status="ok",
                            bid_usd=p-1, ask_usd=p+1)
                       for source, p in zip(("coinbase", "kraken", "binance_us"), (99, 100, 150))]

    def test_median_and_no_lookahead(self):
        row = dict(created_utc=iso(606), starting_price=104, predicted_price=112,
                   actual_price=107, status="completed")
        future = [dict(q, slot_utc=iso(600), observed_utc=iso(607)) for q in self.quotes]
        self.assertEqual(list(compare([row], self.quotes + future)), [(606,104,112,105,107)])
        self.assertEqual(list(compare([row], future)), [])

    def test_reject_incomplete_duplicate_stale_and_invalid(self):
        for change in [dict(source="kraken"), dict(observed_utc=iso(607)),
                       dict(status="error"), dict(bid_usd=200), dict(ask_usd="nan")]:
            self.assertIsNone(forecast(104, 606, [dict(self.quotes[0], **change)] + self.quotes[1:]))
        self.assertIsNone(forecast(104, 606, self.quotes[:2]))
        self.assertIsNone(forecast(104, 680, self.quotes))

    def test_alert_names_new_leader_and_clears_on_recovery(self):
        now = datetime.now(timezone.utc)
        for side, other in (("UP", "DOWN"), ("DOWN", "UP")):
            watch = dict(watch=side, leader=side)
            state, _ = transition(None, "a", watch, now)
            state, event = transition(state, "a", dict(watch=None, leader=other), now)
            self.assertIn(f"{side} → {other}", event)
            state, _ = transition(state, "a", watch, now)
            self.assertIsNone(state["last_event"])
        tied = evaluate_signal(.9, {"UP":.6,"DOWN":.4}, .7, .05, 100, 100)
        self.assertIsNone(tied["watch"])
        self.assertEqual(tied["leader"], "TIED")
