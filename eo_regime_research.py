"""Offline regime audit; no provider access."""
import argparse
import json
import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.metrics import log_loss, brier_score_loss
from eo_tick_research import load_ticks, replay

FEATURES = [f'f{i}' for i in range(18)]

def thresholds(train):
    return tuple(float(x) for x in np.quantile(train.f11, [1/3, 2/3]))

def classify(frame, limits):
    low, high = limits
    trend = np.where(frame.f10 > 1, 'up', np.where(frame.f10 < -1, 'down', 'range'))
    vol = np.where(frame.f11 < low, 'low', np.where(frame.f11 > high, 'high', 'middle'))
    return trend, vol

def metrics(y, p):
    if not len(y):
        return {'n': 0}
    return {'n': len(y), 'accuracy': float(np.mean((p >= .5) == y)),
            'log_loss': float(log_loss(y, p, labels=[0,1])),
            'brier': float(brier_score_loss(y,p)), 'always_up': float(np.mean(y))}

def evaluate(data):
    report = {}
    for h, g in data.groupby('h'):
        g = g.sort_values('t'); days = pd.to_datetime(g.t,unit='s',utc=True).dt.floor('D')
        chunks = []; last_end = -np.inf; folds = []
        for day in sorted(days.unique()):
            if day < pd.Timestamp('2026-12-02',tz='UTC'): continue
            tr = g[(g.end < day.timestamp()) & (g.y >= 0)]
            if len(tr) < 300 or tr.y.nunique() != 2: continue
            keep = []
            for ix,r in g[days == day].iterrows():
                if r.t > last_end: keep.append(ix); last_end = r.end
            te = g.loc[keep]; ties = int((te.y == -1).sum()); te = te[te.y >= 0]
            if te.empty: continue
            model = make_pipeline(StandardScaler(), LogisticRegression(C=.1,max_iter=300))
            model.fit(tr[FEATURES],tr.y)
            p = model.predict_proba(te[FEATURES])[:,1]
            limits = thresholds(tr); trend,vol = classify(te,limits)
            chunks.append(pd.DataFrame({'y':te.y.to_numpy(),'p':p,'trend':trend,'volatility':vol}))
            folds.append({'day':str(day.date()),'n':len(te),'ties':ties,'volatility_cutoffs':limits})
        if not chunks: continue
        a = pd.concat(chunks,ignore_index=True)
        report[str(h)] = {'overall':metrics(a.y.to_numpy(),a.p.to_numpy()),'folds':folds}
        for col in ['trend','volatility']:
            report[str(h)][col] = {str(k):metrics(v.y.to_numpy(),v.p.to_numpy()) for k,v in a.groupby(col)}
    return report

if __name__ == '__main__':
    ap=argparse.ArgumentParser(); ap.add_argument('ticks'); args=ap.parse_args()
    a,c=load_ticks(args.ticks); d=replay(a,(180,300))
    print(json.dumps({'integrity':c,'evaluation':evaluate(d)},indent=2))