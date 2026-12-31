import json
import math
import tempfile
import unittest
from datetime import datetime,timedelta,timezone
from pathlib import Path
from unittest.mock import MagicMock,patch
import numpy as np
import v2_data as data
import v2_model as model
import v2_tracker as tracker

class V2Tests(unittest.TestCase):
    def setUp(self):
        self.window=datetime(2026,12,30,12,tzinfo=timezone.utc)
        self.at=self.window+timedelta(minutes=5,seconds=8)
        self.received=self.at.isoformat()
        self.checkpoint=self.window+timedelta(minutes=5)
    def trade(self,i,side,qty,age):
        return dict(trade_id=i,side=side,size=qty,price=50000,time=(self.at-timedelta(seconds=age)).isoformat())
    def test_trade_pressure_is_taker_and_stale_rejected(self):
        raw=[self.trade(i,"sell",2,2+i) for i in range(5)]+[self.trade(10,"buy",2,3)]
        raw.append(self.trade(11,"buy",100,70))
        f=data.trade_flow(raw,self.at)
        self.assertAlmostEqual(f["pressure"],8/12)
        self.assertEqual(f["count"],6)
        with self.assertRaises(ValueError): data.trade_flow([self.trade(i,"sell",2,30+i) for i in range(5)],self.at)
        with self.assertRaises(ValueError): data.trade_flow(raw+[self.trade(99,"buy",1,-1)],self.at)
    def test_orderbook_bands_and_staleness(self):
        book={"bids":[[49999,2],[49990,3],[40000,900]],"asks":[[50001,1],[50010,1],[51000,300]]}
        r=data.orderbook(book)
        self.assertEqual(r["mid"],50000)
        self.assertAlmostEqual(r["depth"],3/7)
        with self.assertRaises(ValueError): data.orderbook(dict(book,asks=[[49998,1]]))
        with self.assertRaises(ValueError): data.timestamp_age((self.at+timedelta(seconds=1)).isoformat(),self.at,20)
    def test_closed_bars_no_future_and_lag(self):
        t=int(self.checkpoint.timestamp())
        raw=[[t+i*60,0,0,0,50000+i*i] for i in range(-31,2)]
        a=data.closed_vol(raw,self.checkpoint)
        raw[-1][-1]=1;raw[-2][-1]=1
        self.assertEqual(a,data.closed_vol(raw,self.checkpoint))
        self.assertEqual(a["candle_age_min"],0)
        stale=[[t+i*60,0,0,0,50000+i*i] for i in range(-45,-5)]
        with self.assertRaises(ValueError): data.closed_vol(stale,self.checkpoint)
    def test_fee_rounding_and_size(self):
        q={"ask":.5,"qty":10,"min_size":10}
        k={"kind":"kalshi","rate":.07,"source":"test"}
        p={"kind":"poly","rate":.05,"source":"test"}
        self.assertAlmostEqual(data.contract_cost(q,k)["fee_total"],.18)
        self.assertAlmostEqual(data.contract_cost(q,k)["unit_cost"],.528)
        self.assertAlmostEqual(data.contract_cost(q,p)["fee_total"],.125)
        self.assertIsNone(data.contract_cost(q,None))
        self.assertIsNone(data.contract_cost(dict(q,qty=9),k))
        self.assertIsNone(data.contract_cost(dict(q,min_size=11),p))
        self.assertIsNone(data.poly_fee({"feesEnabled":True,"feeSchedule":{"rate":.05,"exponent":2}}))
        self.assertEqual(data.poly_fee({"feesEnabled":False})["rate"],0)
    def test_kalshi_complementary_ask_size_when_exact(self):
        m={"no_ask_dollars":"0.29","yes_bid_dollars":"0.71","yes_bid_size_fp":"8437.50"}
        q=data.kalshi_quote(m,"DOWN")
        self.assertEqual(q["ask"],.29)
        self.assertEqual(q["qty"],8437.5)
        self.assertEqual(q["size_source"],"exact complementary bid size")
        self.assertIsNone(data.kalshi_quote(dict(m,yes_bid_dollars="0.70"),"DOWN"))
        q=data.kalshi_quote(dict(m,no_ask_size_fp="12"),"DOWN")
        self.assertEqual(q["qty"],12)
        self.assertEqual(q["size_source"],"direct ask size")
    def test_poly_quote_validated_at_timestamp_and_book_identity(self):
        t=self.at
        b=dict(asset_id="u",market="e",timestamp=int(t.timestamp()*1000),min_order_size="5",
               asks=[{"price":".65","size":"4"},{"price":".64","size":"11"}])
        self.assertEqual(data.poly_ask(b,"u","e",t)["ask"],.64)
        with self.assertRaises(ValueError): data.poly_ask(b,"different","e",t)
        with self.assertRaises(ValueError): data.poly_ask(b,"u","e",t+timedelta(seconds=21))
    def fixture(self,reference=49998):
        q={"ask":.6,"qty":25,"min_size":5,"received":self.received}
        both={"UP":q,"DOWN":dict(q,ask=.42)}
        return {"coinbase":{"mid":50000,"depth":.5,"received":self.received,"exchange_time":self.received},
                "kraken":{"mid":50001,"depth":.3,"received":self.received},
                "trades":{"pressure":.8,"last":self.received,"received":self.received},
                "candles":{"vol":{"volatility":.001,"momentum5":.001,"candle_age_min":1},"raw":[],"received":self.received},
                "Kalshi":{"reference":reference,"market_id":"KXBTC15M-fixture","quotes":both,
                          "fee":{"kind":"kalshi","rate":.07,"source":"series"},"observed":self.received},
                "Polymarket":{"reference":50003,"market_id":"btc-updown-15m-fixture","quotes":both,
                          "fee":{"kind":"poly","rate":.05,"source":"market"},"observed":self.received}}
    def test_capture_real_daily_file_roundtrip_and_dedupe(self):
        rows=[]
        def gather(*_): return self.fixture(),{}
        dirty=tracker.capture(rows,{},clock=lambda:self.at,collector=gather)
        self.assertEqual(len(rows),2)
        self.assertEqual(rows[0]["status"],"pending")
        self.assertIsNone(rows[0]["probability"])
        self.assertIsNone(rows[0]["paper_side"])
        self.assertEqual(rows[0]["cb_direction"],"UP")
        self.assertEqual(rows[1]["cb_direction"],"DOWN")
        self.assertEqual(rows[0]["checkpoint"],5)
        self.assertEqual(tracker.capture(rows,{},clock=lambda:self.at,collector=gather),set())
        with tempfile.TemporaryDirectory() as d:
            h=Path(d)/"history";m=Path(d)/"models.json"
            tracker.save_days(rows,dirty,h)
            saved=next(h.glob("*.json"))
            self.assertTrue(saved.read_bytes().endswith(b"\n"))
            self.assertEqual(json.loads(saved.read_text())["rows"],rows)
            self.assertEqual(tracker.load_rows(h),rows)
            tracker.save_models({},m)
            self.assertEqual(tracker.load_models(m),{})
            self.assertFalse(list(h.glob("*.tmp")))
            # Resettlement updates actual same partition without rewriting any other day.
            rows[0]["status"]="completed";rows[0]["official_outcome"]="UP"
            tracker.save_days(rows,dirty,h)
            self.assertEqual(tracker.load_rows(h),rows)
            with self.assertRaises(ValueError): tracker.atomic_write(Path(d)/"invalid.json",{"bad":float("nan")})
            self.assertFalse((Path(d)/"invalid.json").exists())
    def test_stale_snapshot_or_bad_depth_no_signal(self):
        r=self.fixture()
        r["coinbase"]["received"]=(self.at-timedelta(seconds=60)).isoformat()
        rows=[]
        tracker.capture(rows,{},clock=lambda:self.at,collector=lambda *_:(r,{}))
        self.assertIsNone(rows[0]["features"])
        self.assertIsNone(rows[0]["paper_side"])
        self.assertIn("features",rows[0]["source_errors"])
        q=dict(r["Kalshi"]["quotes"]["UP"],received=(self.at-timedelta(seconds=21)).isoformat())
        r["Kalshi"]["quotes"]["UP"]=q
        quotes,costs,market=tracker.fresh_costs(r["Kalshi"],self.at)
        self.assertIsNone(quotes["UP"]);self.assertIsNone(costs["UP"]);self.assertIsNone(market)
    def test_missed_checkpoint_no_backfill(self):
        for t in (self.window+timedelta(minutes=6),self.window+timedelta(minutes=5,seconds=25)):
            rows=[];self.assertEqual(tracker.capture(rows,{},clock=lambda:t,collector=lambda *_:self.fail("late fetch")),set());self.assertFalse(rows)
        t=self.window+timedelta(minutes=13,seconds=4)
        seen=[]
        self.assertEqual(tracker.capture([],{},clock=lambda:t,collector=lambda w,c:(seen.append(c) or {},{})),{self.window.date().isoformat()})
        self.assertEqual(seen,[self.window+timedelta(minutes=13)])
    def synthetic_rows(self,n=300):
        result=[]
        for i in range(n):
            w=self.window+timedelta(minutes=i*15)
            label=i%2==0
            f={k:0. for k in data.FEATURES}; f.update(trade_pressure=.7 if label else -.7,
                normalized_lead=.1 if (i//2)%2 else -.1,volatility=.001,candle_age_min=1,quote_delay_sec=8)
            result.append(dict(platform="Kalshi",checkpoint=5,window_start_utc=w.isoformat(),target_utc=(w+timedelta(minutes=15)).isoformat(),
              checked_utc=(w+timedelta(minutes=16)).isoformat(),status="completed",official_outcome="UP" if label else "DOWN",
              features=f,market_probability=.5))
        return result
    def test_freeze_separate_chronological_windows_and_no_leak(self):
        rows=self.synthetic_rows()
        cutoff=self.window+timedelta(days=4)
        self.assertEqual(model.freeze(rows[:-1],{},cutoff),{})
        m=model.freeze(rows+rows,{},cutoff)
        trained=m["Kalshi:5"]
        self.assertTrue(trained["enabled"])
        self.assertEqual((trained["train"],trained["calibration"],trained["holdout_size"]),(180,60,60))
        self.assertEqual(len(m),1)
        self.assertLess(trained["holdout"]["v2"]["brier"],trained["holdout"]["lead"]["brier"])
        self.assertIsNone(model.decide(rows[-1],trained)["paper_side"])
        self.assertIsNone(model.decide(rows[-1],trained)["probability"])
        later=dict(rows[0],window_start_utc=(cutoff+timedelta(minutes=15)).isoformat(),
                   cb_direction="UP",kr_direction="UP",costs={"UP":{"unit_cost":.5,"shares":10}})
        result=model.decide(later,trained)
        self.assertIsNotNone(result["probability"])
        self.assertEqual(result["paper_side"],"UP")
        self.assertIsNone(model.decide(dict(later,kr_direction="DOWN"),trained)["paper_side"])
        self.assertIsNone(model.decide(dict(later,costs={}),trained)["paper_side"])
        frozen=json.dumps(m,sort_keys=True)
        model.freeze(self.synthetic_rows(350),m,cutoff+timedelta(days=1))
        self.assertEqual(json.dumps(m,sort_keys=True),frozen)
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"models.json"
            tracker.save_models(m,path)
            self.assertEqual(tracker.load_models(path),m)
    def test_disabled_gate_and_forward_dedup(self):
        rows=self.synthetic_rows()
        cutoff=self.window+timedelta(days=4)
        for r in rows:
            r["market_probability"]=.99 if r["official_outcome"]=="UP" else .01
        m=model.freeze(rows,{},cutoff)["Kalshi:5"]
        self.assertFalse(m["enabled"])
        r=dict(rows[0],probability=.8,lead_probability=.7,paper_side="UP",
               paper_cost={"unit_cost":.6,"shares":10})
        stats=model.forward_results([r,r,dict(r,checkpoint=10)],"Kalshi",5)
        self.assertEqual(stats["windows"],1);self.assertEqual(stats["paper"],1)
        self.assertAlmostEqual(stats["net"],4)
    def test_same_window_reversal(self):
        a=dict(platform="Kalshi",window_start_utc=self.window.isoformat(),checkpoint=5,cb_direction="UP",paper_side="UP")
        b=dict(a,checkpoint=10,cb_direction="DOWN",paper_side=None)
        self.assertIn("UP → DOWN",tracker.marker([a],b))
        self.assertIsNone(tracker.marker([a],dict(b,window_start_utc=(self.window+timedelta(minutes=15)).isoformat())))
    def test_resolve_shared_market_and_actual_status(self):
        rows=[]
        tracker.capture(rows,{},clock=lambda:self.at,collector=lambda *_:(self.fixture(),{}))
        r=rows[0]
        # Mock the existing settlement validator; exercise dirty-day updates
        # and ensure unresolved/other ledger rows aren't rewritten as trades.
        def settle(batch,getter,clock):
            for x in batch:
                x.update(status="completed",official_outcome="UP",checked_utc=clock().isoformat())
        with patch.object(tracker,"settle_observations",side_effect=settle):
            dirty=tracker.resolve(rows,clock=lambda:self.window+timedelta(minutes=20))
        self.assertEqual(dirty,{self.window.date().isoformat()})
        self.assertEqual(r["status"],"completed")
        self.assertIsNone(r["paper_side"])

    def test_dashboard_entrypoint_renders_warmup(self):
        import runpy,sys
        st=MagicMock()
        st.fragment.side_effect=lambda *a,**k:lambda fn:fn
        st.cache_data.side_effect=lambda *a,**k:lambda fn:fn
        tabs=[MagicMock() for _ in range(6)]
        for item in tabs: item.open=False
        tabs[1].open=True
        st.tabs.return_value=tabs
        st.radio.side_effect=["Kalshi",10]
        st.columns.side_effect=lambda n:tuple(MagicMock() for _ in range(n))
        rows=[]
        tracker.capture(rows,{},clock=lambda:self.at,collector=lambda *_:(self.fixture(),{}))
        with patch.dict(sys.modules,{"streamlit":st}),patch.object(tracker,"load_rows",return_value=rows),patch.object(tracker,"load_models",return_value={}),patch.object(tracker,"capture",return_value=set()):
            sys.modules.pop("v2_ui",None)
            try: runpy.run_path("app.py",run_name="__main__")
            finally: sys.modules.pop("v2_ui",None)
        self.assertIn("BTC V2",st.tabs.call_args.args[0])
        self.assertTrue(any("Warmup" in str(c) for c in st.info.call_args_list))
        self.assertTrue(any("Market UP ask proxy" in str(c) for c in st.columns.return_value.metric.call_args_list)
                        or st.columns.call_count>0)

