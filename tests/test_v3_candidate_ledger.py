import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from v3_candidate_adapter import Binding, PreviewAdapter
from v3_candidate_ledger import OfflineLedger, MODE
from test_v3_candidate_adapter import ANCHOR, EPOCH, Fake, events, make_binding, refs


class Clock:
    def __init__(self, now): self.now = now
    def __call__(self): return self.now


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)/'candidate-stage2.sqlite3'
        self.clock = Clock(ANCHOR-10)
        self.ledger = OfflineLedger(self.path, ANCHOR, create=True, clock=self.clock)
        self.addCleanup(self.ledger.close)

    def adapter(self, binding=None, at=ANCHOR):
        a = PreviewAdapter(binding or make_binding(), Fake(), ANCHOR)
        for e in events(at): a.ingest(e)
        return a

    def record(self, adapter=None, at=ANCHOR):
        self.clock.now = at+.5
        return self.ledger.record(adapter or self.adapter(at=at),at,refs(at))

    def receipt(self, delta=.0001, sample_at=None):
        decision = ANCHOR
        entry = refs()[0]['entry']
        p = entry+delta
        sample_at = sample_at if sample_at is not None else decision+300
        self.clock.now = decision+304
        return dict(epoch=EPOCH,asset=142,decision=decision,horizon=300,
                    status='resolved',observed=decision+303.5,sample_at=sample_at,
                    exit=p,label=-1 if round(p,5)==round(entry,5) else int(p>entry))

    def settle(self, receipt=None, samples=None, binding=None):
        r = receipt or self.receipt()
        self.ledger.resolve(r, samples if samples is not None else [(r['sample_at'],r['exit'])],binding or make_binding())

    def reopen(self):
        self.ledger.close()
        self.ledger = OfflineLedger(self.path,ANCHOR,clock=self.clock)
        self.addCleanup(self.ledger.close)

    def test_record_all_five(self):
        self.assertTrue(self.record())
        row=self.ledger.db.execute('SELECT preview,recorded FROM decisions').fetchone()
        import json
        p=json.loads(row[0]); self.assertEqual(len(p['probabilities'])+len(p['v3_probabilities']),5)
        self.assertEqual(row[1],ANCHOR+.5)
        self.assertEqual(self.ledger.report()['pending'],1)
        self.assertEqual(self.ledger.report()['mode'],MODE)
        self.assertFalse(self.ledger.report()['deployment_authorized'])
    def test_settlement_win(self):
        self.record(); self.settle()
        self.assertEqual(self.ledger.db.execute('SELECT label FROM outcomes').fetchone()[0],1)
    def test_settlement_loss(self):
        self.record(); self.settle(self.receipt(-.0001))
        self.assertEqual(self.ledger.db.execute('SELECT label FROM outcomes').fetchone()[0],0)
    def test_rounding_tie(self):
        self.record(); self.settle(self.receipt(.00000001)); self.assertEqual(self.ledger.report()['ties'],1)
    def test_equidistant_prefers_later(self):
        self.record(); r=self.receipt(sample_at=ANCHOR+301)
        self.settle(r,[(ANCHOR+299,r['exit']-.0002),(ANCHOR+301,r['exit'])])
    def test_wrong_nearest(self):
        self.record(); r=self.receipt(sample_at=ANCHOR+301)
        with self.assertRaises(ValueError): self.settle(r,[(ANCHOR+300,r['exit']-.0002),(ANCHOR+301,r['exit'])])
        self.assertEqual(self.ledger.report()['pending'],1)
    def test_future_sample(self):
        self.record(); r=self.receipt()
        with self.assertRaises(ValueError): self.settle(r,[(r['observed']+1,r['exit'])])
    def test_missing_sample(self):
        self.record(); r=self.receipt()
        with self.assertRaises(ValueError): self.settle(r,[(ANCHOR+290,r['exit'])])
        self.assertEqual(self.ledger.invalidate_pending('missing_sample'),1)
    def test_generator_not_accepted(self):
        self.record(); r=self.receipt()
        with self.assertRaises(ValueError): self.settle(r,iter([(r['sample_at'],r['exit'])]))
    def test_insert_failure_rolls_back(self):
        self.ledger.db.execute("CREATE TRIGGER reject_insert BEFORE INSERT ON decisions BEGIN SELECT RAISE(ABORT,'test failure'); END")
        with self.assertRaises(sqlite3.IntegrityError): self.record()
        self.assertEqual(self.ledger.report()['decisions'],0)
    def test_wrong_label(self):
        self.record(); r=self.receipt(); r['label']=0
        with self.assertRaises(ValueError): self.settle(r)
    def test_early_resolution(self):
        self.record(); r=self.receipt(); r['observed']=ANCHOR+302
        with self.assertRaises(ValueError): self.settle(r)
    def test_late_resolution(self):
        self.record(); r=self.receipt(); self.clock.now=ANCHOR+311
        with self.assertRaises(ValueError): self.settle(r)
    def test_wrong_epoch(self):
        self.record(); r=self.receipt(); r['epoch']='c'*32
        with self.assertRaises(ValueError): self.settle(r)
    def test_binding_changed(self):
        self.record(); r=self.receipt()
        b=Binding(EPOCH,142,ANCHOR-1000,ANCHOR+5000,'d'*64)
        with self.assertRaises(ValueError): self.settle(r,binding=b)
    def test_binding_too_short(self):
        with self.assertRaises(ValueError): self.record(self.adapter(make_binding(ANCHOR+305)))
    def test_restart_invalidation_and_dedup(self):
        self.record(); self.clock.now=ANCHOR+5; self.reopen()
        self.assertEqual(self.ledger.report()['status'],{'restart':1})
        self.assertEqual(self.ledger.report()['pending'],0)
        with self.assertRaises(ValueError): self.ledger.record(self.adapter(),ANCHOR,refs())
    def test_terminal_outcome_survives_restart(self):
        self.record(); self.settle(); self.reopen()
        self.assertEqual(self.ledger.report()['status'],{'resolved':1})
    def test_invalidation_is_terminal(self):
        self.record(); self.ledger.invalidate_pending('identity_revoked'); r=self.receipt()
        with self.assertRaises(ValueError): self.settle(r)
        self.assertEqual(self.ledger.invalidate_pending('stale_stream'),0)
    def test_duplicate_resolution(self):
        self.record(); self.settle()
        with self.assertRaises(ValueError): self.settle()
    def test_no_overwrite_existing(self):
        with self.assertRaises(FileExistsError): OfflineLedger(self.path,ANCHOR,create=True,clock=self.clock)
    def test_writer_lock(self):
        with self.assertRaises(BlockingIOError): OfflineLedger(self.path,ANCHOR,clock=self.clock)
    def test_lock_separate_from_database(self):
        lock = self.path.with_name(self.path.name+'.writer.lock')
        self.assertTrue(lock.is_file())
        self.assertFalse(os.path.samefile(lock,self.path))
        self.assertEqual(self.ledger.db.execute('PRAGMA synchronous').fetchone()[0],2)
        self.assertEqual(self.ledger.db.execute('PRAGMA journal_mode').fetchone()[0],'delete')
        with sqlite3.connect(self.path.as_uri()+'?mode=ro',uri=True) as reader:
            self.assertEqual(reader.execute('SELECT mode FROM metadata').fetchone()[0],MODE)
    def test_lock_persists_across_reopen(self):
        lock = self.path.with_name(self.path.name+'.writer.lock')
        before = lock.stat().st_ino
        self.reopen()
        self.assertEqual(lock.stat().st_ino,before)
    def test_cross_process_writer_lock(self):
        code = """import sys
from v3_candidate_ledger import OfflineLedger
try:
    with OfflineLedger(sys.argv[1], float(sys.argv[2]), clock=lambda: float(sys.argv[2])-10):
        pass
except BlockingIOError:
    sys.exit(23)
"""
        child = subprocess.run([sys.executable,'-c',code,str(self.path),str(ANCHOR)],
                               capture_output=True,text=True,timeout=10)
        self.assertEqual(child.returncode,23,child.stderr)
        self.ledger.close()
        child = subprocess.run([sys.executable,'-c',code,str(self.path),str(ANCHOR)],
                               capture_output=True,text=True,timeout=10)
        self.assertEqual(child.returncode,0,child.stderr)
    def test_unsafe_lock_rejected(self):
        self.ledger.close()
        lock = self.path.with_name(self.path.name+'.writer.lock')
        lock.unlink()
        lock.symlink_to(self.path)
        before=self.path.read_bytes()
        with self.assertRaises(OSError):
            OfflineLedger(self.path,ANCHOR,clock=self.clock)
        self.assertEqual(before,self.path.read_bytes())
    def test_insecure_lock_permissions_rejected(self):
        self.ledger.close()
        lock = self.path.with_name(self.path.name+'.writer.lock')
        lock.chmod(0o644)
        with self.assertRaises(ValueError):
            OfflineLedger(self.path,ANCHOR,clock=self.clock)
    def test_wrong_database_name(self):
        with self.assertRaises(ValueError): OfflineLedger(self.path.with_name('shadow.sqlite3'),ANCHOR,create=True,clock=self.clock)
    def test_unrelated_database_unchanged(self):
        self.ledger.close(); self.path.unlink()
        with sqlite3.connect(self.path) as db: db.execute('CREATE TABLE existing(x)')
        os.chmod(self.path,0o600); before=self.path.read_bytes()
        with self.assertRaises(sqlite3.Error): OfflineLedger(self.path,ANCHOR,clock=self.clock)
        self.assertEqual(before,self.path.read_bytes())
    def test_late_record(self):
        self.clock.now=ANCHOR+3
        with self.assertRaises(ValueError): self.ledger.record(self.adapter(),ANCHOR,refs())
    def test_clock_backwards(self):
        self.record(); self.clock.now=ANCHOR
        with self.assertRaises(ValueError): self.ledger.invalidate_pending('stale_stream')
    def test_grid_predeclared(self):
        self.ledger.close(); self.path.unlink(); self.clock.now=ANCHOR
        with self.assertRaises(ValueError): OfflineLedger(self.path,ANCHOR,create=True,clock=self.clock)
    def test_pending_blocks_new_slot(self):
        self.record(); self.clock.now=ANCHOR+660+.5
        with self.assertRaises(ValueError): self.ledger.record(self.adapter(at=ANCHOR+660),ANCHOR+660,refs(ANCHOR+660))
    def test_no_replacement_off_grid(self):
        self.clock.now=ANCHOR+60+.5
        with self.assertRaises(ValueError): self.ledger.record(self.adapter(at=ANCHOR+60),ANCHOR+60,refs(ANCHOR+60))
    def test_failed_preview_no_partial_record(self):
        self.clock.now=ANCHOR+.5; bad=refs(); bad[0]['entry']+=.00001
        self.assertFalse(self.ledger.record(self.adapter(),ANCHOR,bad))
        self.assertEqual(self.ledger.report()['decisions'],0)
    def test_duplicate_after_resolution(self):
        self.record(); self.settle(); self.reopen()
        with self.assertRaises(ValueError): self.ledger.record(self.adapter(),ANCHOR,refs())
    def test_second_grid_slot_after_terminal(self):
        self.record(); self.settle(); self.assertTrue(self.record(at=ANCHOR+660))
        self.assertEqual(self.ledger.report()['decisions'],2)

if __name__=='__main__': unittest.main()
