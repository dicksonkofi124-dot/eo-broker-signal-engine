import dataclasses
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from v3_adaptive_session import Health, Policy, SessionManager, evidence, wilson

SHA='8518acecea33f16b4dea85cabc636b43985ce57dccaf737aa431ea2553bfe69f'
NOW=1800000000
ANCHOR=NOW-660*100
class AdaptiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name).resolve()/'adaptive-session.sqlite3'
        self.j=sqlite3.connect(':memory:'); self.addCleanup(self.j.close)
        self.j.executescript('''CREATE TABLE metadata(mode,anchor,created); CREATE TABLE forecasts(id PRIMARY KEY,slot,purpose,recorded,due,entry,evidence); CREATE TABLE outcomes(id PRIMARY KEY,observed,status,sample_at,exit_price,label);''')
        self.j.execute('INSERT INTO metadata VALUES(?,?,?)',('OFFLINE_INTEGRATED_EVIDENCE_V1',ANCHOR,ANCHOR-1))
        self.m=SessionManager(self.path,NOW); self.addCleanup(self.m.close)
    def rows(self,n=40,wins=40,**kwargs):
        for i in range(n):
            slot=ANCHOR+660*i; p=kwargs.get('p',.6)
            data=dict(mode='OFFLINE_INTEGRATED_EVIDENCE_V1',window={'mode':kwargs.get('mode','300s')},probability=p,attribution={'confidence':kwargs.get('confidence','High'),'generation':{'generation_id':str(i),'source_sha256':kwargs.get('source',SHA),'published_at':slot-1}})
            self.j.execute('INSERT INTO forecasts VALUES(?,?,?,?,?,?,?)',(i,slot,kwargs.get('purpose','execution_ensemble'),slot,slot+300,1.08,json.dumps(data)))
            self.j.execute('INSERT INTO outcomes VALUES(?,?,?,?,?,?)',(i,slot+303,kwargs.get('status','resolved'),slot+300,1.081,int(i<wins)))
    def step(self,t,**kw):
        h=Health(True,0,0,True,True,'conn','gen',t,SHA)
        return self.m.evaluate(t,dataclasses.replace(h,**kw),self.j)
    def opened(self):
        self.rows()
        for i in range(0,61,5): self.step(NOW+i)
        self.assertEqual(self.m.state,'OPEN')
    def test_warmup(self): self.assertEqual(self.step(NOW)['state'],'WARMING_UP')
    def test_wilson(self): self.assertLess(wilson(18,30),1/1.85); self.assertGreater(wilson(27,30),1/1.85)
    def test_dwell(self):
        self.rows()
        for i in range(0,60,5): self.assertNotEqual(self.step(NOW+i)['state'],'OPEN')
        self.assertEqual(self.step(NOW+60)['state'],'OPEN')
    def test_not_live(self): self.opened(); self.assertFalse(self.m.status()['live_gate_open'])
    def test_bad_performance(self): self.rows(wins=20); self.assertEqual(self.step(NOW)['state'],'CLOSED')
    def test_minimum(self): self.rows(n=29,wins=29); self.assertEqual(self.step(NOW)['state'],'WARMING_UP')
    def test_stale(self): self.opened(); self.assertEqual(self.step(NOW+61,tick_age=6)['state'],'COOLDOWN')
    def test_sample_stale(self): self.opened(); self.assertEqual(self.step(NOW+61,sample_age=4)['state'],'COOLDOWN')
    def test_identity(self): self.opened(); self.assertEqual(self.step(NOW+61,identity_ok=False)['state'],'COOLDOWN')
    def test_risk(self): self.opened(); self.assertEqual(self.step(NOW+61,risk_ok=False)['state'],'COOLDOWN')
    def test_gap(self): self.opened(); self.assertEqual(self.step(NOW+66)['state'],'COOLDOWN')
    def test_continuity(self): self.opened(); self.assertEqual(self.step(NOW+61,continuity='other')['state'],'COOLDOWN')
    def test_cooldown(self):
        self.opened(); self.step(NOW+61,risk_ok=False)
        for i in range(62,361,5): self.assertNotEqual(self.step(NOW+i)['state'],'OPEN')
    def test_restart(self):
        self.opened(); sid=self.m.session; self.m.close(); self.m=SessionManager(self.path,NOW+62); self.addCleanup(self.m.close)
        self.assertEqual(self.m.state,'COOLDOWN'); self.assertEqual(self.m.db.execute('SELECT kind,session FROM events ORDER BY id').fetchall(),[('OPEN',sid),('CLOSED',sid)])
    def test_duplicate_events(self): self.opened(); self.step(NOW+61); self.assertEqual(self.m.db.execute('SELECT COUNT(*) FROM events').fetchone()[0],1)
    def test_clock(self): self.opened(); self.assertEqual(self.step(NOW)['state'],'UNAVAILABLE')
    def test_learning_excluded(self): self.rows(purpose='learning_ensemble'); self.assertEqual(self.step(NOW)['n'],0)
    def test_latest20_excluded(self): self.rows(mode='latest20'); self.assertEqual(self.step(NOW)['n'],0)
    def test_low_confidence(self): self.rows(confidence='Low'); self.assertEqual(self.step(NOW)['n'],0)
    def test_other_source(self): self.rows(source='foreign'); self.assertEqual(self.step(NOW)['n'],0)
    def test_void(self): self.rows(status='VOID:restart'); self.assertEqual(self.step(NOW)['n'],0)
    def test_database_failure(self): self.opened(); self.j.close(); self.assertEqual(self.step(NOW+61)['state'],'UNAVAILABLE')
    def test_policy_floor(self):
        with self.assertRaises(ValueError): Policy(min_n=10)
    def test_writer_lock(self):
        with self.assertRaises(BlockingIOError): SessionManager(self.path,NOW)
    def test_integrated_adapter(self):
        from types import SimpleNamespace as S
        self.rows()
        clock=[NOW]
        journal=S(now=lambda:clock[0],db=self.j)
        trace=S(status=lambda now:dict(poisoned=False,regular_since=NOW-300,last_tick_received=now,epoch='e',connection='c'))
        integrated=S(journal=journal,trace=trace,poll=lambda:True,failed=False,samples=[(NOW,1.08)])
        model=S(generation=S(generation_id='g',source_sha256=SHA),is_ready=True)
        for i in range(0,61,5):
            clock[0]=NOW+i; integrated.samples=[(clock[0],1.08)]
            result=self.m.poll_integrated(integrated,model,risk_ok=True)
        self.assertEqual(result['state'],'OPEN')
        integrated.failed=True
        clock[0]+=1
        self.assertEqual(self.m.poll_integrated(integrated,model,risk_ok=True)['state'],'COOLDOWN')
    def test_generation_rotation(self):
        self.opened(); self.assertEqual(self.step(NOW+61,generation='new')['state'],'OPEN')
    def test_stale_health_observation(self):
        self.opened(); self.assertEqual(self.step(NOW+61,observed_at=NOW)['state'],'COOLDOWN')
