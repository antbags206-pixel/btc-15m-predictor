import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch
import test_v2
import v2_data
import v2_tracker
from v3 import assess, fresh, report


class TestV3(unittest.TestCase):
    def setUp(self):
        self.window = datetime(2026,12,30,12,tzinfo=timezone.utc)
        self.at = self.window + timedelta(minutes=10,seconds=5)
        self.raw = [[int(self.at.timestamp())-5-i*60,0,0,0,50000-i*i] for i in range(31,0,-1)]
        self.r = dict(platform="Kalshi", window_start_utc=self.window.isoformat(),
                      checkpoint=10, cb_direction="UP", kr_direction="UP", official_open=49900,
                      features=dict(momentum5=.01,cb_depth=.1,kr_depth=.3,trade_pressure=.6,candle_age_min=0),
                      probability=.90, costs={"UP":dict(ask=.83,unit_cost=.85,shares=10)},
                      market_data={"coinbase":{"mid":50000}},status="pending",
                      observed_utc=self.at.isoformat(),target_utc=(self.window+timedelta(minutes=15)).isoformat(),
                      quotes={"UP":{"received":self.at.isoformat()}})

    def call(self, prior=()):
        return assess(self.r,self.raw,self.at.replace(second=0),prior)

    def test_gates(self):
        self.assertTrue(self.call()["entry"])
        self.r["probability"] = .899
        self.assertFalse(self.call()["entry"])
        self.r["probability"] = None
        self.assertTrue(self.call()["candidate"])
        self.assertFalse(self.call()["entry"])
        self.r["probability"] = .98
        self.r["costs"]["UP"].update(ask=.87,unit_cost=.89)
        self.assertFalse(self.call()["candidate"])
        self.r["costs"]["UP"] = None
        self.assertFalse(self.call()["entry"])

    def test_conflicts(self):
        prior = dict(self.r,checkpoint=5,market_data={"coinbase":{"mid":50100}})
        self.assertIn("Lead shrinking",self.call([prior])["warnings"])
        prior["cb_direction"]="DOWN"
        self.assertIn("Lead flipped",self.call([prior])["warnings"])
        prior["platform"]="Polymarket"
        self.assertTrue(self.call([prior])["entry"])
        self.r["kr_direction"]="DOWN"
        self.assertFalse(self.call()["entry"])
        self.r["kr_direction"]="UP"
        for field in ("momentum5","trade_pressure","cb_depth","kr_depth"):
            self.r["features"][field] *= -1
            self.assertFalse(self.call()["entry"])
            self.r["features"][field] *= -1
        self.r["features"]["candle_age_min"]=1
        self.assertFalse(self.call()["entry"])

    def test_down_and_cutoff(self):
        self.raw.append([int(self.at.timestamp())-5,0,0,0,90000])
        self.assertTrue(self.call()["entry"])
        self.r.update(cb_direction="DOWN",kr_direction="DOWN",official_open=50100,
                      probability=.1,costs={"DOWN":self.r["costs"]["UP"]})
        for c in self.raw: c[4]=100000-c[4]
        for k in self.r["features"]: self.r["features"][k]*=-1
        self.assertTrue(self.call()["entry"])

    def test_expiry_and_scores(self):
        self.r["v3"]=self.call()
        self.assertTrue(fresh(self.r,self.at))
        self.assertFalse(fresh(self.r,self.at+timedelta(seconds=20)))
        self.assertEqual(report([self.r])[2]["Settled"],0)
        self.r.update(status="completed",official_outcome="UP")
        self.assertFalse(fresh(self.r,self.at))
        self.assertEqual(report([self.r])[2]["Net"],"$+1.50")
        self.r["official_outcome"]="DOWN"
        self.assertEqual(report([self.r])[2]["Net"],"$-8.50")

    def test_forward_capture(self):
        rows=[]
        for minute in (10,13):
            at=self.window+timedelta(minutes=minute,seconds=5)
            fixture=test_v2.V2Tests()
            fixture.received=at.isoformat()
            data=fixture.fixture(49900)
            raw=[ [c[0]+(minute-10)*60,*c[1:]] for c in self.raw ]
            data["candles"].update(raw=raw,vol=v2_data.closed_vol(raw,at.replace(second=0)))
            for _ in range(2):
                v2_tracker.capture(rows,{},clock=lambda:at,collector=lambda *_:(data,{}))
        self.assertEqual(len(rows),4)
        self.assertTrue(rows[0]["v3"]["candidate"])
        self.assertTrue(rows[2]["v3"]["prior"])
        self.assertFalse(any(r["v3"]["entry"] for r in rows))

    def test_comparison_arms(self):
        from v3 import trials
        self.r["probability"]=None
        self.r["v3"]=self.call()
        self.r.update(status="completed",official_outcome="UP",checkpoint=10)
        other=dict(self.r,checkpoint=13,official_outcome="DOWN")
        result=trials([self.r,other])
        self.assertEqual([r["N"] for r in result],[0,2,2,2,1,1])
        self.assertEqual(result[1]["Net $"],-7)
        self.assertEqual(result[1]["Max drawdown $"],8.5)
        self.assertEqual(result[1]["Loss streak"],1)


class BenchmarkTest(unittest.TestCase):
    def test_recheck(self):
        from v3 import benchmark, benchmark_score
        r = dict(platform="Kalshi", window_start_utc="w", checkpoint=13,
                 features=dict(normalized_lead=-1, candle_age_min=0), cb_direction="DOWN",
                 costs={"DOWN":dict(ask=.68, unit_cost=.7, shares=10)},
                 market_probability=.3, status="completed", official_outcome="DOWN")
        old = dict(r, checkpoint=10, features=dict(normalized_lead=-.5, candle_age_min=0))
        for other in [dict(old, platform="Other"), dict(old, window_start_utc="x"),
                      dict(old, checkpoint=13), dict(old, features=dict(normalized_lead=-2, candle_age_min=0)),
                      dict(old, cb_direction="UP", features=dict(normalized_lead=.5, candle_age_min=0))]:
            self.assertFalse(benchmark(r,[other])["watch"])
        r["benchmark"] = benchmark(r,[old])
        self.assertAlmostEqual(r["benchmark"]["strength"], .841345, places=5)
        score = benchmark_score([r,dict(r,status="pending")])
        self.assertEqual(score[0],1)
        self.assertEqual(score[3:],(1,3))
        self.assertAlmostEqual(score[2],.09)
        self.assertIsNone(benchmark(dict(r,features=None),[]))
        self.assertIsNone(benchmark(dict(r,costs={}),[old])["edge"])
