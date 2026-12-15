import os, sys, unittest, math, tempfile
from pathlib import Path
from v3_candidate_adapter import *

ANCHOR=math.ceil((SEEN_THROUGH+2000)/60)*60
EPOCH='a'*32
class Fake:
    def predict(self,values): return dict(lightgbm=.52,compact_mlp=.51,neutral=.5)

def make_binding(end=ANCHOR+5000): return Binding(EPOCH,142,ANCHOR-1000,end,'b'*64)

def events(anchor=ANCHOR):
    for i in range(301):
        t=anchor-300+i; p=1.08+.0001*math.sin(i/10)
        for j,k in enumerate(('tick','sample')):
            yield dict(version=1,source='ws',kind=k,epoch=EPOCH,asset_id=142,sequence=2*i+j+1,dropped=0,timestamp=t,price=p,captured_at=t)

def refs(anchor=ANCHOR):
    return [dict(artifact=a,epoch=EPOCH,asset=142,decision=anchor,horizon=300,entry=1.08+.0001*math.sin(30),recorded=anchor+.2,probability=.49) for a in V3_IDS]

class AdapterTests(unittest.TestCase):
    def adapter(self, binding=None, mutate=None):
        a=PreviewAdapter(binding or make_binding(),Fake(),ANCHOR)
        for i,e in enumerate(events()):
            if mutate: e=mutate(i,e)
            if e is not None: a.ingest(e)
        return a
    def test_success_and_dedup(self):
        a=self.adapter(); out=a.preview(ANCHOR,refs()); self.assertIsNotNone(out)
        self.assertEqual(out['mode'],'OFFLINE_PREVIEW_NOT_PROSPECTIVE'); self.assertFalse(out['deployment_authorized'])
        self.assertIsNone(a.preview(ANCHOR,refs()))
    def test_missing_binding(self):
        with self.assertRaises(ValueError): PreviewAdapter(None,Fake(),ANCHOR)
    def test_wrong_asset(self):
        a=self.adapter(mutate=lambda i,e:{**e,'asset_id':245} if i==500 else e); self.assertIsNone(a.preview(ANCHOR,refs()))
    def test_expiry_before_outcome(self):
        self.assertIsNone(self.adapter(make_binding(ANCHOR+200)).preview(ANCHOR,refs()))
    def test_missing_sequence(self):
        self.assertIsNone(self.adapter(mutate=lambda i,e:None if i==500 else e).preview(ANCHOR,refs()))
    def test_drop_change(self):
        self.assertIsNone(self.adapter(mutate=lambda i,e:{**e,'dropped':int(i>=500)}).preview(ANCHOR,refs()))
    def test_sample_tick_mismatch(self):
        self.assertIsNone(self.adapter(mutate=lambda i,e:{**e,'price':1.081} if i==501 else e).preview(ANCHOR,refs()))
    def test_future_event(self):
        a=self.adapter(); e=list(events())[-2]; a.ingest({**e,'sequence':603,'timestamp':ANCHOR+1,'captured_at':ANCHOR+1}); self.assertIsNone(a.preview(ANCHOR,refs()))
    def test_common_entry_mismatch(self):
        r=refs(); r[0]['entry']+=.00001; self.assertIsNone(self.adapter().preview(ANCHOR,r))
    def test_bad_recorded(self):
        r=refs(); r[0]['recorded']=ANCHOR+3; self.assertIsNone(self.adapter().preview(ANCHOR,r))
    def test_duplicate_v3(self):
        r=refs(); self.assertIsNone(self.adapter().preview(ANCHOR,[r[0],r[0]]))
    def test_wrong_horizon(self):
        r=refs(); r[0]['horizon']=180; self.assertIsNone(self.adapter().preview(ANCHOR,r))
    def test_off_grid(self): self.assertIsNone(self.adapter().preview(ANCHOR+60,refs(ANCHOR+60)))
    def test_cutoff(self):
        with self.assertRaises(ValueError): PreviewAdapter(make_binding(),Fake(),ANCHOR-3600)
    def test_flat(self):
        with self.assertRaises(ValueError): features([1.08]*20)
    def test_invalid_probability(self):
        a=self.adapter(); a.predictor=type('Bad',(),{'predict':lambda self,x:dict(lightgbm=float('nan'),compact_mlp=.5,neutral=.5)})(); self.assertIsNone(a.preview(ANCHOR,refs()))
    def test_tamper(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/(ARTIFACT+'.json'); p.write_text('{}')
            with self.assertRaises(ValueError): FrozenPredictor(p)
    @unittest.skipUnless(os.environ.get('EO_CANDIDATE_PACKAGE'),'offline candidate package not supplied')
    def test_real_artifact_parity(self):
        package=Path(os.environ['EO_CANDIDATE_PACKAGE']); sys.path.insert(0,str(package))
        try:
            import candidate
            import numpy as np
            p=package/'registry'/(ARTIFACT+'.json'); orig,_=candidate.read_artifact(p); predictor=FrozenPredictor(p)
            for i in range(12):
                prices=[1.08+.0002*math.sin(j/3+i) for j in range(20)]
                v=features(prices); self.assertEqual(v,candidate.features(prices)); v += [.2,.9]
                for n,q in predictor.predict(v).items(): self.assertAlmostEqual(q,float(candidate.predict(orig['models'][n],np.asarray([v]))[0]),places=11)
            a=PreviewAdapter(make_binding(),predictor,ANCHOR)
            for e in events(): a.ingest(e)
            self.assertIsNotNone(a.preview(ANCHOR,refs()))
        finally: sys.path.remove(str(package))

if __name__=='__main__': unittest.main()
