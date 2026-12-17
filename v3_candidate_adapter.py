"""Offline V3 candidate adapter. No sockets, service control, orders or database writes.
An externally verified binding is a prerequisite, not something this module proves.
"""
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
import re
from pathlib import Path

ARTIFACT = '9927cf17b617e10ca5506ad720685f471ff95c7dcb348588e34f2f51993d0c76'
FILE_SHA = '7b47a4637838da122203092c7d0d1697b0990521bae5adac80e0e0295fbf29ac'
NAMES = ['trend','mom5','mom10','last_move','zscore','vol_bps','vol_ratio','range_pos','up_down_bal','utc_sin','utc_cos']
MODELS = ('lightgbm', 'compact_mlp', 'neutral')
V3_IDS = ('1fb71e919d0e7a9c718ed109ba0534206858fddba5ed29c87c2f1ef730bd7468', 'd0536be2c965fe2818f443ff2f09a4732d61e858d24269f66629d4e7aeef94c9')
# Earlier evidence has already been inspected. The review start must be later.
SEEN_THROUGH = datetime.fromisoformat('2026-12-15T17:03:16.293379+00:00').timestamp()


def numeric(x):
    return type(x) in (int, float) and math.isfinite(x)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


@dataclass(frozen=True)
class Binding:
    epoch: str
    asset_id: int
    start: float
    end: float
    evidence_sha256: str
    instrument: str = 'EUR/USD_SPOT'

    def __post_init__(self):
        if (not isinstance(self.epoch,str) or not re.fullmatch('[0-9a-f]{32}',self.epoch)
            or type(self.asset_id) is not int or self.asset_id<=0
            or not numeric(self.start) or not numeric(self.end) or not 0<self.start<self.end
            or not isinstance(self.evidence_sha256,str) or not re.fullmatch('[0-9a-f]{64}',self.evidence_sha256)
            or self.instrument!='EUR/USD_SPOT'):
            raise ValueError('invalid external identity binding')

    def covers(self, epoch, asset, first, last):
        return epoch==self.epoch and asset==self.asset_id and self.start<=first<=last<self.end


def features(prices):
    """Exact nine-feature formula from the pinned offline candidate."""
    if len(prices)!=20 or not all(numeric(p) and 1<=p<=1.18 for p in prices):
        raise ValueError('invalid 20-point input')
    n=len(prices); r=[math.log(prices[i]/prices[i-1]) for i in range(1,n)]
    m=sum(r)/len(r); vol=math.sqrt(sum((x-m)**2 for x in r)/len(r))
    if vol==0: raise ValueError('zero volatility')
    xm=(n-1)/2; ym=sum(prices)/n
    slope=sum((i-xm)*(p-ym) for i,p in enumerate(prices))/sum((i-xm)**2 for i in range(n))
    sd=math.sqrt(sum((p-ym)**2 for p in prices)/n)
    rms=math.sqrt(sum(x*x for x in r)/len(r)); recent=math.sqrt(sum(x*x for x in r[-5:])/5)
    hi,lo=max(prices),min(prices); up=sum(x for x in r if x>0); dn=-sum(x for x in r if x<0)
    f=[slope/(vol*prices[-1]),sum(r[-5:])/(vol*math.sqrt(5)),sum(r[-10:])/(vol*math.sqrt(10)),r[-1]/vol,(prices[-1]-ym)/(sd+1e-12),min(vol*1e4,50),min(recent/rms,5),2*(prices[-1]-lo)/(hi-lo)-1,(up-dn)/(up+dn)]
    return [max(-10.,min(10.,x)) for x in f]


class FrozenPredictor:
    """Load only the exact locally reviewed artifact. No pickle or retraining."""
    def __init__(self, artifact_path):
        path=Path(artifact_path)
        blob=path.read_bytes()
        if sha(blob)!=FILE_SHA or path.stem!=ARTIFACT:
            raise ValueError('unexpected artifact bytes or filename')
        obj=json.loads(blob)
        if (sha(canonical(obj))!=ARTIFACT or obj['schema']!='eo-300s-20points-v1'
            or obj['features']!=NAMES or obj['horizon_seconds']!=300
            or obj['promotion_allowed'] is not False or obj['schedule_change_allowed'] is not False
            or obj['selected']!='lightgbm' or obj['mode']!='RESEARCH_ONLY_LEGACY_UNVERIFIED'):
            raise ValueError('artifact contract mismatch')
        import numpy as np
        import lightgbm
        self.np=np
        self.models={n:obj['models'][n] for n in MODELS}
        self.booster=lightgbm.Booster(model_str=self.models['lightgbm']['text'])

    def predict(self, values):
        if len(values)!=11 or not all(numeric(v) for v in values): raise ValueError('invalid features')
        np=self.np; X=np.asarray([values], dtype=float); result={}
        for name,m in self.models.items():
            if m['kind']=='constant': p=m['p']
            elif m['kind']=='lgb': p=float(self.booster.predict(X[:,m['cols']],num_threads=1)[0])
            else:
                x=(X[:,m['cols']]-np.asarray(m['mean']))/np.asarray(m['scale'])
                for i,(w,b) in enumerate(zip(m['weights'],m['biases'])):
                    x=x@np.asarray(w)+np.asarray(b)
                    if i<len(m['weights'])-1: x=np.maximum(x,0)
                p=float(1/(1+np.exp(-np.clip(x.ravel()[0],-700,700))))
            if not math.isfinite(p) or not 0<=p<=1: raise ValueError('invalid model output')
            result[name]=max(1e-6,min(1-1e-6,p))
        return result


