import asyncio
import json
import math
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from dashboard_notifications import snapshot
from telegram_notifications import NotificationStore, dispatch_one, notification_worker, STALE_AFTER
from v3_adaptive_session import Policy, SessionManager, MODE as ADAPTIVE_MODE, AUDITED_SOURCE_SHA256
from v3_integrated_evidence import MODE as EVIDENCE_MODE
from v3_integrated_evidence import EvidenceJournal, IntegratedEvidence, Window, MODE as INTEGRATED_MODE
from v3_candidate_adapter import features as candidate_features


class FakeResponse:
    def __init__(self, status=200, data=None):
        self.status_code=status
        self.data=data or {'ok':True,'result':{'message_id':1,'chat':{'id':1}}}
    def json(self): return self.data


class FakeClient:
    def __init__(self, responses=()): self.responses=list(responses);self.calls=[]
    async def post(self,url,json):
        self.calls.append(json)
        response=self.responses.pop(0) if self.responses else FakeResponse()
        if isinstance(response,BaseException): raise response
        return response


class NotificationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name).resolve()
        self.directory=self.root/'notification-state'
        self.now=1000.0
        self.store=NotificationStore(self.directory,clock=lambda:self.now)
        self.addCleanup(self.store.close)
        self.store.opt_in('101','Ada');self.store.opt_in('202','Bo')
        self.adaptive_path=self.root/'adaptive-session.sqlite3'
        self.manager=SessionManager(self.adaptive_path,self.now,Policy(payout=.9))
        self.addCleanup(self.manager.close)
        self.evidence_path=self.root/'integrated-evidence.sqlite3'
        with sqlite3.connect(self.evidence_path) as db:
            db.executescript("""CREATE TABLE metadata(mode TEXT,anchor INTEGER,created REAL);
                CREATE TABLE forecasts(id TEXT PRIMARY KEY,slot INTEGER,purpose TEXT,recorded REAL,due REAL,entry REAL,evidence TEXT);
                CREATE TABLE outcomes(id TEXT PRIMARY KEY,observed REAL,status TEXT,sample_at REAL,exit_price REAL,label INTEGER);
                INSERT INTO metadata VALUES('OFFLINE_INTEGRATED_EVIDENCE_V1',600,500);""")
        os.chmod(self.evidence_path,0o600)
        self.session=self.open_session()

    def open_session(self,sid=None,at=1001):
        self.manager._save('OPEN','qualified',at)
        self.session=self.manager.session
        self.store.consume_adaptive(self.adaptive_path)
        return self.session

    def close_session(self,at=1010):
        self.manager._save('CLOSED','fixture close',at)
        self.store.consume_adaptive(self.adaptive_path)

    def add_forecast(self,ident='f-1',recorded=1002,due=None,entry=1.08,probability=.7):
        due=int(recorded)+300 if due is None else due
        receipt={'mode':EVIDENCE_MODE,'probability':probability,
                 'window':{'mode':'300s'},
                 'attribution':{'confidence':'High','generation':{
                     'generation_id':'fixture-model-v1','source_sha256':AUDITED_SOURCE_SHA256,
                     'published_at':recorded-1}},
                 'risk_qualification':{'approved':True,'forecast_id':ident,
                     'session_id':self.session,'recorded':recorded}}
        with sqlite3.connect(self.evidence_path) as db:
            db.execute('INSERT INTO forecasts VALUES(?,?,?,?,?,?,?)',(ident,int(recorded),'execution_ensemble',recorded,due,entry,json.dumps(receipt)))
        return ident

    def add_outcome(self,ident='f-1',observed=1305,status='resolved',label=1,exit_price=1.081):
        with sqlite3.connect(self.evidence_path) as db:
            db.execute('INSERT OR REPLACE INTO outcomes VALUES(?,?,?,?,?,?)',(ident,observed,status,observed-1,exit_price,label))

    def dispatch_pending(self,client,until_kind=None):
        for _ in range(100):
            item=self.store.next()
            if not item:return
            if until_kind and item['kind']==until_kind:return
            asyncio.run(dispatch_one(self.store,client,'test-token'))

    def test_incumbent_subscriber_api_preserves_opt_out(self):
        self.assertEqual(set(self.store.opted_in()), {'101', '202'})
        self.store.opt_out('101')
        self.store.import_subscriber('101', 'Ada')
        self.assertEqual(set(self.store.opted_in()), {'202'})
        self.store.opt_in('101', 'Ada')
        self.assertEqual(set(self.store.opted_in()), {'101', '202'})

    def test_consumes_real_adaptive_events_with_original_ids_and_no_open_summary(self):
        sid=self.session
        self.assertEqual(self.store.db.execute('SELECT id FROM sessions').fetchone()[0],sid)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM summaries WHERE kind='preliminary'").fetchone()[0],0)
        # Replaying the same durable event stream is idempotent.
        before=self.store.db.execute("SELECT COUNT(*) FROM queue WHERE kind='gate_open'").fetchone()[0]
        self.store.consume_adaptive(self.adaptive_path)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM queue WHERE kind='gate_open'").fetchone()[0],before)
        detail=json.loads(self.store.db.execute("SELECT detail FROM source_state WHERE name='adaptive'").fetchone()[0])
        self.assertEqual(detail['mode'],ADAPTIVE_MODE)

    def test_forecast_attribution_and_transactional_idempotent_reconciliation(self):
        ident=self.add_forecast()
        self.assertTrue(self.store.reconcile_evidence(self.evidence_path,now=1003))
        self.assertTrue(self.store.reconcile_evidence(self.evidence_path,now=1004))
        row=self.store.db.execute('SELECT id,forecast_id,session_id,payout FROM signals').fetchone()
        self.assertEqual((row['forecast_id'],row['session_id'],row['payout']),(ident,self.session,.9))
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM queue WHERE kind='signal'").fetchone()[0],2)

    def test_close_summary_waits_for_reconciliation_and_final_waits_for_late_outcome(self):
        self.add_forecast()
        self.store.reconcile_evidence(self.evidence_path,now=1003);self.now=1003
        self.store.db.execute("UPDATE queue SET status='sent' WHERE kind='gate_open'");self.store.db.commit()
        class Delivered:
            async def post(self,url,json):
                cid=int(json['chat_id'])
                return FakeResponse(data={'ok':True,'result':{'message_id':cid,'chat':{'id':cid}}})
        for _ in range(2): asyncio.run(dispatch_one(self.store,Delivered(),'token'));self.now+=1.1
        self.close_session()
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM summaries").fetchone()[0],0)
        self.store.reconcile_evidence(self.evidence_path,now=1011)
        prelim=self.store.db.execute("SELECT body FROM summaries WHERE kind='preliminary'").fetchone()[0]
        self.assertIn('delivered signals 1',prelim)
        self.assertIn('pending settlements 1',prelim)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM summaries WHERE kind='final'").fetchone()[0],0)
        self.now=1310;self.add_outcome()
        self.store.reconcile_evidence(self.evidence_path,now=1310)
        final=self.store.db.execute("SELECT body FROM summaries WHERE kind='final'").fetchone()[0]
        self.assertIn('WIN 1 / LOSS 0 / TIE 0 / VOID 0',final)
        self.assertIn('Modeled paper return +0.90u',final)
        self.assertIn('not actual trading profit',final)
        self.assertIsNone(self.store.register_forecast('after-final',1004,1400,1.08,
                          {'mode':EVIDENCE_MODE,'probability':.7},now=1310))
        self.store.reconcile_evidence(self.evidence_path,now=1311)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM summaries WHERE kind='final'").fetchone()[0],1)

    def test_late_outcome_after_close_replies_to_each_subscriber_original_message(self):
        self.add_forecast()
        self.store.reconcile_evidence(self.evidence_path,now=1003)
        class ChatClient:
            def __init__(self):self.calls=[]
            async def post(self,url,json):
                self.calls.append(json)
                cid=str(json['chat_id'])
                return FakeResponse(data={'ok':True,'result':{'message_id':100 if cid=='101' else 200,'chat':{'id':int(cid)}}})
        client=ChatClient()
        # Deliver gate-open messages and signal to both subscribers.
        self.now=1003
        for _ in range(4):
            asyncio.run(dispatch_one(self.store,client,'token'));self.now+=1.1
        maps=dict(self.store.db.execute('SELECT chat_id,message_id FROM message_map'))
        self.assertEqual(maps,{'101':100,'202':200})
        self.close_session()
        self.now=1310;self.add_outcome()
        self.store.reconcile_evidence(self.evidence_path,now=1310)
        replies=[tuple(r) for r in self.store.db.execute("SELECT chat_id,reply_to FROM queue WHERE kind='outcome' ORDER BY chat_id")]
        self.assertEqual(replies,[('101',100),('202',200)])
        for chat,reply in replies:
            row=self.store.db.execute("SELECT reply_to FROM queue WHERE kind='outcome' AND chat_id=?",(chat,)).fetchone()
            self.assertEqual(row[0],reply)
        threaded=[]
        for _ in range(20):
            row=self.store.next()
            if not row:break
            self.now=max(self.now,row['due'])
            if row['kind']=='outcome':
                c=FakeClient([FakeResponse(data={'ok':True,'result':{'message_id':300,'chat':{'id':int(row['chat_id'])}}})])
                asyncio.run(dispatch_one(self.store,c,'token'));threaded.extend(c.calls)
            else:
                asyncio.run(dispatch_one(self.store,FakeClient(),'token'))
            self.now+=1.1
        outcome_payloads=[p for p in threaded if 'reply_parameters' in p]
        # `allow_sending_without_reply` is always explicitly false on result replies.
        self.assertTrue(all(p['reply_parameters']['allow_sending_without_reply'] is False for p in outcome_payloads))

    def test_stale_and_closed_session_signals_are_suppressed(self):
        self.add_forecast(due=1302)
        self.store.reconcile_evidence(self.evidence_path,now=1003);self.now=1003
        self.now=1303
        for _ in range(10):
            self.store.claim()
            row=self.store.db.execute("SELECT status FROM queue WHERE kind='signal' LIMIT 1").fetchone()
            if row and row[0]=='suppressed':break
        row=self.store.db.execute("SELECT status,error FROM queue WHERE kind='signal'").fetchone()
        self.assertEqual((row['status'],row['error']),('suppressed','signal expired'))
        self.assertIsNone(self.store.register_forecast('unknown',999,1400,1.08,{'mode':EVIDENCE_MODE,'probability':.7},now=1003))
        self.close_session(1010)
        self.add_forecast('closed-new',1011,1400)
        self.store.reconcile_evidence(self.evidence_path,now=1012)
        self.assertIsNone(self.store.db.execute("SELECT 1 FROM signals WHERE forecast_id='closed-new'").fetchone())

    def test_signal_created_before_close_but_reconciled_after_is_attributed_but_not_dispatched(self):
        ident=self.add_forecast(recorded=1005,due=1305)
        self.close_session(1010)
        self.store.reconcile_evidence(self.evidence_path,now=1011)
        row=self.store.db.execute('SELECT session_id,delivery_state FROM signals WHERE forecast_id=?',(ident,)).fetchone()
        self.assertEqual((row['session_id'],row['delivery_state']),(self.session,'suppressed'))
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM queue WHERE kind='signal'").fetchone()[0],0)

    def test_restart_quarantines_interrupted_send_without_retry(self):
        self.add_forecast();self.store.reconcile_evidence(self.evidence_path,now=1003);self.now=1003
        self.store.db.execute("UPDATE queue SET status='sent' WHERE kind='gate_open'");self.store.db.commit()
        item=self.store.claim();self.assertEqual(item['kind'],'signal')
        self.store.db.execute("UPDATE queue SET status='sent' WHERE id!=?",(item['id'],));self.store.db.commit()
        self.store.close()
        self.store=NotificationStore(self.directory,clock=lambda:self.now)
        self.addCleanup(self.store.close)
        self.assertEqual(self.store.health()['uncertain'],1)
        self.assertIsNone(self.store.claim())

    def test_original_reply_missing_and_invalid_response_are_never_unthreaded(self):
        self.add_forecast();self.store.reconcile_evidence(self.evidence_path,now=1003);self.now=1003
        class ChatClient:
            async def post(self,url,json):
                cid=int(json['chat_id'])
                return FakeResponse(data={'ok':True,'result':{'message_id':cid+10,'chat':{'id':cid}}})
        for _ in range(4):
            asyncio.run(dispatch_one(self.store,ChatClient(),'token'));self.now+=1.1
        self.close_session();self.now=1310;self.add_outcome();self.store.reconcile_evidence(self.evidence_path,now=1310)
        # The native reply parameter forbids fallback; Telegram's missing target is a terminal failure.
        out=self.store.db.execute("SELECT id FROM queue WHERE kind='outcome' AND chat_id='101'").fetchone()[0]
        self.store.db.execute("UPDATE queue SET status='sent' WHERE kind!='outcome'");self.store.db.commit()
        client=FakeClient([FakeResponse(400,{'ok':False,'description':'message to be replied not found'})])
        asyncio.run(dispatch_one(self.store,client,'token'))
        self.assertIn('reply_parameters',client.calls[0])
        self.assertFalse(client.calls[0]['reply_parameters']['allow_sending_without_reply'])
        self.assertEqual(self.store.db.execute("SELECT status FROM queue WHERE id=?",(out,)).fetchone()[0],'failed')

    def test_returned_telegram_identifiers_are_validated_before_message_mapping(self):
        self.add_forecast();self.store.reconcile_evidence(self.evidence_path,now=1003);self.now=1003
        self.store.db.execute("UPDATE queue SET status='sent' WHERE kind='gate_open'");self.store.db.commit()
        client=FakeClient([FakeResponse(data={'ok':True,'result':{'message_id':True,'chat':{'id':101}}})])
        asyncio.run(dispatch_one(self.store,client,'token'))
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM message_map").fetchone()[0],0)
        self.assertEqual(self.store.health()['uncertain'],1)

    def test_identifier_validation_optout_recheck_and_rate_limit_retry(self):
        self.add_forecast();self.store.reconcile_evidence(self.evidence_path,now=1003);self.now=1003
        self.store.opt_out('101')
        class ValidChats:
            def __init__(self):self.calls=[]
            async def post(self,url,json):
                self.calls.append(json);cid=int(json['chat_id'])
                return FakeResponse(data={'ok':True,'result':{'message_id':cid+1,'chat':{'id':cid}}})
        client=ValidChats()
        for _ in range(4):
            asyncio.run(dispatch_one(self.store,client,'token'));self.now+=1.1
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM message_map WHERE chat_id='101'").fetchone()[0],0)
        self.assertEqual(self.store.db.execute("SELECT opted_in FROM subscribers WHERE chat_id='101'").fetchone()[0],0)
        self.assertFalse(any(str(call['chat_id'])=='101' for call in client.calls))
        self.store.opt_in('101')
        now=self.now
        self.add_forecast('rate-limited',recorded=now)
        self.store.reconcile_evidence(self.evidence_path,now=now)
        self.store.db.execute("UPDATE queue SET status='sent' WHERE kind='gate_open'");self.store.db.commit()
        item=self.store.next();self.assertEqual(item['kind'],'signal')
        class Rate(FakeClient):
            async def post(self,url,json):
                self.calls.append(json);return FakeResponse(429,{'ok':False,'parameters':{'retry_after':12}})
        rate=Rate();asyncio.run(dispatch_one(self.store,rate,'token'))
        state=self.store.db.execute("SELECT status,due FROM queue WHERE id=?",(item['id'],)).fetchone()
        self.assertEqual(state['status'],'retry');self.assertGreaterEqual(state['due'],self.now+12)

    def test_weak_or_invalid_predictions_during_open_are_research_only(self):
        self.add_forecast('weak',probability=.51)
        self.add_forecast('low-confidence',recorded=1003,probability=.8)
        with sqlite3.connect(self.evidence_path) as db:
            raw=json.loads(db.execute("SELECT evidence FROM forecasts WHERE id='low-confidence'").fetchone()[0])
            raw['attribution']['confidence']='Medium'
            db.execute("UPDATE forecasts SET evidence=? WHERE id='low-confidence'",(json.dumps(raw),))
        self.assertTrue(self.store.reconcile_evidence(self.evidence_path,now=1004))
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM signals").fetchone()[0],0)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM research_forecasts WHERE qualification!='' ").fetchone()[0],2)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM queue WHERE kind='signal'").fetchone()[0],0)

    def test_stale_or_unavailable_adaptive_state_suppresses_open_and_signal_dispatch(self):
        self.add_forecast();self.store.reconcile_evidence(self.evidence_path,now=1003);self.now=1003
        self.store.set_source('adaptive','available',json.dumps({'state':'OPEN','session':self.session,'reason':'qualified'}),observed=900)
        client=FakeClient()
        asyncio.run(dispatch_one(self.store,client,'token'))
        self.assertFalse(client.calls)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM queue WHERE status='suppressed'").fetchone()[0],4)

    def test_subscriber_suppression_does_not_erase_another_successful_delivery(self):
        self.add_forecast();self.store.reconcile_evidence(self.evidence_path,now=1003);self.now=1003
        self.store.db.execute("UPDATE queue SET status='sent' WHERE kind='gate_open'");self.store.db.commit()
        class ChatResponse:
            async def post(self,url,json):
                cid=int(json['chat_id']);return FakeResponse(data={'ok':True,'result':{'message_id':cid+500,'chat':{'id':cid}}})
        asyncio.run(dispatch_one(self.store,ChatResponse(),'token'))
        self.store.opt_out('202')
        asyncio.run(dispatch_one(self.store,ChatResponse(),'token'))
        self.assertEqual(self.store.db.execute("SELECT delivery_state FROM signals").fetchone()[0],'delivered')
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM message_map").fetchone()[0],1)

    def test_genuine_integrated_evidence_payload_uses_durable_forecast_slot_and_abstains_without_risk(self):
        from telegram_notifications import NotificationStore
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp).resolve();slot=1800000360;now=[slot-60];clock=lambda:now[0]
            evidence_path=root/'integrated-evidence.sqlite3'
            journal=EvidenceJournal(evidence_path,slot,create=True,clock=clock)
            try:
                now[0]=slot
                integrated=IntegratedEvidence(journal,'a'*32)
                self.assertTrue(journal.reserve(slot,'execution_ensemble'))
                prices=tuple(1.08+i*.00001+math.sin(i)*.00002 for i in range(20))
                points=tuple((slot-57+i*3,price) for i,price in enumerate(prices))
                window=Window('a'*32,'b'*32,142,slot-60,AUDITED_SOURCE_SHA256,'300s',points,points)
                integrated.trace.connection='b'*32
                integrated.trace.since=slot-60
                integrated.trace.record=SimpleNamespace(evidence_sha256=AUDITED_SOURCE_SHA256)
                integrated._valid=lambda _now: True
                ident=integrated._record(slot,'execution_ensemble',window,candidate_features(prices),.8,
                    {'generation':{'generation_id':'actual-producer-fixture','source_sha256':AUDITED_SOURCE_SHA256,
                                   'published_at':slot-1},'confidence':'High'})
                payload=json.loads(journal.db.execute("SELECT evidence FROM forecasts WHERE id=?",(ident,)).fetchone()[0])
                self.assertEqual(payload['mode'],INTEGRATED_MODE)
                self.assertNotIn('slot',payload['window'])
                notifications=NotificationStore(root/'notification-state',clock=clock)
                try:
                    notifications.apply_adaptive_event(1,slot-60,'OPEN','actual-session','qualified',payout=.9)
                    notifications.opt_in('101')
                    self.assertTrue(notifications.reconcile_evidence(evidence_path,now=slot))
                    stored=journal.db.execute("SELECT slot,recorded,due FROM forecasts WHERE id=?",(ident,)).fetchone()
                    self.assertEqual((stored[0],stored[1],stored[2]),(slot,slot,slot+300))
                    self.assertEqual(notifications.db.execute("SELECT COUNT(*) FROM signals").fetchone()[0],0)
                    reason=notifications.db.execute("SELECT qualification FROM research_forecasts WHERE forecast_id=?",(ident,)).fetchone()[0]
                    self.assertEqual(reason,'durable per-signal risk approval unavailable')
                finally: notifications.close()
            finally: journal.close()

    def test_preliminary_is_as_of_close_and_neutral_is_never_directional(self):
        self.add_forecast(probability=.7)
        self.add_forecast('neutral',recorded=1003,probability=.5)
        self.store.reconcile_evidence(self.evidence_path,now=1004);self.now=1004
        self.store.db.execute("UPDATE queue SET status='sent' WHERE kind='gate_open'");self.store.db.commit()
        class Delivered:
            async def post(self,url,json):
                cid=int(json['chat_id']);return FakeResponse(data={'ok':True,'result':{'message_id':cid,'chat':{'id':cid}}})
        for _ in range(4): asyncio.run(dispatch_one(self.store,Delivered(),'token'));self.now+=1.1
        self.close_session(1010);self.store.reconcile_evidence(self.evidence_path,now=1011)
        self.add_outcome('f-1',observed=1015,label=1)
        self.store.reconcile_evidence(self.evidence_path,now=1016)
        preliminary=self.store.db.execute("SELECT body FROM summaries WHERE kind='preliminary'").fetchone()[0]
        self.assertIn('pending settlements 1',preliminary)
        self.assertIn('WIN 0 / LOSS 0 / TIE 0 / VOID 0',preliminary)
        final=self.store.db.execute("SELECT body FROM summaries WHERE kind='final'").fetchone()[0]
        self.assertIn('WIN 1 / LOSS 0 / TIE 0 / VOID 0',final)
        self.assertIn('pending settlements 0',final)

    def test_writer_lock_private_directory_worker_shadow_and_dashboard_freshness(self):
        with self.assertRaises(BlockingIOError):NotificationStore(self.directory)
        unsafe=self.root/'not-private';unsafe.mkdir(mode=0o700);os.chmod(unsafe,0o755)
        with self.assertRaises(ValueError):NotificationStore(unsafe)
        self.assertEqual(unsafe.stat().st_mode & 0o777,0o755)
        # Validation mode does not attempt Telegram requests.
        stop=asyncio.Event();stop.set()
        asyncio.run(notification_worker(self.store,'token',enabled=False,stop_event=stop))
        self.assertFalse(self.store.consume_adaptive(self.root/'missing.sqlite3'))
        data=snapshot(self.directory/'notifications.sqlite3',now=self.now)
        self.assertEqual(data['health']['adaptive_status'],'unavailable')
        self.store.set_source('adaptive','available','{}')
        data=snapshot(self.directory/'notifications.sqlite3',now=self.now+STALE_AFTER+1)
        self.assertEqual(data['health']['adaptive_status'],'stale')

    def test_crash_after_source_settlement_is_reconciled_after_restart(self):
        self.add_forecast();self.store.reconcile_evidence(self.evidence_path,now=1003)
        self.close_session();self.now=1310;self.add_outcome()
        # Evidence is durable before the notification-side transaction starts.
        self.store.close()
        self.store=NotificationStore(self.directory,clock=lambda:self.now)
        self.addCleanup(self.store.close)
        self.store.consume_adaptive(self.adaptive_path)
        self.assertTrue(self.store.reconcile_evidence(self.evidence_path,now=1310))
        self.assertEqual(self.store.db.execute("SELECT outcome FROM signals").fetchone()[0],'WIN')
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM summaries WHERE kind='final'").fetchone()[0],1)

    def test_old_session_outcome_survives_new_session_open(self):
        self.add_forecast();self.store.reconcile_evidence(self.evidence_path,now=1003)
        old=self.session
        self.close_session(1010)
        self.manager._save('OPEN','qualified',1020)
        new=self.manager.session
        self.store.consume_adaptive(self.adaptive_path)
        self.assertNotEqual(old,new)
        self.now=1310;self.add_outcome();self.store.reconcile_evidence(self.evidence_path,now=1310)
        row=self.store.db.execute("SELECT session_id,outcome FROM signals").fetchone()
        self.assertEqual((row['session_id'],row['outcome']),(old,'WIN'))
        self.assertEqual(self.store.db.execute("SELECT final_at FROM sessions WHERE id=?",(old,)).fetchone()[0],1310)

    def test_cancellation_quarantines_inflight_delivery(self):
        self.add_forecast();self.store.reconcile_evidence(self.evidence_path,now=1003);self.now=1003
        self.store.db.execute("UPDATE queue SET status='sent' WHERE kind='gate_open'");self.store.db.commit()
        class CancelClient:
            async def post(self,*args,**kwargs):raise asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):asyncio.run(dispatch_one(self.store,CancelClient(),'token'))
        self.assertEqual(self.store.health()['uncertain'],1)


if __name__=='__main__':unittest.main()
