"""Compose the existing source-pinned observation and attribution paths.

Only explicitly chosen broker methods/classes run in supplied offline fixture
namespaces. No full broker import, environment activation or deployable patch.
"""
import ast
import hashlib
from v3_broker_observation import BROKER_SHA256
from contextvars import ContextVar
from pathlib import Path
from v3_broker_lifecycle import preview_source as lifecycle_source, lifecycle_fixture_class
from v3_logistic_attribution import preview_source as logistic_source, fixture_namespace, observed_predict
from v3_integrated_evidence import IntegratedEvidence

_context=ContextVar('eo_integrated_window',default=None)


def _logistic_predict(model, features, purpose, prices, entry, horizon):
    ctx=_context.get()
    if ctx is None:
        return observed_predict(model,features,purpose,prices,entry,horizon)
    evidence,window,history,mode=ctx
    return evidence.logistic(model,features,purpose,window,entry,horizon,history,mode)


def _context_for(bot, prices, mode):
    evidence=getattr(bot,'_integrated_evidence',None)
    if evidence is None: return None
    try:
        if not isinstance(evidence,IntegratedEvidence): raise ValueError('invalid evidence owner')
        return evidence,tuple(prices),tuple(bot.feed.history),mode
    except Exception:
        if isinstance(evidence,IntegratedEvidence): evidence._fail()
        return None


def _sequence(bot, prices, mode):
    token=_context.set(_context_for(bot,prices,mode))
    try: return bot.jarvis.evaluate_sequence(prices)
    finally: _context.reset(token)


def _warmup(bot,features,prices,mode):
    token=_context.set(_context_for(bot,prices,mode))
    try: return _logistic_predict(bot.jarvis.model,features,'warmup_logistic',prices,prices[-1],300)
    finally: _context.reset(token)


def _tracker(bot, tracker, now, features, entry, prices, mode):
    token=_context.set(_context_for(bot,prices,mode))
    try: return tracker.add_sample(now,features,entry)
    finally: _context.reset(token)


def _ensemble(bot, features, purpose, prices, entry, mode):
    ctx=_context_for(bot,prices,mode)
    if ctx is None: return bot.ensemble.predict(features)
    evidence,window,history,mode=ctx
    return evidence.ensemble(bot.ensemble,features,purpose,window,entry,history,mode)


def composed_source(path):
    # Each predecessor independently authenticates the same raw input. Compose
    # disjoint class edits using AST source positions, never repin altered bytes.
    raw_bytes=Path(path).read_bytes()
    if hashlib.sha256(raw_bytes).hexdigest()!=BROKER_SHA256: raise ValueError("source checksum mismatch")
    raw=raw_bytes.decode("utf-8"); life=lifecycle_source(path); logistic=logistic_source(path)
    def classes(s): return {n.name:n for n in ast.parse(s).body if isinstance(n,ast.ClassDef)}
    def method(s,cls,name):
        return next(n for n in classes(s)[cls].body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name==name)
    lines=raw.splitlines(keepends=True); patches=[]
    for cls in ('PlaywrightScraperFeed','OnlineLogisticModel','JarvisLearningModule','HorizonTracker'):
        old=classes(raw)[cls]; new=classes(life if cls=='PlaywrightScraperFeed' else logistic)[cls]
        source=life if cls=='PlaywrightScraperFeed' else logistic
        patches.append((old.lineno,old.end_lineno,source.splitlines(keepends=True)[new.lineno-1:new.end_lineno]))
    old=method(raw,'EOLivePredictorBot','execution_loop'); new=method(logistic,'EOLivePredictorBot','execution_loop')
    patches.append((old.lineno,old.end_lineno,logistic.splitlines(keepends=True)[new.lineno-1:new.end_lineno]))
    for start,end,block in sorted(patches,reverse=True): lines[start-1:end]=block
    s=''.join(lines)
    def once(a,b):
        nonlocal s
        if s.count(a)!=1: raise ValueError('unexpected integration anchor')
        s=s.replace(a,b,1)
    once('prices = self.feed.get_window(300) or self.feed.get_latest_prices(SEQUENCE_LENGTH)',
         'prices = self.feed.get_window(300)\n                    _window_mode = "300s" if prices else "latest20"\n                    if not prices:\n                        prices = self.feed.get_latest_prices(SEQUENCE_LENGTH)')
    once('                        pred = self.ensemble.predict(features)\n',
         '                        pred = _integrated_ensemble(self, features, "execution_ensemble", prices, prices[-1], _window_mode)\n')
    once('decision, score, expiration, confidence = self.jarvis.evaluate_sequence(prices)',
         'decision, score, expiration, confidence = _integrated_sequence(self, prices, _window_mode)')
    once('probability = _offline_logistic_predict(self.jarvis.model, features, "warmup_logistic", prices, prices[-1], TRADE_EXPIRATION_SECONDS)',
         'probability = _integrated_warmup(self, features, prices, _window_mode)')
    once('def _ens_add_sample(self, now: datetime, features: list[float], price: float)',
         'def _ens_add_sample(self, now: datetime, features: list[float], price: float, _window=None, _mode=None)')
    once('        pred = self.ensemble.predict(features)\n        self._ens_pending.append',
         '        pred = _integrated_ensemble(self, features, "learning_ensemble", _window, price, _mode)\n        self._ens_pending.append')
    once('                                tracker.add_sample(now, features, price)\n                                if tracker.window_seconds is None:\n                                    self._ens_add_sample(now, features, price)',
         '                                _mode = "latest20" if tracker.window_seconds is None else ("300s" if tracker.window_seconds == 300 else "other")\n                                _integrated_tracker(self, tracker, now, features, price, window, _mode)\n                                if tracker.window_seconds is None:\n                                    self._ens_add_sample(now, features, price, window, _mode)')
    compile(s,'<composed offline broker>','exec')
    return s


def components(path, feed_globals, bot_globals):
    """Return (feed class, bot method class, actual logistic fixture namespace).

    Supplied fixture globals are trusted, not a sandbox. No broker constructors
    or top-level imports run. Original trading/notification calls must be mocked
    by the test harness. No live configuration or deployment switch exists.
    """
    s=composed_source(path); tree=ast.parse(s)
    feed=lifecycle_fixture_class(path,feed_globals)
    fns=dict(feed_globals)
    for n in next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='PlaywrightScraperFeed').body:
        if isinstance(n,ast.FunctionDef) and n.name in {'get_window','get_latest_prices','get_current_price','has_full_price_window'}:
            # AST annotations are evaluated in the supplied fixture namespace.
            from typing import Optional
            fns.setdefault('Optional',Optional); fns.setdefault('SEQUENCE_LENGTH',20)
            exec(compile(ast.get_source_segment(s,n),'<integrated feed helper>','exec'),fns)
            setattr(feed,n.name,fns[n.name])
    ns=fixture_namespace(path,bot_globals)
    ns.update(_offline_logistic_predict=_logistic_predict,_integrated_sequence=_sequence,
              _integrated_warmup=_warmup,_integrated_tracker=_tracker,_integrated_ensemble=_ensemble)
    names={'execution_loop','learning_loop','_ens_add_sample','maybe_retrain_ensemble'}
    methods={}
    for n in next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='EOLivePredictorBot').body:
        if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name in names:
            exec(compile(ast.get_source_segment(s,n),'<integrated broker method>','exec'),ns)
            methods[n.name]=ns[n.name]
    if set(methods)!=names: raise ValueError('missing broker integration methods')
    return feed,type('IntegratedBrokerFixture',(),methods),ns
