import unittest
from datetime import datetime, timezone

import weather_scan as wx


class WeatherTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 24, 17, tzinfo=timezone.utc)
        self.row = {
            "Outcome": "-1°C",
            "Bid": 0.53,
            "Ask": 0.55,
            "Fee rate": 0.05,
            "Updated": self.now.isoformat(),
            "Open": True,
            "Station": "ZBAA",
            "Kind": "High",
            "Day": "2026-12-26",
        }

    def test_two_models_and_fee(self):
        result = wx.score(self.row, [-4] * 31, [-4] * 51, self.now)
        self.assertEqual(result["Side"], "No")
        self.assertEqual(result["Ask ¢"], 47)
        self.assertEqual(result["Stress (pt)"], 51.8)
        self.assertLess(
            wx.score(self.row, [-4] * 31, [-1] * 51, self.now)["Stress (pt)"], 0
        )

    def test_rounding(self):
        for label, value in [
            ("-1°C", -1.5),
            ("68°F to 69°F", 20),
            ("0°C or below", -2),
            ("32°F or higher", 1),
        ]:
            result = wx.score(
                dict(self.row, Outcome=label, Bid=0.38, Ask=0.40),
                [value] * 31,
                [value] * 51,
                self.now,
            )
            self.assertEqual(result["Side"], "Yes")
            self.assertEqual(result["GFS %"], 100)

    def test_bad_quotes(self):
        for change in [
            {"Open": False},
            {"Fee rate": None},
            {"Bid": 0.1},
            {"Ask": 0.53},
            {"Updated": "2026-12-24T16:44:00Z"},
            {"Outcome": "snow"},
        ]:
            self.assertIsNone(
                wx.score({**self.row, **change}, [2] * 31, [2] * 51, self.now)
            )
        self.assertIsNone(wx.score(self.row, [2] * 31, [2] * 19, self.now))

    def test_local_day_and_missing_hours(self):
        day = self.row["Day"]
        hours = {"time": [f"{day}T{i:02d}:00" for i in range(24)]}
        hours.update({f"temperature_2m_member{i}": [-5] * 23 + [-3] for i in range(20)})
        model = {
            "hourly": hours,
            "hourly_units": {"temperature_2m": "°C"},
            "timezone": "Asia/Shanghai",
        }
        data = {"ZBAA": model}
        self.assertEqual(wx.samples(model, day, "Low"), [-5] * 20)
        self.assertEqual(len(wx.analyze([self.row], data, data, self.now)), 1)
        self.assertFalse(wx.analyze([self.row], data, {}, self.now))
        later = self.now.replace(day=25)
        self.assertFalse(
            wx.analyze([dict(self.row, Updated=later.isoformat())], data, data, later)
        )
        hours["time"][0] = hours["time"][1]
        self.assertFalse(wx.samples(model, day, "High"))

    def test_all_pages(self):
        def page(url, **kw):
            second = kw.get("after_cursor") == "next"
            event = {
                "slug": "rain",
                "title": "Rain",
                "markets": [
                    {"id": n, "active": True} for n in ([1, 2] if second else [1])
                ],
            }
            return {"events": [event], "next_cursor": None if second else "next"}

        self.assertEqual([r["ID"] for r in wx.discover(page)], ["1", "2"])
        with self.assertRaises(ValueError):
            wx.discover(lambda *a, **kw: {"events": [], "next_cursor": "same"})

    def test_live_book(self):
        row = dict(self.row, Side="No", Tokens=["yes", "no"], Condition="m")
        book = {
            "asset_id": "no",
            "market": "m",
            "timestamp": 100000,
            "asks": [{"price": 0.6, "size": 20}, {"price": 0.47, "size": 40}],
        }

        def check(ts):
            return wx.check_book(
                row,
                lambda url, token_id: book,
                lambda: datetime.fromtimestamp(ts, timezone.utc),
            )

        self.assertEqual(check(110), (0.47, 40, 100))
        with self.assertRaises(ValueError):
            check(161)
        book["asset_id"] = "yes"
        with self.assertRaises(ValueError):
            check(110)
