import unittest
from datetime import datetime,timedelta,timezone
from research_signal import (features,probability,evaluate_signal,transition,book_ask,market_snapshot,KALSHI)

class SignalTests(unittest.TestCase):
    def setUp(self):
        self.window=datetime(2026,12,23,12,0,tzinfo=timezone.utc)
        self.now=self.window+timedelta(minutes=5,seconds=10)
        self.candles=[[int(self.now.timestamp())//60*60-60-i*60,99,102,100,100+i*.03+(i%3)*.05,1] for i in range(31)]
    def test_closed_candles_only(self):
        f=features(self.candles,100,self.window,self.now)
        noisy=self.candles+[[int(self.now.timestamp())//60*60,1,1e8,100,1e8,1]]
        self.assertEqual(f,features(noisy,100,self.window,self.now))
        self.assertEqual(f["minutes_left"],10)
        with self.assertRaises(ValueError):features(self.candles[1:],100,self.window,self.now)
    def test_probability_vector(self):
        m={"features":["lead"],"weights":[2],"center":[0],"scale":[1],"intercept":0}
        self.assertAlmostEqual(probability(m,{"lead":0}),.5)
        self.assertGreater(probability(m,{"lead":.1}),.5)
    def test_probability_capped_and_out_of_range(self):
        m={"features":["lead"],"weights":[1000],"center":[0],"scale":[1],"intercept":0,"feature_ranges":{"lead":[-1,1]}}
        self.assertEqual(probability(m,{"lead":1}),.99)
        with self.assertRaises(ValueError):probability(m,{"lead":2})
    def test_price_and_probability_required(self):
        s=evaluate_signal(.8,{"UP":.67,"DOWN":.33},.7,.05,101,100)
        self.assertEqual(s["watch"],"UP")
        self.assertIsNone(evaluate_signal(.8,{"UP":.79,"DOWN":.2},.7,.05,101,100)["watch"])
        self.assertIsNone(evaluate_signal(.8,{"UP":None,"DOWN":.2},.7,.05,101,100)["watch"])
        self.assertIsNone(evaluate_signal(.8,{"UP":.6,"DOWN":.4},.7,.05,99,100)["watch"])
    def test_reversal_warning_and_rollover(self):
        up=evaluate_signal(.8,{"UP":.65,"DOWN":.35},.7,.05,101,100)
        st,a=transition(None,"window_A",up,self.now);self.assertIsNone(a)
        rev=evaluate_signal(.7,{"UP":.6,"DOWN":.4},.7,.05,99,100)
        st,a=transition(st,"window_A",rev,self.now);self.assertIn("reversal",a.lower())
        st,a=transition(st,"window_A",rev,self.now);self.assertIsNone(a)
        self.assertIsNotNone(st["last_event"])
        st,a=transition(st,"window_B",rev,self.now);self.assertIsNone(st["last_event"])
    def test_weakened_signal(self):
        s=evaluate_signal(.8,{"UP":.6,"DOWN":.4},.7,.05,101,100)
        st,_=transition(None,"window",s,self.now)
        weak=evaluate_signal(.65,{"UP":.6,"DOWN":.4},.7,.05,101,100)
        st,a=transition(st,"window",weak,self.now);self.assertIn("weakened",a)
    def test_orderbook_ask_and_staleness(self):
        b={"asset_id":"token","market":"cond","timestamp":str(int(self.now.timestamp()*1000)),
           "asks":[{"price":"0.7","size":"2"},{"price":"0.65","size":"3"},{"price":"0.4","size":"0"}]}
        self.assertEqual(book_ask(b,"token","cond",self.now),.65)
        self.assertIsNone(book_ask(b,"wrong","cond",self.now))
        self.assertIsNone(book_ask(b,"token","cond",self.now+timedelta(minutes=1)))
    def test_kalshi_quote_and_window(self):
        m={"ticker":"KXBTC15M-fixture","open_time":self.window.isoformat(),
           "close_time":(self.window+timedelta(minutes=15)).isoformat(),"strike_type":"greater_or_equal",
           "rules_primary":"sixty seconds BRTI","floor_strike":100,
           "status":"active","result":"","yes_ask_dollars":".62","no_ask_dollars":".39",
           "yes_ask_size_fp":"10","no_ask_size_fp":"10"}
        snap=market_snapshot("Kalshi",self.window,lambda *_:{"markets":[m]},lambda:self.now)
        self.assertEqual(snap["reference"],100)
        self.assertEqual(snap["asks"],{"UP":.62,"DOWN":.39})

if __name__=="__main__":unittest.main()
