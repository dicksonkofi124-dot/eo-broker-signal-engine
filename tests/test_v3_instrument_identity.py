import unittest
from v3_instrument_identity import IdentityPreview, parse_record, audit_report


def row(aid=142, **changes):
    r = dict(id=aid, name='EUR / USD' if aid == 142 else 'EUR / USD (OTC)',
             symbol='EURUSD', digits=6, asset_type=1, asset_groups=[4],
             is_active=1, is_visible=True)
    r.update(changes)
    return r


class IdentityTests(unittest.TestCase):
    def setUp(self):
        self.v = IdentityPreview()
        self.v.open('a', 1000)

    def ready(self, aid=142):
        self.assertTrue(self.v.catalogue('a', 1001, [row(aid)]))
        self.assertTrue(self.v.observe_tick('a', 1002, aid))

    def test_regular(self):
        self.ready()
        s = self.v.status(1003)
        self.assertEqual(s['regime'], 'REGULAR')
        self.assertTrue(s['regular_preview_eligible'])
        self.assertFalse(s['live_binding_allowed'])
        self.assertFalse(s['deployment_authorized'])

    def test_otc(self):
        self.ready(245)
        s = self.v.status(1003)
        self.assertEqual(s['regime'], 'OTC')
        self.assertFalse(s['regular_preview_eligible'])

    def test_shared_symbol_insufficient(self):
        self.assertFalse(self.v.catalogue('a', 1001, [row(name='EUR / USD (OTC)')]))

    def test_missing_name(self):
        r = row(); del r['name']
        self.assertFalse(self.v.catalogue('a', 1001, [r]))

    def test_bad_boolean(self):
        self.assertFalse(self.v.catalogue('a', 1001, [row(is_active=True)]))

    def test_no_metadata(self):
        self.v.observe_tick('a', 1001, 142)
        self.assertEqual(self.v.status(1002)['reason'], 'missing_metadata')

    def test_no_tick(self):
        self.v.catalogue('a', 1001, [row()])
        self.assertFalse(self.v.status(1002)['regular_preview_eligible'])

    def test_no_retroactive_tick(self):
        self.v.observe_tick('a', 1001, 142)
        self.v.catalogue('a', 1002, [row()])
        self.assertFalse(self.v.status(1003)['regular_preview_eligible'])

    def test_delta_absence(self):
        self.ready()
        self.v.catalogue('a', 1003, [dict(id=999)])
        self.assertTrue(self.v.status(1004)['regular_preview_eligible'])

    def test_delta_does_not_extend_ttl(self):
        self.ready()
        self.v.catalogue('a', 1120, [dict(id=999)])
        self.v.observe_tick('a', 1121, 142)
        self.assertEqual(self.v.status(1121)['reason'], 'expired_metadata')

    def test_complete_absence(self):
        self.ready()
        self.v.catalogue('a', 1003, [dict(id=999)], complete=True)
        self.assertFalse(self.v.status(1004)['regular_preview_eligible'])

    def test_inactive(self):
        self.ready()
        self.v.catalogue('a', 1003, [row(is_active=0)])
        self.v.observe_tick('a', 1004, 142)
        self.assertEqual(self.v.status(1004)['reason'], 'inactive_or_hidden')

    def test_hidden(self):
        self.v.catalogue('a', 1001, [row(is_visible=False)])
        self.v.observe_tick('a', 1002, 142)
        self.assertFalse(self.v.status(1002)['regular_preview_eligible'])

    def test_conflict_revokes(self):
        self.ready()
        self.assertFalse(self.v.catalogue('a', 1003, [row(symbol='GBPUSD')]))
        self.assertFalse(self.v.status(1004)['regular_preview_eligible'])

    def test_duplicate_revokes(self):
        self.ready()
        self.assertFalse(self.v.catalogue('a', 1003, [row(), row()]))
        self.assertFalse(self.v.status(1004)['regular_preview_eligible'])

    def test_stale_tick(self):
        self.ready()
        self.assertFalse(self.v.status(1008)['regular_preview_eligible'])

    def test_rotation_requires_fresh_catalogue(self):
        self.v.catalogue('a', 1001, [row(), row(245)])
        self.v.observe_tick('a', 1002, 142)
        self.v.observe_tick('a', 1003, 245)
        self.assertEqual(self.v.status(1003)['regime'], 'UNVERIFIED')
        self.v.catalogue('a', 1004, [row(245)])
        self.v.observe_tick('a', 1005, 245)
        self.assertEqual(self.v.status(1005)['regime'], 'OTC')

    def test_unknown_asset_revokes(self):
        self.ready()
        self.assertFalse(self.v.observe_tick('a', 1003, 999))
        self.assertFalse(self.v.status(1004)['regular_preview_eligible'])

    def test_close(self):
        self.ready(); self.v.close('a', 1003)
        self.assertFalse(self.v.status(1004)['regular_preview_eligible'])

    def test_reconnect(self):
        self.ready(); self.v.open('b', 1003)
        self.v.observe_tick('b', 1004, 142)
        self.assertFalse(self.v.status(1005)['regular_preview_eligible'])

    def test_old_connection_ignored(self):
        self.v.open('b', 1001)
        self.assertFalse(self.v.catalogue('a', 1002, [row()]))
        self.assertFalse(self.v.status(1003)['regular_preview_eligible'])

    def test_generation_reuse(self):
        self.ready()
        with self.assertRaises(ValueError): self.v.open('a', 1003)
        self.assertFalse(self.v.status(1004)['regular_preview_eligible'])

    def test_backwards_event(self):
        self.ready()
        self.assertFalse(self.v.observe_tick('a', 1001, 142))
        self.assertFalse(self.v.status(1003)['regular_preview_eligible'])

    def test_backwards_query(self):
        self.ready(); self.v.status(1004)
        self.assertEqual(self.v.status(1003)['reason'], 'time_reversal')
        self.assertFalse(self.v.status(1005)['regular_preview_eligible'])

    def test_digest_stable(self):
        self.assertEqual(parse_record(row(), 1000).evidence_sha256,
                         parse_record(row(), 2000).evidence_sha256)

    def test_report_does_not_authorize(self):
        r = dict(schema_version=3, mode='LOCAL_PUBLIC_CATALOGUE_DISCOVERY_ONLY',
                 identity_verified=False, server_binding_allowed=False,
                 sockets={'5': dict(metadata_snapshots=[dict(received_utc='2026-12-15T18:44:07+00:00',
                     public_catalogue=[row(),row(245,is_active=0)])], candles={'142':dict(updates=575)})})
        a = audit_report(r)
        self.assertEqual(len(a['matches']),2)
        self.assertFalse(a['live_binding_allowed'])
        self.assertEqual(a['matches'][0]['candle_updates_on_connection'],575)

    def test_report_reject_claimed_binding(self):
        with self.assertRaises(ValueError): audit_report(dict(schema_version=3,
            mode='LOCAL_PUBLIC_CATALOGUE_DISCOVERY_ONLY', identity_verified=False,server_binding_allowed=True))

    def test_invalid_event_timestamp_revokes(self):
        self.ready()
        self.assertFalse(self.v.observe_tick('a', float('nan'), 142))
        self.assertFalse(self.v.status(1003)['regular_preview_eligible'])

    def test_invalid_query_timestamp_revokes(self):
        self.ready()
        with self.assertRaises(ValueError): self.v.status(float('inf'))
        self.assertFalse(self.v.status(1003)['regular_preview_eligible'])

    def test_invalid_open_timestamp_revokes(self):
        self.ready()
        with self.assertRaises(ValueError): self.v.open('b', False)
        self.assertFalse(self.v.status(1003)['regular_preview_eligible'])
