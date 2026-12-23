import unittest
import numpy as np
import pandas as pd
from settlement_backtest import collect_examples,kalshi_labels,poly_labels,metrics

class HistoricalTests(unittest.TestCase):
    def setUp(self):
        self.start=pd.Timestamp("2026-12-01T00:00:00Z")
        self.end=self.start+pd.Timedelta(days=1)
        self.window=self.start+pd.Timedelta(hours=2)
        self.k={"ticker":"KXBTC15M-test","open_time":self.window.isoformat(),"close_time":(self.window+pd.Timedelta(minutes=15)).isoformat(),
                "floor_strike":100,"expiration_value":"101","result":"yes","status":"finalized","strike_type":"greater_or_equal",
                "rules_primary":"sixty seconds of BRTI","rules_secondary":""}
        slug=f"btc-updown-15m-{int(self.window.timestamp())}"
        self.p={"slug":slug,"eventStartTime":self.window.isoformat(),"endDate":(self.window+pd.Timedelta(minutes=15)).isoformat(),
                "description":"60-second Chainlink TWAP","closed":True,"resolutionStatus":"resolved","outcomes":'["Up","Down"]',"outcomePrices":'["1","0"]',
                "events":[{"slug":slug,"eventMetadata":{"priceToBeat":100,"finalPrice":101}}]}
        idx=pd.date_range(self.start-pd.Timedelta(hours=2),self.end,freq="5min")
        rng=np.random.default_rng(51);p=100*np.exp(np.cumsum(rng.normal(0,.001,len(idx))))
        self.bars=pd.DataFrame({"close":p},index=idx)
    def test_validate_platform_rules_and_outcomes(self):
        self.assertEqual(len(kalshi_labels([self.k],self.start,self.end)),1)
        self.assertEqual(len(poly_labels([self.p],self.start,self.end)),1)
        self.assertTrue(kalshi_labels([{**self.k,"result":"no"}],self.start,self.end).empty)
        self.assertTrue(poly_labels([{**self.p,"description":"Chainlink spot"}],self.start,self.end).empty)
        self.assertTrue(poly_labels([{**self.p,"outcomePrices":'["0","1"]'}],self.start,self.end).empty)
    def test_future_candles_do_not_change_features(self):
        labels=kalshi_labels([self.k],self.start,self.end)
        x=collect_examples(labels,self.bars)
        self.assertEqual(set(x.left),{5,10})
        decision=self.window+pd.Timedelta(minutes=5)
        ybars=self.bars.copy();ybars.loc[ybars.index>decision,"close"]*=1.1
        y=collect_examples(labels,ybars)
        cols=["lead","cb_lead","vol30","vol60","norm_lead"]
        np.testing.assert_allclose(x.loc[x.decision==decision,cols],y.loc[y.decision==decision,cols])
    def test_metric_scoring(self):
        f=pd.DataFrame({"up":[0,1]})
        m=metrics(f,[.2,.8])
        self.assertAlmostEqual(m["brier"],.04)
        self.assertEqual(m["accuracy"],1.0)

if __name__=="__main__":unittest.main()
