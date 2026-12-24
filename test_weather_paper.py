import json
import unittest
from tempfile import TemporaryDirectory
from pathlib import Path
from datetime import datetime, timezone, timedelta
import weather_paper as w


class PaperTest(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 24, 17, tzinfo=timezone.utc)
        self.row = {
            "Station": "TEST",
            "Day": "2026-12-26",
            "Event": "Highest temperature in Seattle on December 26?",
            "Link": "event",
            "ID": "12",
            "Kind": "High",
            "Outcome": "50°F",
            "Side": "No",
            "Tokens": ["Y", "N"],
            "Condition": "m",
            "Fee rate": 0.01,
            "Updated": self.now.isoformat(),
            "Stress (pt)": 6,
            "Ask ¢": 50,
            "GFS %": 80,
            "ECMWF %": 85,
        }
        self.book = dict(
            asset_id="N",
            market="m",
            timestamp=self.now.timestamp() * 1000,
            min_order_size=5,
            asks=[dict(price=0.50, size=10)],
        )
        self.closed = dict(
            condition_id="m",
            closed=True,
            tokens=[
                dict(token_id="Y", outcome="Yes", price=0, winner=False),
                dict(token_id="N", outcome="No", price=1, winner=True),
            ],
        )

    def fill(self):
        return w.fill(self.row, "UTC", lambda *a, **kw: self.book, lambda: self.now)

    def test_live_filters(self):
        self.book["asks"][0]["size"] = 9
        self.assertIsNone(self.fill())
        self.book["asks"] = [dict(price=0.52, size=40)]
        self.assertIsNone(self.fill())
        self.book["timestamp"] -= 61000
        with self.assertRaises(ValueError):
            self.fill()

    def test_settlement(self):
        t = self.fill()
        self.assertEqual(t["cost"], 5.025)
        w.settle(t, lambda url: self.closed)
        self.assertEqual(t["pnl"], 4.975)
        w.settle(t, lambda url: self.fail())
        for tok in self.closed["tokens"]:
            tok.update(price=1 - tok["price"], winner=not tok["winner"])
        t = self.fill()
        w.settle(t, lambda url: self.closed)
        self.assertEqual(t["pnl"], -5.025)

    def test_unconfirmed(self):
        t = self.fill()
        self.closed["tokens"][1]["winner"] = False
        with self.assertRaises(ValueError):
            w.settle(t, lambda url: self.closed)
        self.assertIsNone(t["pnl"])
        self.closed["closed"] = False
        w.settle(t, lambda url: self.closed)
        self.assertEqual(t["status"], "Open")

    def test_retry_no_duplicates(self):
        with TemporaryDirectory() as d:
            p = Path(d) / "data"
            p.write_text('{"trades":[]}')

            def scan():
                return [self.row, self.row], {"TEST": {"timezone": "UTC"}}

            for day in [0, 0, 3, 4]:
                w.run(
                    p,
                    scan,
                    lambda *a, **kw: self.closed if day else self.book,
                    lambda: self.now + timedelta(days=day),
                )
            trades = json.loads(p.read_text())["trades"]
            self.assertEqual(len(trades), 1)
            self.assertEqual(trades[0]["status"], "Won")
