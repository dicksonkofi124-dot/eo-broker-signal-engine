"""Offline identity-policy preview. No provider access, live Binding, or service writes.
Inputs are caller-supplied observations, not authenticated live receipts.
"""
from dataclasses import dataclass
import hashlib
import json
import math

EXPECTED = {142: ('EUR / USD', 'REGULAR'), 245: ('EUR / USD (OTC)', 'OTC')}
MODE = 'OFFLINE_IDENTITY_PREVIEW_ONLY'
METADATA_TTL = 120.0  # provisional research policy; not a provider schedule
TICK_TTL = 5.0


def timestamp(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        raise ValueError('invalid timestamp')
    return float(value)


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(',', ':'),
                                    allow_nan=False).encode()).hexdigest()


@dataclass(frozen=True)
class Record:
    asset_id: int
    regime: str
    active: bool
    observed_at: float
    evidence_sha256: str


def parse_record(row, at):
    """Strict, intentionally narrow observed catalogue contract. No price heuristic."""
    at = timestamp(at)
    if not isinstance(row, dict) or type(row.get('id')) is not int:
        raise ValueError('invalid catalogue id')
    aid = row['id']
    if aid not in EXPECTED:
        return None
    name, regime = EXPECTED[aid]
    if (row.get('name') != name or row.get('symbol') != 'EURUSD'
            or type(row.get('digits')) is not int or row['digits'] != 6
            or type(row.get('asset_type')) is not int or row['asset_type'] != 1
            or not isinstance(row.get('asset_groups'), list)
            or any(type(g) is not int for g in row['asset_groups'])
            or row['asset_groups'] != [4]
            or type(row.get('is_active')) is not int or row['is_active'] not in (0, 1)
            or type(row.get('is_visible')) is not bool):
        raise ValueError('target metadata missing or contradictory')
    safe = {k: row[k] for k in ('id', 'name', 'symbol', 'digits', 'asset_type',
                                'asset_groups', 'is_active', 'is_visible')}
    return Record(aid, regime, row['is_active'] == 1 and row['is_visible'], at,
                  digest(safe))


class IdentityPreview:
    """One connection generation at a time; no live attestation or Binding issuance."""
    def __init__(self):
        self.connection = None
        self.used = set()
        self.last = 0.0
        self.records = {}
        self.tick = None
        self.reason = 'not_connected'

    def _clear(self, reason):
        self.records.clear()
        self.tick = None
        self.reason = reason

    def open(self, connection, at):
        try:
            at = timestamp(at)
        except ValueError:
            self._clear('invalid_timestamp')
            self.connection = None
            raise
        if (not isinstance(connection, str) or not connection or len(connection) > 128
                or connection in self.used or at < self.last):
            self._clear('invalid_generation')
            self.connection = None
            raise ValueError('new unique connection generation required')
        self._clear('awaiting_catalogue')
        self.connection = connection
        self.used.add(connection)
        self.last = at

    def _event(self, connection, at):
        if self.connection is None or connection != self.connection:
            return False
        try:
            at = timestamp(at)
        except ValueError:
            self._clear('invalid_timestamp')
            self.connection = None
            return False
        if at < self.last:
            self._clear('time_reversal')
            self.connection = None
            return False
        self.last = at
        return True

    def close(self, connection, at):
        if self._event(connection, at):
            self._clear('disconnected')
            self.connection = None

    def catalogue(self, connection, at, rows, *, complete=False):
        if not self._event(connection, at):
            return False
        try:
            if type(complete) is not bool or not isinstance(rows, list) or len(rows) > 2048:
                raise ValueError('invalid catalogue batch')
            batch = {}
            seen = set()
            for row in rows:
                rec = parse_record(row, at)
                aid = row['id']
                if aid in seen:
                    raise ValueError('duplicate catalogue id')
                seen.add(aid)
                if rec is not None:
                    batch[aid] = rec
        except (ValueError, TypeError, KeyError, OverflowError):
            self._clear('invalid_catalogue')
            return False
        # Missing IDs in an incremental update are not evidence of removal.
        if complete:
            self.records = batch
        else:
            self.records.update(batch)
        # An inactive/removal update breaks continuity immediately. Require a new tick.
        if self.tick and (self.tick[0] not in self.records or not self.records[self.tick[0]].active):
            self.tick = None
        self.reason = 'catalogue_observed'
        return True

    def observe_tick(self, connection, at, asset_id):
        if not self._event(connection, at):
            return False
        if type(asset_id) is not int or asset_id not in EXPECTED:
            self._clear('unexpected_asset')
            return False
        if self.tick and self.tick[0] != asset_id:
            self._clear('asset_rotation_requires_new_metadata')
        self.tick = (asset_id, float(at))
        return True

    def status(self, now):
        try:
            now = timestamp(now)
        except ValueError:
            self._clear('invalid_timestamp')
            self.connection = None
            raise
        result = dict(mode=MODE, live_binding_allowed=False, deployment_authorized=False,
                      connection=self.connection, asset_id=None, regime='UNVERIFIED',
                      regular_preview_eligible=False, reason=self.reason)
        if now < self.last:
            self._clear('time_reversal')
            self.connection = None
            return dict(result, connection=None, reason='time_reversal')
        # Queries are part of the chronological observation stream.
        self.last = now
        if self.connection is None or self.tick is None:
            return result
        aid, tick_at = self.tick
        result['asset_id'] = aid
        rec = self.records.get(aid)
        if rec is None:
            return dict(result, reason='missing_metadata')
        if not rec.active:
            return dict(result, reason='inactive_or_hidden')
        if now - rec.observed_at >= METADATA_TTL:
            return dict(result, reason='expired_metadata')
        if tick_at < rec.observed_at or now - tick_at > TICK_TTL:
            return dict(result, reason='missing_fresh_post_metadata_tick')
        return dict(result, regime=rec.regime, regular_preview_eligible=rec.regime == 'REGULAR',
                    reason='offline_match', evidence_sha256=rec.evidence_sha256,
                    metadata_at=rec.observed_at, tick_at=tick_at)


def audit_report(report):
    """Summarize actual v3 discovery rows; never replay as live evidence."""
    if (report.get('schema_version') != 3 or report.get('mode') != 'LOCAL_PUBLIC_CATALOGUE_DISCOVERY_ONLY'
            or report.get('identity_verified') is not False or report.get('server_binding_allowed') is not False):
        raise ValueError('expected offline v3 discovery report')
    matches = []
    for connection, sock in report['sockets'].items():
        for snapshot in sock['metadata_snapshots']:
            from datetime import datetime
            at = datetime.fromisoformat(snapshot['received_utc']).timestamp()
            for row in snapshot['public_catalogue']:
                rec = parse_record(row, at)
                if rec:
                    matches.append(dict(connection=connection, received_utc=snapshot['received_utc'],
                                        asset_id=rec.asset_id, regime=rec.regime, active=rec.active,
                                        metadata_sha256=rec.evidence_sha256,
                                        candle_updates_on_connection=sock['candles'].get(str(rec.asset_id), {}).get('updates', 0)))
    return dict(mode=MODE, live_binding_allowed=False, deployment_authorized=False,
                matches=matches)


if __name__ == '__main__':
    import argparse
    from pathlib import Path
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('report', type=Path)
    args = parser.parse_args()
    if args.report.stat().st_size > 10_000_000:
        parser.error('report too large')
    print(json.dumps(audit_report(json.loads(args.report.read_text())), indent=2))
