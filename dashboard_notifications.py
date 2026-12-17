"""Read-only adaptive notification, settlement and delivery health projection."""
import json
import sqlite3
import time
from pathlib import Path

STALE_AFTER = 15


def snapshot(path, now=None):
    now=time.time() if now is None else now
    db=sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True,timeout=1)
    db.row_factory=sqlite3.Row
    try:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        queue=dict(db.execute("SELECT status,COUNT(*) FROM queue GROUP BY status").fetchall())
        signals=[dict(r) for r in db.execute("""SELECT id,forecast_id,session_id,created,direction,probability,entry,expires,
            payout,outcome,exit,settled,delivery_state FROM signals ORDER BY created DESC LIMIT 250""")]
        sessions=[dict(r) for r in db.execute("""SELECT s.id,s.opened,s.closed,s.close_reason,s.preliminary_at,s.final_at,s.payout,
            (SELECT COUNT(*) FROM research_forecasts WHERE session_id=s.id) research_forecasts,
            (SELECT COUNT(*) FROM signals WHERE session_id=s.id) qualified_paper_signals,
            (SELECT COUNT(*) FROM signals WHERE session_id=s.id AND delivery_state='delivered') delivered_signals,
            (SELECT COUNT(*) FROM signals WHERE session_id=s.id AND delivery_state='delivered' AND outcome IS NULL) pending
            FROM sessions s ORDER BY opened DESC LIMIT 100""")]
        summaries=[dict(r) for r in db.execute("SELECT session_id,kind,created,body FROM summaries ORDER BY created DESC LIMIT 200")]
        outcomes=dict(db.execute("SELECT outcome,COUNT(*) FROM signals WHERE delivery_state='delivered' AND outcome IS NOT NULL GROUP BY outcome").fetchall())
        wins=outcomes.get('WIN',0); losses=outcomes.get('LOSS',0); decided=wins+losses
        modeled=db.execute("SELECT COALESCE(SUM(CASE outcome WHEN 'WIN' THEN payout WHEN 'LOSS' THEN -1.0 ELSE 0 END),0) FROM signals WHERE delivery_state='delivered' AND outcome IS NOT NULL").fetchone()[0]
        sources={}
        for r in db.execute("SELECT name,status,observed,detail FROM source_state"):
            age=None if r['observed'] is None else max(0,now-r['observed'])
            status=r['status'] if age is not None and age<=STALE_AFTER else 'stale' if age is not None else 'unavailable'
            detail=None
            try: detail=json.loads(r['detail']) if r['detail'] else None
            except (ValueError,TypeError): detail={'message':r['detail']}
            sources[r['name']]={'status':status,'observed':r['observed'],'age_seconds':age,'detail':detail}
        adaptive=sources.get('adaptive',{'status':'unavailable','observed':None,'age_seconds':None,'detail':None})
        evidence=sources.get('evidence',{'status':'unavailable','observed':None,'age_seconds':None,'detail':None})
        try: adaptive_state=adaptive['detail'] or {}
        except Exception: adaptive_state={}
        return {'mode':'SHADOW_ADAPTIVE_NOTIFICATIONS_V1','deployment_authorized':False,
                'adaptive_gate':adaptive_state,'sessions':sessions,'summaries':summaries,'signals':signals,
                'research_forecasts':db.execute("SELECT COUNT(*) FROM research_forecasts").fetchone()[0],
                'qualified_paper_signals':db.execute("SELECT COUNT(*) FROM signals").fetchone()[0],
                'delivered_signals':db.execute("SELECT COUNT(*) FROM signals WHERE delivery_state='delivered'").fetchone()[0],
                'outcomes':{'WIN':wins,'LOSS':losses,'TIE':outcomes.get('TIE',0),'VOID':outcomes.get('VOID',0),
                            'pending':db.execute("SELECT COUNT(*) FROM signals WHERE delivery_state='delivered' AND outcome IS NULL").fetchone()[0],
                            'resolved_win_rate':wins/decided if decided else None,
                            'modeled_paper_return_units':modeled},
                'health':{'sources':sources,'adaptive_status':adaptive['status'],'evidence_status':evidence['status'],
                          'queue':queue,'pending_notifications':queue.get('pending',0)+queue.get('retry',0),
                          'uncertain':queue.get('uncertain',0),'failed':queue.get('failed',0),
                          'subscribers':db.execute("SELECT COUNT(*) FROM subscribers WHERE opted_in=1").fetchone()[0],
                          'pending_settlements':db.execute("SELECT COUNT(*) FROM signals WHERE delivery_state='delivered' AND outcome IS NULL").fetchone()[0],
                          'available':adaptive['status']=='available' and evidence['status']=='available'}}
    finally:
        db.close()
