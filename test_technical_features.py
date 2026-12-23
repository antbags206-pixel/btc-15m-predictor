import unittest
from technical_features import calculate_features

class FeaturesTest(unittest.TestCase):
    def test_closed_only(self):
        candles=[[i*60,99+i,101+i,100+i,100+i,10] for i in range(31)]
        candles.append([31*60,1,9999,100,9000,9999])
        f=calculate_features(candles,31*60+10)
        self.assertEqual(f["rsi_14"],100)
        self.assertEqual(f["volume_vs_20m"],1)
        self.assertGreater(f["ema_9_21_gap_pct"],0)
    def test_missing_candles(self):
        with self.assertRaises(ValueError):
            calculate_features([],1900)

if __name__=="__main__":
    unittest.main()
