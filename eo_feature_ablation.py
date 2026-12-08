"""Offline feature ablation; requires eo_tick_research.py alongside this file."""
import argparse,json
import numpy as np
import pandas as pd
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import log_loss,brier_score_loss
from eo_tick_research import load_ticks,replay

GROUPS={name:[f'f{i}' for i in ids] for name,ids in {'momentum':[0,5,10],'volatility':[1,6,11],'deviation':[2,7,12],'imbalance':[3,8,13],'autocorrelation':[4,9,14],'time_activity':[15,16,17]}.items()}
ALL=[f'f{i}' for i in range(18)]

def evaluate_ablation(data):
    variants={'all':ALL,**GROUPS,**{f'without_{k}':[x for x in ALL if x not in v] for k,v in GROUPS.items()}}
    out={}
    for h,g in data.groupby('h'):
        g=g.sort_values('t'); days=pd.to_datetime(g.t,unit='s',utc=True).dt.floor('D'); last_end=-np.inf; truth=[]; predictions={k:[] for k in variants}; folds=[]
        for day in sorted(days.unique()):
            if day<pd.Timestamp('2026-12-02',tz='UTC'):continue
            tr=g[(g.end<day.timestamp())&(g.y>=0)]; te=g[days==day]
            if len(tr)<300 or tr.y.nunique()!=2:continue
            keep=[]
            for ix,r in te.iterrows():
                if r.t>last_end:keep.append(ix);last_end=r.end
            te=te.loc[keep];te=te[te.y>=0]
            if te.empty:continue
            truth.extend(te.y);folds.append({'day':str(day.date()),'n':len(te)})
            for name,cols in variants.items():
                model=make_pipeline(StandardScaler(),LogisticRegression(C=.1,max_iter=300));model.fit(tr[cols],tr.y);predictions[name].extend(model.predict_proba(te[cols])[:,1])
        y=np.array(truth); metrics={}
        for k,p in predictions.items():
            p=np.array(p);metrics[k]={'accuracy':float(np.mean((p>=.5)==y)),'log_loss':float(log_loss(y,p,labels=[0,1])),'brier':float(brier_score_loss(y,p))}
        out[str(h)]={'n':len(y),'folds':folds,'always_up':float(y.mean()),'variants':metrics}
    return out

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('ticks');args=p.parse_args();a,c=load_ticks(args.ticks);d=replay(a,(180,300));print(json.dumps({'integrity':c,'evaluation':evaluate_ablation(d)},indent=2))