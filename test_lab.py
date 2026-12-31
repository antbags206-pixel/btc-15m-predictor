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

    def test_fixed_candle_retry(self):
        requests = []
        stamp = self.time
        def clock():
            return stamp
        def wait(seconds):
            nonlocal stamp
            stamp += timedelta(seconds=seconds)
        def getter(url,params):
            requests.append(params)
            # Feed has not published the final closed minute yet; next fetch has it.
            return self.raw[:-3] if len(requests)==1 else self.raw
        def snap(venue,window):
            return dict(self.snap,quote_at=clock().isoformat(),platform=venue,window=window.isoformat())
        health = capture_checkpoint(self.rows,self.report,clock,wait,getter,snap)
        self.assertEqual(len(requests),2)
        self.assertEqual(requests[0],requests[1])
        self.assertEqual(requests[0]['end'],(self.window+timedelta(minutes=10)).isoformat())
        self.assertEqual(requests[0]['start'],(self.window-timedelta(minutes=50)).isoformat())
        self.assertEqual(len(self.rows),2)
        self.assertEqual(health['attempts'],2)
        self.assertEqual(health['venues'],{'Kalshi':'captured','Polymarket':'captured'})
        for row in self.rows:
            self.assertEqual(row['observed_utc'],stamp.isoformat())
        second = capture_checkpoint(self.rows,self.report,clock,wait,getter,snap)
        self.assertEqual(len(self.rows),2)
        self.assertEqual(second['attempts'],0)

    def test_unpublished_bar_skips_without_quote(self):
        stamp = self.time
        def clock():
            return stamp
        def wait(seconds):
            nonlocal stamp
            stamp += timedelta(seconds=seconds)
        def getter(*args):
            return self.raw[:-3]
        def surprise(*args):
            self.fail('Must not request quotes without all closed bars')
        result = capture_checkpoint(self.rows,self.report,clock,wait,getter,surprise)
        self.assertFalse(self.rows)
        self.assertGreater(result['attempts'],1)
        self.assertIn('missing 1/60',result['venues']['Kalshi'])
        self.assertLess(stamp,self.window+timedelta(minutes=11))

    def test_one_venue_unavailable_other_kept(self):
        stamp = self.time
        def clock():
            return stamp
        def wait(seconds):
            nonlocal stamp
            stamp += timedelta(seconds=seconds)
        def getter(*args):
            return self.raw
        def snap(venue,window):
            if venue=='Polymarket':
                raise ValueError('unavailable')
            return dict(self.snap,quote_at=clock().isoformat(),platform=venue,window=window.isoformat())
        result=capture_checkpoint(self.rows,self.report,clock,wait,getter,snap)
        self.assertEqual(len(self.rows),1)
        self.assertEqual(result['venues']['Kalshi'],'captured')
        self.assertIn('unavailable',result['venues']['Polymarket'])

    def test_late_slot_is_never_backfilled(self):
        late = self.time+timedelta(minutes=1)
        def surprise(*args):
            self.fail('Must not use missed checkpoint')
        result=capture_checkpoint(self.rows,self.report,lambda:late,surprise,surprise,surprise)
        self.assertIsNone(result)
        self.assertFalse(self.rows)

    def test_coverage(self):
        self.capture()
        current=self.time+timedelta(seconds=60)
        self.assertEqual(checkpoint_coverage(self.rows,'Kalshi',current),(1,192))
        self.assertEqual(checkpoint_coverage(self.rows,'Polymarket',current),(0,192))

    def test_quote_at_deadline_rejected(self):
        # Quotes returned outside the checkpoint cannot be made into paper rows.
        stamp = self.window+timedelta(minutes=10,seconds=56)
        def clock():
            return stamp
        def wait(seconds):
            nonlocal stamp
            stamp += timedelta(seconds=seconds)
        def snap(venue,window):
            return dict(self.snap,quote_at=(self.window+timedelta(minutes=11)).isoformat(),
                        platform=venue,window=window.isoformat())
        result=capture_checkpoint(self.rows,self.report,clock,wait,lambda *args:self.raw,snap)
        self.assertFalse(self.rows)
        self.assertIn('Outside quote checkpoint',result['venues']['Kalshi'])

    def test_atomic_json_roundtrip(self):
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as directory:
            for lines in (True, False):
                path = Path(directory) / 'sample.json'
                data = [{'sample': 'one'}, {'sample': 'two'}]
                atomic_write(path, data, lines=lines)
                self.assertEqual(json.loads(path.read_text()), data)
                self.assertTrue(path.read_text().endswith(chr(10)))
