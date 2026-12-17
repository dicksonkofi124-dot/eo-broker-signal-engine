import unittest
from v3_identity_telemetry import OfflineSessionTrace, event, public_rows, MODE

E='a'*32; C='b'*32; D='c'*32; T=1000.0

def row(a=142, active=1, **kw):
    return dict(id=a,name='EUR / USD' if a==142 else 'EUR / USD (OTC)',symbol='EURUSD',
                digits=6,asset_type=1,asset_groups=[4],is_active=active,is_visible=True,**kw)

class TraceTests(unittest.TestCase):
    def setUp(self):
        self.t=OfflineSessionTrace(E); self.seq=0
    def send(self,k,at,conn=C,delay=0,**kw):
        self.seq+=1
        return self.t.ingest(event(epoch=E,sequence=self.seq,dropped=0,connection=conn,at=at,kind=k,**kw),at+delay)
    def begin(self,a=142):
        self.assertTrue(self.send('open',T))
        self.assertTrue(self.send('select',T+1,asset_id=a))
        self.assertTrue(self.send('catalogue',T+2,rows=[row(a)],complete=False))
        self.tick(T+3,a)
    def tick(self,at,a=142,**kw):
        return self.send('tick',at,asset_id=a,price=1.07,captured_at=at,**kw)
    def test_sanitize(self):
        self.assertEqual(public_rows([row(secret='never'),{'id':999,'secret':'x'}],T),[row()])
    def test_sanitize_copy(self):
        r=row(); out=public_rows([r],T); r['asset_groups'].append(9); self.assertEqual(out,[row()])
    def test_duplicate_rows(self):
        with self.assertRaises(ValueError): public_rows([row(),row()],T)
    def test_conflicting_name(self):
        r=row(); r['name']='EUR / USD (OTC)'
        with self.assertRaises(ValueError): public_rows([r],T)
    def test_regular(self):
        self.begin(); self.assertTrue(self.t.covers(T+3,T+3,T+3))
        s=self.t.status(T+3); self.assertEqual(s['mode'],MODE); self.assertFalse(s['live_binding_allowed']); self.assertFalse(s['deployment_authorized'])
    def test_otc(self):
        self.begin(245); self.assertFalse(self.t.covers(T+3,T+3,T+3))
    def test_no_future_coverage(self):
        self.begin(); self.assertFalse(self.t.covers(T+3,T+603,T+3))
    def test_no_backdating(self):
        self.begin(); self.assertFalse(self.t.covers(T+2,T+3,T+3))
    def test_received_time_start(self):
        self.send('open',T); self.send('select',T+1,asset_id=142); self.send('catalogue',T+2,rows=[row()],complete=False)
        self.tick(T+3,delay=1); self.assertFalse(self.t.covers(T+3,T+3,T+4)); self.assertTrue(self.t.covers(T+4,T+4,T+4))
    def test_603_second_coverage_with_renewals(self):
        self.begin()
        for i in range(4,614):
            if i%60==0: self.send('catalogue',T+i,rows=[row()],complete=False)
            self.tick(T+i)
        self.assertTrue(self.t.covers(T+3,T+606,T+613))
    def test_unrelated_delta_never_renews(self):
        self.begin()
        for i in range(4,123):
            if i==60: self.send('catalogue',T+i,rows=[{'id':999}],complete=False)
            self.tick(T+i)
        self.assertFalse(self.t.covers(T+3,T+122,T+122)); self.assertIsNone(self.t.since)
    def test_expiry_not_bridged_by_late_refresh(self):
        self.begin()
        for i in range(4,122): self.tick(T+i)
        self.send('catalogue',T+122,rows=[row()],complete=False); self.tick(T+123)
        self.assertFalse(self.t.covers(T+3,T+123,T+123)); self.assertTrue(self.t.covers(T+123,T+123,T+123))
    def test_tick_gap(self):
        self.begin(); self.tick(T+9); self.assertFalse(self.t.covers(T+3,T+9,T+9)); self.assertEqual(self.t.since,T+9)
    def test_tick_expiry_query(self):
        self.begin(); self.assertFalse(self.t.covers(T+3,T+3,T+9))
    def test_close(self):
        self.begin(); self.send('close',T+4); self.assertIsNone(self.t.status(T+4)['regular_since'])
    def test_reconnect_no_inherit(self):
        self.begin(); self.send('open',T+4,conn=D); self.send('select',T+5,conn=D,asset_id=142); self.tick(T+6,conn=D); self.assertIsNone(self.t.since)
    def test_old_connection_poison(self):
        self.begin(); self.send('open',T+4,conn=D); self.assertFalse(self.tick(T+5)); self.assertTrue(self.t.poisoned)
    def test_connection_reuse(self):
        self.begin(); self.assertFalse(self.send('open',T+4)); self.assertTrue(self.t.poisoned)
    def test_rotation(self):
        self.begin(); self.send('select',T+4,asset_id=245); self.send('select',T+5,asset_id=142); self.tick(T+6); self.assertIsNone(self.t.since)
    def test_wrong_asset(self):
        self.begin(); self.assertFalse(self.tick(T+4,245)); self.assertTrue(self.t.poisoned)
    def test_inactive(self):
        self.begin(); self.send('catalogue',T+4,rows=[row(active=0)],complete=False); self.tick(T+5); self.assertIsNone(self.t.since)
    def test_complete_absence(self):
        self.begin(); self.send('catalogue',T+4,rows=[],complete=True); self.assertIsNone(self.t.since)
    def test_partial_absence(self):
        self.begin(); self.send('catalogue',T+4,rows=[],complete=False); self.tick(T+5); self.assertTrue(self.t.covers(T+3,T+5,T+5))
    def test_gap_poison(self):
        self.begin(); self.seq+=1; self.assertFalse(self.tick(T+4)); self.assertFalse(self.tick(T+5))
    def test_dropped_poison(self):
        self.begin(); m=event(epoch=E,sequence=self.seq+1,dropped=1,connection=C,at=T+4,kind='close'); self.assertFalse(self.t.ingest(m,T+4))
    def test_replay(self):
        self.begin(); self.seq-=1; self.assertFalse(self.tick(T+4))
    def test_foreign_epoch(self):
        self.begin(); m=event(epoch=D,sequence=self.seq+1,dropped=0,connection=C,at=T+4,kind='close'); self.assertFalse(self.t.ingest(m,T+4))
    def test_receive_delay(self):
        self.begin(); self.assertFalse(self.tick(T+4,delay=3)); self.assertTrue(self.t.poisoned)
    def test_future(self):
        self.begin(); self.assertFalse(self.tick(T+4,delay=-1))
    def test_backwards(self):
        self.begin(); self.assertFalse(self.tick(T+2))
    def test_query_backwards(self):
        self.begin(); self.assertTrue(self.t.status(T+2)['poisoned'])
    def test_sample_match(self):
        self.begin(); self.send('sample',T+4,asset_id=142,price=1.07,captured_at=T+3); self.tick(T+5); self.assertTrue(self.t.covers(T+3,T+5,T+5))
    def test_sample_mismatch(self):
        self.begin(); self.send('sample',T+4,asset_id=142,price=1.071,captured_at=T+3); self.tick(T+5); self.assertFalse(self.t.covers(T+3,T+5,T+5))
    def test_raw_field_rejected(self):
        self.begin(); m=event(epoch=E,sequence=self.seq+1,dropped=0,connection=C,at=T+4,kind='catalogue',rows=[row()],complete=False); m['rows'][0]['secret']='x'; self.assertFalse(self.t.ingest(m,T+4))
    def test_boolean_sequence(self):
        m=event(epoch=E,sequence=1,dropped=0,connection=C,at=T,kind='open'); m['sequence']=True; self.assertFalse(self.t.ingest(m,T))
    def test_v1_rejected(self):
        m=event(epoch=E,sequence=1,dropped=0,connection=C,at=T,kind='open'); m['version']=1; self.assertFalse(self.t.ingest(m,T))
    def test_overflow_query(self):
        self.begin(); self.assertTrue(self.t.status(10**1000)['poisoned'])
    def test_catalogue_before_selection_not_reused(self):
        self.send('open',T); self.send('catalogue',T+1,rows=[row()],complete=False); self.send('select',T+2,asset_id=142); self.tick(T+3); self.assertIsNone(self.t.since)
    def test_sample_cannot_advance_coverage(self):
        self.begin(); self.send('sample',T+4,asset_id=142,price=1.07,captured_at=T+3); self.assertFalse(self.t.covers(T+3,T+4,T+4))
    def test_conflicting_tick(self):
        self.begin(); self.assertFalse(self.send('tick',T+3,asset_id=142,price=1.071,captured_at=T+3)); self.assertTrue(self.t.poisoned)

if __name__=='__main__': unittest.main()
