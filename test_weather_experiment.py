import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch
import weather_experiment as e
import weather_paper as w

UTC = timezone.utc


class ExperimentTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 24, 17, tzinfo=UTC)
        self.row = {
            "Station": "KSEA", "Day": "2026-12-25", "Kind": "High",
            "Event": "Highest temperature in Seattle on December 25?",
            "Link": "event", "ID": "12", "Outcome": "20°C or below",
            "Tokens": ["Y", "N"], "Condition": "m", "Fee rate": .01,
            "Bid": .58, "Ask": .60, "Updated": self.now.isoformat(), "Open": True,
        }
        self.model = {"timezone": "UTC", "hourly_units": {"temperature_2m": "°C"},
                      "hourly": {"time": [f'2026-12-25T{i:02d}:00' for i in range(24)]}}
        for i in range(20):
            self.model["hourly"][f"temperature_2m_member{i}"] = [15] * 24
        self.book = {"asset_id":"Y", "market":"m", "timestamp":self.now.timestamp()*1000,
                     "min_order_size":5, "asks":[{"price":.60,"size":10}]}
        self.closed = {"condition_id":"m", "closed":True,
                       "tokens":[{"token_id":"Y","outcome":"Yes","price":1,"winner":True},
                                 {"token_id":"N","outcome":"No","price":0,"winner":False}]}
        self.data = e.initial()
        self.source = ([self.row], {"KSEA": self.model}, {"KSEA": self.model}, self.now)

    def reports(self, missing=(), station="KSEA", day=25):
        return [{"icaoId":station, "metarType":"METAR",
                 "obsTime":datetime(2026,12,day,i,30,tzinfo=UTC).timestamp(),
                 "temp":float(i)} for i in range(24) if i not in missing]

    def seed(self, days=14, station="KSEA", kind="High", verified=None):
        for i in range(days):
            day = (date.fromisoformat("2026-12-23")-timedelta(days=i)).isoformat()
            self.data["snapshots"][e.key(station, kind, day)] = dict(
                station=station,kind=kind,day=day,gfs_median=14,ecmwf_median=17,
                observed=18,verified_at=(verified or self.now-timedelta(hours=1)).isoformat(),
                zone="UTC",correction=None,prior_days=0)

    def test_day_before_only_freezes_and_never_rewrites(self):
        e.freeze(*self.source, self.data["snapshots"])
        k = e.key("KSEA","High","2026-12-25")
        snap = self.data["snapshots"][k]
        self.assertIsNone(snap["correction"])
        self.assertEqual(snap["gfs_median"],15)
        self.model["hourly"]["temperature_2m_member0"] = [30]*24
        e.freeze(*self.source, self.data["snapshots"])
        self.assertEqual(self.data["snapshots"][k]["gfs"][0],15)
        e.freeze([dict(self.row, Day="2026-12-24"),dict(self.row, Day="2026-12-26")],
                 *self.source[1:], self.data["snapshots"])
        self.assertEqual(len(self.data["snapshots"]),1)

    def test_prior_only_station_kind_and_minimum(self):
        self.seed(13)
        self.seed(14,station="KLAX")
        self.seed(14,kind="Low")
        self.assertEqual(e.prior_bias(self.data["snapshots"],"KSEA","High","2026-12-25",self.now),(13,None))
        self.seed(14,verified=self.now+timedelta(seconds=1))
        self.assertEqual(e.prior_bias(self.data["snapshots"],"KSEA","High","2026-12-25",self.now),(0,None))
        self.seed(14)
        self.assertEqual(e.prior_bias(self.data["snapshots"],"KSEA","High","2026-12-25",self.now),(14,[2.,1.]))
        self.data["snapshots"]["future"] = dict(self.data["snapshots"][e.key("KSEA","High","2026-12-23")],
                                                  day="2026-12-25",observed=-50)
        self.assertEqual(e.prior_bias(self.data["snapshots"],"KSEA","High","2026-12-25",self.now),(14,[2.,1.]))

    def test_routine_metar_coverage_and_local_day(self):
        now=self.now+timedelta(days=2)
        r=self.reports()
        self.assertEqual(e.station_extreme(r,"KSEA","2026-12-25","UTC","High",now),(23.,24))
        self.assertEqual(e.station_extreme(r,"KSEA","2026-12-25","UTC","Low",now),(0.,24))
        self.assertIsNone(e.station_extreme(r,"KSEA","2026-12-25","America/Los_Angeles","High",now))
        self.assertIsNone(e.station_extreme(self.reports((8,9,10)),"KSEA","2026-12-25","UTC","High",now))
        self.assertIsNone(e.station_extreme(self.reports((0,)),"KSEA","2026-12-25","UTC","High",now))
        r[0]["metarType"]="SPECI"
        self.assertIsNone(e.station_extreme(r,"KSEA","2026-12-25","UTC","High",now))
        self.assertIsNone(e.station_extreme(self.reports(station="KLAX"),"KSEA","2026-12-25","UTC","High",now))

    def test_future_and_incomplete_obs_do_not_train_then_verify(self):
        e.freeze(*self.source,self.data["snapshots"])
        snaps=self.data["snapshots"]
        k=e.key("KSEA","High","2026-12-25")
        e.verify(snaps,self.now,lambda *a,**kw:self.fail("day incomplete"))
        self.assertIsNone(snaps[k]["observed"])
        now=self.now+timedelta(days=2)
        e.verify(snaps,now,lambda *a,**kw:self.reports((8,9,10)))
        self.assertIsNone(snaps[k]["observed"])
        e.verify(snaps,now,lambda *a,**kw:self.reports())
        self.assertEqual(snaps[k]["observed"],23.)
        self.assertNotIn("gfs",snaps[k])
        self.assertIn("gfs_median",snaps[k])

    def test_fresh_live_band_and_original_default_unchanged(self):
        e.freeze(*self.source,self.data["snapshots"])
        row=e.score_cohort([self.row],self.data["snapshots"],self.now,"price_only")[0]
        self.assertEqual(row["Side"],"Yes")
        for price,expected in [(.49,False),(.50,True),(.699,True),(.70,False)]:
            self.book["asks"][0]["price"]=price
            t=w.fill(row,"UTC",lambda *a,**kw:self.book,lambda:self.now,price_band=e.BAND)
            self.assertEqual(t is not None,expected)
        self.assertIsNotNone(w.fill(row,"UTC",lambda *a,**kw:self.book,lambda:self.now))

    def test_independent_cohort_and_dedup_and_official_settlement(self):
        self.seed(14, station="KSEA")
        e.advance(self.data,self.source,lambda *a,**kw:self.book,lambda:self.now)
        for name in e.COHORTS:
            self.assertEqual(len(self.data["trades"][name]),1)
            self.assertEqual(self.data["trades"][name][0]["status"],"Open")
        e.advance(self.data,self.source,lambda *a,**kw:self.book,lambda:self.now)
        self.assertTrue(all(len(self.data["trades"][n])==1 for n in e.COHORTS))
        def fake(url,**kw):
            return self.reports() if url==e.METAR else self.closed
        e.advance(self.data,None,fake,lambda:self.now+timedelta(days=2))
        for name in e.COHORTS:
            stats=e.summary(self.data["trades"][name])
            self.assertEqual(stats["wins"],1)
            self.assertEqual(stats["settled"],1)
            self.assertEqual(stats["open"],0)
            self.assertAlmostEqual(stats["net"],3.976)

    def test_warmup_price_only_and_no_fake_calibration(self):
        e.advance(self.data,self.source,lambda *a,**kw:self.book,lambda:self.now)
        self.assertEqual(len(self.data["trades"]["price_only"]),1)
        self.assertEqual(len(self.data["trades"]["calibrated"]),0)
        self.assertEqual(e.summary([])["roi"],None)

    def test_entrypoint_shares_scan_and_does_not_overwrite_control(self):
        def original(*,scanner):
            rows, models = scanner()
            self.assertEqual(len(rows),1)
            self.assertIn("KSEA",models)
        with patch.object(w,"raw_scan",return_value=self.source) as scan, \
             patch.object(w,"run",side_effect=original) as control, \
             patch.object(e,"run") as experiment:
            e.main()
            scan.assert_called_once()
            control.assert_called_once()
            experiment.assert_called_once_with(source=self.source)

