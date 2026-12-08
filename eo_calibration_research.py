"""Offline chronological calibration comparison. No live services."""
import argparse
import json
import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.metrics import log_loss, brier_score_loss
from eo_tick_research import load_ticks, replay

COLS = [f'f{i}' for i in range(18)]

def spaced(frame, last_end=-np.inf):
    keep = []
    for ix, row in frame.sort_values('t').iterrows():
        if row.t > last_end:
            keep.append(ix)
            last_end = row.end
    return frame.loc[keep], last_end

def logit(p):
    p = np.clip(np.asarray(p), 1e-6, 1-1e-6)
    return np.log(p/(1-p)).reshape(-1,1)

def metrics(y,p):
    return {'accuracy':float(np.mean((p>=.5)==y)), 'log_loss':float(log_loss(y,p,labels=[0,1])), 'brier':float(brier_score_loss(y,p))}

def evaluate(data):
    out={}
    for h,g in data.groupby('h'):
        g=g.sort_values('t'); days=pd.to_datetime(g.t,unit='s',utc=True).dt.floor('D')
        last_end=-np.inf; ys=[]; probs={k:[] for k in ('raw','sigmoid','neutral')}; folds=[]
        for day in sorted(days.unique()):
            if day<pd.Timestamp('2026-12-02',tz='UTC'): continue
            cutoff=day.timestamp(); cal_start=cutoff-86400*2
            train=g[(g.end<cal_start)&(g.y>=0)]
            cal,_=spaced(g[(g.t>=cal_start)&(g.end<cutoff)])
            cal=cal[cal.y>=0]
            if len(train)<300 or train.y.nunique()!=2 or len(cal)<60 or cal.y.nunique()!=2: continue
            te,last_end=spaced(g[days==day],last_end)
            te=te[te.y>=0]
            if te.empty: continue
            model=make_pipeline(StandardScaler(),LogisticRegression(C=.1,max_iter=300)).fit(train[COLS],train.y)
            pc=model.predict_proba(cal[COLS])[:,1]; pt=model.predict_proba(te[COLS])[:,1]
            calibrator=LogisticRegression(C=1,max_iter=300).fit(logit(pc),cal.y)
            calibrated=calibrator.predict_proba(logit(pt))[:,1]
            ys.extend(te.y); probs['raw'].extend(pt); probs['sigmoid'].extend(calibrated); probs['neutral'].extend(np.full(len(te),.5))
            folds.append({'day':str(day.date()),'train_n':len(train),'calibration_n':len(cal),'test_n':len(te),'slope':float(calibrator.coef_[0,0])})
        if not ys: continue
        y=np.array(ys); out[str(h)]={'n':len(y),'folds':folds,'models':{k:metrics(y,np.array(v)) for k,v in probs.items()}}
    return out

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('ticks');args=p.parse_args();a,c=load_ticks(args.ticks);d=replay(a,(180,300));print(json.dumps({'integrity':c,'evaluation':evaluate(d)},indent=2))