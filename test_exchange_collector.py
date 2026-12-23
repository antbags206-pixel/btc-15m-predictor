import csv, tempfile, unittest
from datetime import datetime, timezone
from pathlib import Path
from exchange_collector import collect, parse, SOURCES

class CollectorTest(unittest.TestCase):
    def test_parse_and_dedupe(self):
        fixtures = {
            SOURCES["coinbase"]: {"price":"100","bid":"99","ask":"101","volume":"123"},
            SOURCES["kraken"]: {"error":[],"result":{"XXBTZUSD":{"c":["100"],"b":["99"],"a":["101"],"v":["1","123"]}}},
            SOURCES["binance_us"]: {"symbol":"BTCUSD","lastPrice":"100","bidPrice":"99","askPrice":"101","volume":"123"}
        }
        def get(url):
            if url == SOURCES["binance_us"]:
                raise TimeoutError()
            return fixtures[url]
        self.assertEqual(parse("binance_us", fixtures[SOURCES["binance_us"]])["mid_usd"],100)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"data.csv"
            now = datetime(2026,12,23,14,0,tzinfo=timezone.utc)
            rows = collect(path,get,now)
            self.assertEqual([r["status"] for r in rows],["ok","ok","error"])
            self.assertEqual(rows[0]["spread_bps"],200)
            self.assertEqual(collect(path,get,now),[])
            with path.open() as stream:
                self.assertEqual(len(list(csv.DictReader(stream))),3)

if __name__ == "__main__":
    unittest.main()
