import unittest
from datetime import datetime, timedelta, timezone
from quarter_hour_collector import create_forecast, settle_forecasts

class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.when = datetime(2026, 12, 23, 12, 2, 20, tzinfo=timezone.utc)
        self.now = lambda: self.when
        self.rows = []
        self.end = self.when.replace(minute=15, second=0)
    def candles(self, start, end):
        ts = int(start.timestamp()) // 60 * 60
        return [[t, 99, 110, 100, 100+(t%900)/900, 1] for t in range(ts, int(end.timestamp())+60,60)]
    def test_create_exact_target_and_dedupe(self):
        self.assertTrue(create_forecast(self.rows,self.now,self.candles,lambda:101))
        self.assertEqual(self.rows[0]["target_utc"],self.end.isoformat())
        self.assertFalse(create_forecast(self.rows,self.now,self.candles,lambda:101))
        self.assertEqual(len(self.rows),1)
        self.assertGreater(float(self.rows[0]["minutes_left"]),12)
    def test_no_future_candles(self):
        def polluted(start,end):
            result=self.candles(start,end)
            for c in result:
                if c[0]+60>self.when.timestamp():
                    c[4]=999999
            return result
        create_forecast(self.rows,self.now,self.candles,lambda:101)
        other=[]
        create_forecast(other,self.now,polluted,lambda:101)
        self.assertEqual(self.rows[0]["forecast_price"],other[0]["forecast_price"])
    def test_late_skip(self):
        self.when=self.end-timedelta(seconds=45)
        self.assertFalse(create_forecast(self.rows,self.now,self.candles,lambda:101))
    def test_settle_exact_candle_independently(self):
        create_forecast(self.rows,self.now,self.candles,lambda:101)
        self.when=self.end+timedelta(minutes=1)
        self.assertTrue(create_forecast(self.rows,self.now,self.candles,lambda:102))
        self.assertEqual(settle_forecasts(self.rows,self.now,lambda *_: []),0)
        def settle(start,end):
            return [[int(self.end.timestamp())-60,99,110,100,105,1]]
        self.assertEqual(settle_forecasts(self.rows,self.now,settle),1)
        self.assertEqual(self.rows[0]["actual_price"],"105.0")
        self.assertEqual(self.rows[1]["status"],"pending")

if __name__=="__main__": unittest.main()
