import unittest
from datetime import datetime,timedelta,timezone
from platform_settlement_collector import create_observations,settle_observations,KALSHI,POLY,CB,SPOT

class PlatformTests(unittest.TestCase):
    def setUp(self):
        self.window=datetime(2026,12,23,12,0,tzinfo=timezone.utc)
        self.target=self.window+timedelta(minutes=15)
        self.when=self.window+timedelta(minutes=6)
        self.clock=lambda:self.when
        self.k={"ticker":"KXBTC15M-fixture","open_time":self.window.isoformat(),"close_time":self.target.isoformat(),
                "strike_type":"greater_or_equal","floor_strike":100,"status":"active","result":"",
                "rules_primary":"sixty seconds of BRTI","rules_secondary":""}
        self.slug=f"btc-updown-15m-{int(self.window.timestamp())}"
        self.p={"slug":self.slug,"eventMetadata":{"priceToBeat":100.1},"markets":[{"slug":self.slug,
                "eventStartTime":self.window.isoformat(),"endDate":self.target.isoformat(),
                "description":"Chainlink 60-second TWAP","closed":False,"resolutionStatus":None}]}
        self.rows=[]
    def get(self,url,params=None):
        if url==KALSHI:return {"markets":[self.k]}
        if url==KALSHI+"/"+self.k["ticker"]:return {"market":self.k}
        if url.startswith(POLY):return self.p
        if url==SPOT:return {"data":{"amount":"101"}}
        if url==CB:
            last=int(self.when.timestamp())//300*300-300
            return [[last-i*300,99,102,100,100+i*.1+(i%3)*.05,1] for i in range(13)]
        raise AssertionError(url)
    def test_record_aligned_references(self):
        self.assertEqual(create_observations(self.rows,self.get,self.clock),2)
        self.assertEqual(create_observations(self.rows,self.get,self.clock),0)
        self.assertEqual({r["platform"] for r in self.rows},{"Kalshi","Polymarket"})
        self.assertTrue(all(r["target_utc"]==self.target.isoformat() for r in self.rows))
        self.assertTrue(all(r["leader_direction"]=="UP" for r in self.rows))
        self.assertEqual(settle_observations(self.rows,self.get,self.clock),0)
    def test_independent_official_outcomes(self):
        create_observations(self.rows,self.get,self.clock)
        self.when=self.target+timedelta(minutes=2)
        self.k.update(status="finalized",result="yes",expiration_value="101")
        self.assertEqual(settle_observations(self.rows,self.get,self.clock),1)
        self.assertEqual(self.rows[1]["status"],"pending")
        self.p["eventMetadata"]["finalPrice"]=99
        self.p["markets"][0].update(closed=True,resolutionStatus="resolved",outcomes='["Up","Down"]',outcomePrices='["0","1"]')
        self.assertEqual(settle_observations(self.rows,self.get,self.clock),1)
        self.assertEqual(self.rows[0]["leader_correct"],"True")
        self.assertEqual(self.rows[1]["leader_correct"],"False")
    def test_revised_reference_excluded(self):
        create_observations(self.rows,self.get,self.clock)
        self.when=self.target+timedelta(minutes=2)
        self.k.update(status="finalized",result="yes",expiration_value="103",floor_strike=102)
        self.assertEqual(settle_observations(self.rows,self.get,self.clock),0)
        self.assertEqual(self.rows[0]["status"],"reference_revised")
        self.assertEqual(self.rows[0]["leader_correct"],"")
    def test_no_lookahead(self):
        create_observations(self.rows,self.get,self.clock)
        def noisy(url,params=None):
            result=self.get(url,params)
            if url==CB:result.append([int(self.when.timestamp())//300*300,1,1000,100,999999,1])
            return result
        x=[]
        create_observations(x,noisy,self.clock)
        self.assertEqual(self.rows,x)

if __name__=="__main__":unittest.main()
