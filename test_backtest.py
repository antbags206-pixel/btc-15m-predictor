import unittest
import numpy as np
import pandas as pd
from backtest import construct_examples, run_models

class BacktestTests(unittest.TestCase):
    def setUp(self):
        idx = pd.date_range("2026-01-01T00:01:00Z", periods=6000, freq="min")
        rng = np.random.default_rng(81)
        p=50000*np.exp(np.cumsum(rng.normal(0,.0002,len(idx))))
        self.bars=pd.DataFrame({"low":p*.999,"high":p*1.001,"open":p,"close":p,"volume":rng.uniform(.5,4,len(idx))},index=idx)
        self.x=construct_examples(self.bars)
        self.t=self.x.index[100]
    def test_alignment_and_no_lookahead(self):
        self.assertEqual(self.x.loc[self.t,"start_price"],self.bars.loc[self.t,"close"])
        self.assertEqual(self.x.loc[self.t,"actual_price"],self.bars.loc[self.t+pd.Timedelta(minutes=15),"close"])
        changed=self.bars.copy()
        changed.loc[changed.index>self.t,["low","high","open","close"]]*=1.2
        y=construct_examples(changed)
        features=[c for c in self.x if c not in ("actual_price","target")]
        self.assertTrue(np.allclose(self.x.loc[self.t,features],y.loc[self.t,features]))
        self.assertNotEqual(self.x.loc[self.t,"target"],y.loc[self.t,"target"])
        self.assertTrue(all(t.minute%15==0 for t in self.x.index))
    def test_skip_missing(self):
        broken=self.bars.copy()
        broken.loc[self.t-pd.Timedelta(minutes=6),"close"]=np.nan
        self.assertNotIn(self.t,construct_examples(broken).index)
        broken=self.bars.copy()
        broken.loc[self.t+pd.Timedelta(minutes=6),"volume"]=np.nan
        self.assertNotIn(self.t,construct_examples(broken).index)
    def test_chronological_split(self):
        result=run_models(self.x)
        self.assertEqual(sum(x["n"] for x in result["splits"].values()),len(self.x))
        self.assertEqual(len(result["holdout"]),10)

if __name__=="__main__": unittest.main()
