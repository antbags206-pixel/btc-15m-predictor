import csv
import io
import textwrap
import unittest
from pathlib import Path
from datetime import datetime, timezone


class TimingTest(unittest.TestCase):
    def test_delayed_run_and_missing_candle(self):
        source = Path(".github/workflows/btc-tracker.yml").read_text()
        script = textwrap.dedent(source.split("<<'PY'\n")[1].split("\n          PY")[0])
        code = {}
        exec(script.split("rows = []")[0], code)
        rows = [dict(status="pending", created_utc=f"2027-01-01T00:00:{s}+00:00",
                     target_utc=f"2027-01-01T00:15:{s}+00:00", starting_price="100",
                     predicted_price="101") for s in ("00", "08.123")]
        end = datetime(2027, 1, 1, 0, 15, tzinfo=timezone.utc)
        class Clock(datetime):
            @classmethod
            def now(cls, tz):
                return cls(2027, 1, 1, 0, 20, tzinfo=tz)
        code.update(rows=rows, datetime=Clock, get_candles=lambda *_: [])
        loop = "for pending in rows:" + script.split("for pending in rows:")[1].split("with open(FILE")[0]
        exec(loop, code)
        self.assertEqual([r["status"] for r in rows], ["pending"]*2)
        code["get_candles"] = lambda *_: [[end.timestamp(),0,0,0,90],
                                          [end.timestamp()-60,0,0,0,101]]
        exec(loop, code)
        for row in rows:
            self.assertEqual(row["price_utc"], end.isoformat())
            self.assertEqual(row["direction_correct"], "True")
            self.assertLessEqual(float(row["price_horizon_min"]), 15)
        self.assertEqual(rows[0]["check_delay_sec"], "300.0")
        self.assertEqual(rows[1]["check_delay_sec"], "291.88")
        csv.DictWriter(io.StringIO(), fieldnames=code["columns"]).writerows(rows)
