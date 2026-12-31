import math
import runpy
import sys
import unittest
from datetime import datetime,timedelta,timezone
from unittest.mock import MagicMock,patch
import live_tape as t

class LiveTapeTests(unittest.TestCase):
    def setUp(self):
        self.target=datetime(2026,12,30,12,15,tzinfo=timezone.utc)
        self.final=self.target-timedelta(minutes=1)
        self.current=self.final+timedelta(seconds=25,milliseconds=400)

    def row(self,i,stamp,price=50000.,size=.001,side="SELL"):
        return dict(id=i,time=stamp.isoformat(),price=price,size=size,taker=side)

    def tape(self,rows,current=None):
        current=current or self.current
        return dict(trades=rows,observed=current.isoformat(),pages=1,unbroken=len(rows),
                    oldest=rows[0]["time"],latest=rows[-1]["time"],warning=None)

    def sampled(self,end=25):
        # Every integer second has one actual match, with a strict prior tick.
        return [self.row(i+2,self.final+timedelta(seconds=i,milliseconds=200),50000+i) for i in range(-1,end+1)]

    def test_timestamp_and_maker_inversion(self):
        raw=dict(trade_id=1,time=self.current.isoformat(),price="50000",size=".01",side="sell")
        self.assertEqual(t.parse_trade(raw,self.current)["taker"],"BUY")
        self.assertEqual(t.parse_trade(dict(raw,side="buy"),self.current)["taker"],"SELL")
        with self.assertRaises(ValueError):
            t.parse_trade(dict(raw,time=(self.current+timedelta(seconds=1)).isoformat()),self.current)
        with self.assertRaises(ValueError):t.parse_trade(dict(raw,price="nan"),self.current)

    def test_contiguous_suffix_dedupe_and_time_order(self):
        a=self.row(1,self.final);b=self.row(2,self.final+timedelta(seconds=1))
        c=self.row(4,self.final+timedelta(seconds=2));d=self.row(5,self.final+timedelta(seconds=3))
        self.assertEqual(t.contiguous_suffix([d,c,b,a,d])[0],[c,d])
        with self.assertRaises(ValueError):t.contiguous_suffix([a,dict(a,price=1)])
        self.assertEqual(t.contiguous_suffix([c,dict(d,time=a["time"])])[0],[dict(d,time=a["time"])])

    def test_actual_10_sec_ohlc_and_partial(self):
        rows=self.sampled()
        bars=t.candles10(self.tape(rows),self.current)
        self.assertEqual(len(bars),3)
        self.assertEqual((bars[0]["open"],bars[0]["high"],bars[0]["low"],bars[0]["close"]),(50000,50009,50000,50009))
        self.assertEqual(bars[0]["count"],10)
        self.assertTrue(bars[0]["complete"])
        self.assertFalse(bars[-1]["complete"])
        # No synthetic left-boundary candle when page starts mid-bucket.
        tail=rows[5:]
        self.assertEqual(len(t.candles10(self.tape(tail),self.current)),2)
        self.assertTrue(all(b["count"]>0 for b in bars))

    def test_proxy_exact_actual_one_second_closes(self):
        rows=self.sampled()
        p=t.final_minute(self.tape(rows),self.target,self.current)
        self.assertEqual((p["covered"],p["expected"],p["wall_elapsed"]),(25,25,25))
        self.assertAlmostEqual(p["average"],50012)
        self.assertFalse(p["complete"])
        self.assertAlmostEqual(t.required_remaining_mean(p,50020),(60*50020-25*50012)/35)
        # Later print at the same second can be used only as that second's close.
        earlier=self.row(100,self.final+timedelta(seconds=1,milliseconds=100),49900)
        # Actual fixture has exactly one print per second; next expiry print excluded.
        full=self.sampled(60);later=self.target+timedelta(milliseconds=400)
        p=t.final_minute(self.tape(full,later),self.target,later)
        self.assertTrue(p["complete"]);self.assertEqual(p["covered"],60)
        self.assertAlmostEqual(p["average"],50029.5)
        self.assertIsNone(t.required_remaining_mean(p,50020))

    def test_missing_second_no_average_or_fabrication(self):
        rows=self.sampled()
        # Genuine empty second with uninterrupted IDs still fails the averaging gate.
        rows=[r for i,r in enumerate(rows) if i!=7]
        rows=[dict(r,id=i+1) for i,r in enumerate(rows)]
        p=t.final_minute(self.tape(rows),self.target,self.current)
        self.assertLess(p["covered"],p["expected"])
        self.assertIsNone(p["average"])
        # True ID gap forces newest suffix only.
        rows=self.sampled();suffix,_=t.contiguous_suffix(rows[:7]+rows[8:])
        self.assertIsNone(t.final_minute(self.tape(suffix),self.target,self.current)["average"])
        self.assertIsNone(t.final_minute(self.tape(self.sampled(5),self.final+timedelta(seconds=5,milliseconds=400)),self.target,self.final+timedelta(seconds=5,milliseconds=400))["average"])

    def test_stale_tape_withholds_proxy_and_alerts(self):
        x=self.tape(self.sampled())
        future=self.current+timedelta(seconds=11)
        self.assertFalse(t.tape_fresh(x,future))
        self.assertIsNone(t.final_minute(x,self.target,future)["average"])
        self.assertEqual(t.large_matches(x,future)[0],[])
        self.assertFalse(t.tape_fresh(dict(x,latest=(future+timedelta(seconds=1)).isoformat()),future))

    def test_prior_only_adaptive_large_match_and_session_dedupe(self):
        current=self.target
        rows=[self.row(i+1,current-timedelta(seconds=80)+timedelta(seconds=i*.5),50000,.002) for i in range(156)]
        big=self.row(157,current-timedelta(seconds=1.5),50000,2,side="BUY")
        latest=self.row(158,current-timedelta(seconds=.2),50000,.001)
        tape=self.tape(rows+[big,latest],current)
        flags,status=t.large_matches(tape,current)
        self.assertEqual([a["id"] for a in flags],[157]);self.assertEqual(flags[0]["notional"],100000)
        self.assertEqual(flags[0]["threshold"],25000)
        self.assertGreaterEqual(flags[0]["baseline_count"],100)
        new,seen=t.new_alert_ids(flags,[],current)
        self.assertEqual(len(new),1);self.assertEqual(t.new_alert_ids(flags,seen,current)[0],[])
        self.assertEqual(t.new_alert_ids(flags,[],current+timedelta(seconds=20))[0],[])
        self.assertEqual(t.large_matches(self.tape([big,latest],current),current)[0],[])

    def test_bounded_pagination_stops_on_cursor_and_keeps_suffix(self):
        now=self.current
        def raw(i,age):
            return dict(trade_id=i,time=(now-timedelta(seconds=age)).isoformat(),price="50000",size=".1",side="buy")
        calls=[]
        def get(cursor):
            calls.append(cursor)
            if cursor is None:return [raw(4,1),raw(3,2)],"older"
            return [raw(3,2),raw(2,60),raw(1,90)],None
        tape=t.collect_tape(getter=get,clock=lambda:now)
        self.assertEqual(calls,[None,"older"])
        self.assertEqual([r["id"] for r in tape["trades"]],[1,2,3,4])
        self.assertEqual(tape["pages"],2)

    def test_dashboard_route_uses_live_tape_and_chart(self):
        st=MagicMock()
        st.fragment.side_effect=lambda *a,**k:lambda fn:fn
        st.cache_data.side_effect=lambda *a,**k:lambda fn:fn
        tabs=[MagicMock() for _ in range(5)]
        for item in tabs:item.open=False
        tabs[2].open=True
        st.tabs.return_value=tabs;st.radio.return_value="Kalshi";st.session_state={}
        st.columns.side_effect=lambda n:tuple(MagicMock() for _ in range(n))
        window=self.target-timedelta(minutes=15)
        panel=dict(tape=self.tape(self.sampled()),window=window.isoformat(),errors={},
                   refs={"Kalshi":{"reference":50001,"observed":self.current.isoformat(),
                                    "window":window.isoformat(),"rule":"CF Benchmarks BRTI final 60-second average"}})
        import platform_settlement_collector as settle
        with patch.dict(sys.modules,{"streamlit":st}),patch.object(t,"panel_snapshot",return_value=panel),patch.object(settle,"now",return_value=self.current):
            sys.modules.pop("live_tape_ui",None)
            try:runpy.run_path("app.py",run_name="__main__")
            finally:sys.modules.pop("live_tape_ui",None)
        self.assertIn("Live tape",st.tabs.call_args.args[0])
        self.assertTrue(st.vega_lite_chart.called)
        spec=st.vega_lite_chart.call_args.kwargs["spec"]
        self.assertEqual(len(spec["data"]["values"]),3)
        self.assertEqual(spec["layer"][-1]["data"]["values"][0]["reference"],50001)
        self.assertTrue(any("Coinbase proxy" in str(c) for c in st.markdown.call_args_list))
        self.assertTrue(any("Not official settlement" in str(c) for c in st.caption.call_args_list))