class PreviewAdapter:
    """Offline preview using exactly one binding and a fixed, predeclared grid.
    Returns a research-only common-decision record, never a live forecast receipt.
    """
    def __init__(self, binding, predictor, anchor):
        if not isinstance(binding,Binding) or not numeric(anchor) or anchor%60 or anchor<SEEN_THROUGH+900:
            raise ValueError('binding and future minute-grid anchor required')
        self.binding=binding; self.predictor=predictor; self.anchor=anchor
        self.last=None; self.tick=None; self.samples=deque(); self.last_decision=-math.inf

    def clear(self):
        self.last=None; self.tick=None; self.samples.clear()
        # Never reset the decision de-duplication fence.

    def ingest(self, event):
        try:
            e=event; t,p,c=e['timestamp'],e['price'],e['captured_at']; k=e['kind']
            ep,a,s,d=e['epoch'],e['asset_id'],e['sequence'],e['dropped']
            if (type(e['version']) is not int or e['version']!=1 or e['source']!='ws' or k not in ('tick','sample')
                or type(a) is not int or type(s) is not int or s<1 or type(d) is not int or d<0
                or not all(numeric(v) for v in (t,p,c)) or not 1<=p<=1.18 or not 0<=t-c<=5
                or not self.binding.covers(ep,a,c,t) or (k=='tick' and t!=c)):
                raise ValueError('invalid event')
        except (KeyError,TypeError,ValueError,OverflowError):
            self.clear(); return False
        if self.last and (s!=self.last[0]+1 or d!=self.last[1] or t<self.last[2] or t-self.last[2]>20):
            self.clear()
        self.last=(s,d,t)
        if k=='tick':
            if self.tick and (t-self.tick[0]>20 or abs(math.log(p/self.tick[1]))>.001 or (t==self.tick[0] and p!=self.tick[1])):
                self.clear(); self.last=(s,d,t)
            self.tick=(t,p); return True
        # Verify sample corresponds to the most recent accepted tick, not just its ID.
        if self.tick is None or (c,p)!=self.tick:
            self.clear(); return False
        if self.samples and not 0<t-self.samples[-1][0]<=3.5:
            self.samples.clear()
        self.samples.append((t,p))
        while self.samples and t-self.samples[0][0]>300:
            self.samples.popleft()
        return True

    def preview(self, decision, v3_records):
        # Common decisions are fixed 11-minute grid points; misses are not replaced.
        if (not numeric(decision) or decision<self.anchor or (decision-self.anchor)%660
            or decision<=self.last_decision): return None
        self.last_decision=decision
        if (not self.last or not self.tick or not self.samples or self.last[2]>decision
            or not 0<=decision-self.tick[0]<=5 or not 0<=decision-self.samples[-1][0]<=1.5
            or not self.binding.covers(self.binding.epoch,self.binding.asset_id,decision-300,decision+303)):
            return None
        recent=[(t,p) for t,p in self.samples if decision-300<=t<=decision]
        if len(recent)<240 or recent[-1][0]-recent[0][0]<270: return None
        try:
            if len(v3_records)!=2 or {r['artifact'] for r in v3_records}!=set(V3_IDS): return None
            entry=self.tick[1]
            if recent[-1][1]!=entry: return None
            for r in v3_records:
                if (r['epoch']!=self.binding.epoch or type(r['asset']) is not int or r['asset']!=self.binding.asset_id
                    or r['decision']!=decision or r['horizon']!=300 or r['entry']!=entry
                    or not numeric(r['recorded']) or not decision<=r['recorded']<=decision+1
                    or not numeric(r['probability']) or not 0<=r['probability']<=1): return None
            values=features([recent[round(i*(len(recent)-1)/19)][1] for i in range(20)])
            h=(decision%86400)/86400*2*math.pi
            values += [math.sin(h),math.cos(h)]
            probs=self.predictor.predict(values)
            if set(probs)!=set(MODELS) or any(not numeric(v) or not 0<=v<=1 for v in probs.values()): return None
        except (KeyError,TypeError,ValueError,OverflowError): return None
        return dict(mode='OFFLINE_PREVIEW_NOT_PROSPECTIVE', deployment_authorized=False,
                    epoch=self.binding.epoch,asset=self.binding.asset_id,decision=decision,horizon=300,
                    entry=entry,identity_evidence_sha256=self.binding.evidence_sha256,
                    model_id=ARTIFACT, features=dict(zip(NAMES,values)), probabilities=probs,
                    v3_probabilities={r['artifact']:r['probability'] for r in v3_records})
