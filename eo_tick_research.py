"""Offline EUR/USD tick replay. No network, credentials, or live bot imports.
Usage: python eo_tick_research.py /path/to/ticks
Dependencies: numpy, pandas, scikit-learn. All reported results are exploratory.
"""
import argparse, csv, gzip, json
from pathlib import Path
from collections import Counter
import numpy as np
import pandas as pd
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.linear_model import LogisticRegression
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import log_loss, brier_score_loss


def load_ticks(folder):
    parts, counts = [], Counter()
    for f in sorted(Path(folder).glob('*.csv.gz')):
        with gzip.open(f, 'rt', encoding='utf-8') as fh:
            reader = csv.DictReader(fh)
            if reader.fieldnames != ['ts_utc', 'price']:
                raise ValueError(f'Unexpected header: {f.name}')
            rows = []
            for r in reader:
                counts['raw'] += 1
                try:
                    t, p = float(r['ts_utc']), float(r['price'])
                    if not np.isfinite(t) or not np.isfinite(p) or not 1 <= p <= 1.18 or t <= 0:
                        raise ValueError
                    rows.append((t,p))
                except (ValueError, TypeError):
                    counts['invalid'] += 1
            if len(rows) <= 1:
                counts['singleton_file_rows_excluded'] += len(rows)
                continue
            parts.extend(rows)
    a = pd.DataFrame(parts, columns=['t','p']).sort_values('t', kind='stable')
    conflict = a.groupby('t')['p'].transform('nunique') > 1
    counts['conflicting_timestamp_rows'] = int(conflict.sum())
    conflict_times = a.loc[conflict, 't'].unique()
    a = a[~conflict].copy()
    counts['duplicate_rows'] = int(a.duplicated('t').sum())
    a = a.drop_duplicates('t').reset_index(drop=True)
    gap = a.t.diff() > 20
    jump = np.log(a.p).diff().abs() > .001
    # Conflicting timestamps cause a break on the first later valid record.
    bad_ts = np.sort(conflict_times)
    previous = a.t.shift().fillna(-np.inf).to_numpy()
    conflict_boundary = np.searchsorted(bad_ts, a.t.to_numpy()) > np.searchsorted(bad_ts, previous, side='right')
    counts['gap_boundaries'] = int(gap.sum()); counts['jump_boundaries'] = int(jump.sum())
    a['segment'] = (gap | jump | conflict_boundary).cumsum()
    counts['clean_ticks'] = len(a)
    return a, dict(counts)


def features_at(t, p, now):
    """As-of features in a single clean, strictly ordered tick segment.

    The caller is responsible for validating timestamps, source and continuity.
    Return None for insufficient or stale history. No outcome prices are used.
    """
    ix = np.searchsorted(t, now, side="right") - 1
    if ix < 0 or now - t[ix] > 5:
        return None
    hist = np.arange(now - 900, now + 1, 5)
    jj = np.searchsorted(t, hist, side="right") - 1
    if jj.min() < 0 or np.max(hist - t[jj]) > 20:
        return None
    q = np.log(p[jj]); rr = np.diff(q); features = []
    for n in (12, 60, 180):
        w = q[-n-1:]; r = rr[-n:]; sd = max(np.std(r), 1e-10)
        features += [float((w[-1]-w[0])/(sd*np.sqrt(n))), float(np.std(r)*1e4),
                     float((w[-1]-np.mean(w))/max(np.std(w),1e-10)),
                     float(np.mean(r>0)-np.mean(r<0)),
                     float(np.corrcoef(r[:-1],r[1:])[0,1]) if np.std(r[:-1])>0 and np.std(r[1:])>0 else 0.]
    hour = (now % 86400) / 86400
    features += [np.sin(2*np.pi*hour), np.cos(2*np.pi*hour),
                 np.log1p(ix-np.searchsorted(t,now-60))]
    if not np.isfinite(features).all():
        return None
    return float(p[ix]), features


def replay(a, horizons=(300,900)):
    result=[]
    for _, g in a.groupby('segment',sort=True):
        t=g.t.to_numpy(); p=g.p.to_numpy()
        if t[-1]-t[0]<1200: continue
        grid=np.arange(np.ceil((t[0]+900)/60)*60,t[-1],60)
        for now in grid:
            snapshot=features_at(t,p,now)
            if snapshot is None: continue
            price,features=snapshot
            for h in horizons:
                j=np.searchsorted(t,now+h,side='left')
                if j>=len(t) or t[j]-(now+h)>10: continue
                # Historical research convention, not production settlement.
                entry=int(np.floor(price*1e5+.5)); exit_=int(np.floor(p[j]*1e5+.5))
                result.append((now,t[j],h, int(exit_>entry) if entry!=exit_ else -1, *features))
    return pd.DataFrame(result,columns=['t','end','h','y']+[f'f{i}' for i in range(18)])


def evaluate(data):
    output={}
    for h,g in data.groupby('h'):
        g=g.sort_values('t'); Xcols=[c for c in g if c.startswith('f')]; results=[]; last_end=-np.inf
        days=pd.to_datetime(g.t,unit='s',utc=True).dt.floor('D')
        for day in sorted(days.unique()):
            if day<pd.Timestamp('2026-12-02',tz='UTC'): continue
            cutoff=day.timestamp(); tr=g[(g.end<cutoff)&(g.y>=0)]; te=g[days==day]
            if len(tr)<300 or tr.y.nunique()!=2: continue
            keep=[]
            for ix,r in te.iterrows():
                if r.t>last_end: keep.append(ix); last_end=r.end
            te=te.loc[keep]; ties=int((te.y==-1).sum()); te=te[te.y>=0]
            if not len(te): continue
            y=te.y.to_numpy(); preds={'coin':np.full(len(y),.5),'train_prevalence':np.full(len(y),tr.y.mean())}
            for name,model in [('logistic',make_pipeline(StandardScaler(),LogisticRegression(C=.1,max_iter=300))),('hgb',HistGradientBoostingClassifier(max_depth=3,max_iter=60,learning_rate=.05,l2_regularization=2,random_state=42))]:
                model.fit(tr[Xcols],tr.y); preds[name]=model.predict_proba(te[Xcols])[:,1]
            results.append((str(day.date()),y,preds,ties,len(tr)))
        if not results: continue
        y=np.concatenate([r[1] for r in results]); metrics={}
        for name in results[0][2]:
            p=np.concatenate([r[2][name] for r in results]); acc=float(np.mean((p>=.5)==y)); metrics[name]={'accuracy':acc,'log_loss':float(log_loss(y,p,labels=[0,1])),'brier':float(brier_score_loss(y,p))}
        output[str(h)]={'n':len(y),'ties':sum(r[3] for r in results),'days':[r[0] for r in results],'always_up':float(y.mean()),'models':metrics}
    return output

if __name__=='__main__':
    parser=argparse.ArgumentParser(); parser.add_argument('ticks'); args=parser.parse_args()
    a,counts=load_ticks(args.ticks); d=replay(a); print(json.dumps({'integrity':counts,'replay_rows':d.groupby('h').size().to_dict(),'evaluation':evaluate(d)},indent=2))