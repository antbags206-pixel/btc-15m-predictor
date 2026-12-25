import unittest
from lab_paper import *
from strategy_lab import screen

class TestLab(unittest.TestCase):
    def setUp(self):
        self.time = dt('2026-12-25T00:10:08+00:00')
        self.window = floor_window(self.time)
        self.snap = dict(window=self.window.isoformat(),quote_at=self.time.isoformat(),
                         platform='Kalshi',reference=100,asks={'UP':.6,'DOWN':.41},market_id='fixture')
        self.report = json.loads(REPORT.read_text())
        self.raw = [[int(self.window.timestamp())+i*60,109+i/10,111+i/10,110+i/10,110+i/10,1]
                    for i in range(-60,12)]
        self.rows = []
    def capture(self):
        record(self.rows,self.report,bars(self.raw),self.snap,10,lambda:self.time)
    def test_no_future(self):
        self.capture()
        expected = self.rows.pop()
        self.raw = self.raw[:-2]
        self.capture()
        self.capture()
        self.assertEqual(self.rows,[expected])
        self.raw.pop()
        self.rows.clear()
        with self.assertRaises(ValueError): self.capture()
    def test_gates(self):
        for ask,reason in [(None,'no quote'),(.99,'price')]:
            self.snap['asks']['UP'] = ask
            self.capture()
            self.assertEqual(self.rows.pop()['calls']['M10-1']['action'],reason)
        self.time+=timedelta(seconds=60)
        with self.assertRaises(ValueError): self.capture()
    def test_paper(self):
        self.capture()
        self.assertFalse(scores(self.rows))
        r = self.rows[0]
        r.update(status='completed',official_outcome='UP')
        s = scores([r,dict(r,official_outcome='DOWN'),dict(r,status='reference_revised')])
        x = s['Kalshi','M10-1']
        self.assertEqual(x['n'],2)
        self.assertAlmostEqual(x['net'],-.26)
        self.assertAlmostEqual(x['drawdown'],.63)
    def test_screen(self):
        with self.assertRaises(ValueError): screen(self.raw,0,900)
