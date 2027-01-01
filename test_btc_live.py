import unittest
from datetime import datetime, timedelta, timezone
from btc_live import forecast


class LiveTest(unittest.TestCase):
    def setUp(self):
        self.window = datetime(2027, 1, 1, tzinfo=timezone.utc)
        self.stamp = self.window + timedelta(minutes=3)
        self.data = {"target":100, "open":101,
                     "Coinbase":{"mid":100.5,"received":self.stamp.isoformat()}}

    def call(self, rows=()):
        return forecast(self.data, rows, self.window, self.stamp)

    def test_no_quote_or_model(self):
        self.assertEqual(self.call()[0], "UP")
        self.data["Coinbase"]["mid"] = 99
        self.assertEqual(self.call()[0], "DOWN")

    def test_reference_fallback(self):
        del self.data["target"]
        row = {"official_open":100, "window_start_utc":self.window.isoformat()}
        self.assertEqual(self.call([row])[:4], ("UP",100.5,100,False))
        row["window_start_utc"] = (self.window-timedelta(minutes=15)).isoformat()
        self.assertEqual(self.call([row])[:4], ("DOWN",100.5,101,True))

    def test_stale_feed_and_rollover(self):
        self.data["Coinbase"]["exchange_time"] = self.window.isoformat()
        self.assertIsNone(self.call())
        self.data["Kraken"] = {"mid":99,"received":self.stamp.isoformat()}
        self.assertEqual(self.call()[-1], "Kraken")
        self.stamp += timedelta(minutes=12)
        self.data["Kraken"]["received"] = self.stamp.isoformat()
        self.assertIsNone(self.call())
