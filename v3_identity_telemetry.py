"""Stage 3C offline protocol/continuity harness. No sockets, live bindings or service writes.
Inputs (including receive times and selected asset) are caller assertions, not attestation.
"""
import math
import re
from v3_instrument_identity import EXPECTED, METADATA_TTL, TICK_TTL, parse_record

MODE = 'OFFLINE_SESSION_TELEMETRY_ONLY'
VERSION = 2
MAX_RECEIVE_DELAY = 2.0  # provisional conservative policy, not measured provider latency
FIELDS = ('id', 'name', 'symbol', 'digits', 'asset_type', 'asset_groups', 'is_active', 'is_visible')
COMMON = frozenset(('version', 'epoch', 'sequence', 'dropped', 'connection', 'at', 'kind'))
EXTRA = {'open': (), 'close': (), 'select': ('asset_id',),
         'catalogue': ('rows', 'complete'), 'tick': ('asset_id', 'price', 'captured_at'),
         'sample': ('asset_id', 'price', 'captured_at')}


def number(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def time_value(value):
    return number(value) and value > 0


def generation(value):
    return isinstance(value, str) and re.fullmatch('[0-9a-f]{32}', value) is not None


def asset(value):
    return type(value) is int and value > 0


def require(condition, message):
    if not condition:
        raise ValueError(message)


def public_rows(rows, at):
    """Validate bounded catalogue batches; copy only known public target fields.
    No raw frames, arbitrary strings, URLs, account information or other assets retained.
    A caller must establish whether the batch is complete; size is not proof.
    """
    require(time_value(at) and isinstance(rows, list) and len(rows) <= 2048, 'invalid catalogue')
    result, seen = [], set()
    for row in rows:
        require(isinstance(row, dict) and asset(row.get('id')), 'invalid catalogue id')
        aid = row['id']
        require(aid not in seen, 'duplicate catalogue id')
        seen.add(aid)
        record = parse_record(row, at)
        if record is not None:
            result.append({k: list(row[k]) if k == 'asset_groups' else row[k] for k in FIELDS})
    return result


def event(*, epoch, sequence, dropped, connection, at, kind, **payload):
    """Pure sanitized envelope builder; deliberately no transport or browser hooks."""
    require(kind in EXTRA and set(payload) == set(EXTRA[kind]), 'invalid event fields')
    if kind == 'catalogue':
        payload['rows'] = public_rows(payload['rows'], at)
    msg = dict(version=VERSION, epoch=epoch, sequence=sequence, dropped=dropped,
               connection=connection, at=at, kind=kind, **payload)
    validate(msg)
    return msg


def validate(msg):
    require(isinstance(msg, dict), 'event must be an object')
    k = msg.get('kind')
    require(isinstance(k, str) and k in EXTRA and set(msg) == COMMON | set(EXTRA[k]), 'invalid envelope')
    require(type(msg['version']) is int and msg['version'] == VERSION
            and generation(msg['epoch']) and generation(msg['connection'])
            and type(msg['sequence']) is int and msg['sequence'] > 0
            and type(msg['dropped']) is int and msg['dropped'] >= 0
            and time_value(msg['at']), 'invalid envelope header')
    if k in ('select', 'tick', 'sample'):
        require(asset(msg['asset_id']), 'invalid asset')
    if k == 'catalogue':
        require(type(msg['complete']) is bool and isinstance(msg['rows'], list)
                and all(isinstance(r, dict) and set(r) == set(FIELDS) for r in msg['rows'])
                and public_rows(msg['rows'], msg['at']) == msg['rows'], 'invalid sanitized catalogue')
    if k in ('tick', 'sample'):
        require(number(msg['price']) and 1 <= msg['price'] <= 1.18
                and time_value(msg['captured_at']) and 0 <= msg['at'] - msg['captured_at'] <= TICK_TTL
                and (k != 'tick' or msg['captured_at'] == msg['at']), 'invalid market event')


class OfflineSessionTrace:
    """A single ordered exporter epoch, separate v2 envelope, no v1 receiver changes.
    Broken sequence/clock/protocol poisons this instance. A new trace cannot
    inherit evidence. Connection generations cannot be reused within an epoch.
    Only current uninterrupted REGULAR coverage is queryable; no future grants.
    """
    def __init__(self, epoch):
        require(generation(epoch), 'invalid epoch')
        self.epoch = epoch
        self.sequence = 0
        self.last_at = self.last_received = 0.0
        self.connection = None
        self.used = set()
        self.selected = None
        self.record = None
        self.tick = None
        self.since = None
        self.reason = 'not_connected'
        self.poisoned = False

    def _reset(self, reason, *, metadata=True):
        self.since = self.tick = None
        if metadata:
            self.record = None
        self.reason = reason

    def _poison(self, reason):
        self._reset(reason)
        self.connection = self.selected = None
        self.poisoned = True
        return False

    def _expire(self, now):
        if self.record is not None and now - self.record.observed_at >= METADATA_TTL:
            self._reset('metadata_expired')
        elif self.tick is not None and now - self.tick[0] > TICK_TTL:
            self._reset('tick_expired', metadata=False)

    def ingest(self, msg, received_at):
        if self.poisoned:
            return False
        try:
            validate(msg)
            require(time_value(received_at) and received_at >= self.last_received
                    and msg['at'] >= self.last_at and 0 <= received_at - msg['at'] <= MAX_RECEIVE_DELAY,
                    'invalid clock or receive delay')
            require(msg['epoch'] == self.epoch and msg['sequence'] == self.sequence + 1
                    and msg['dropped'] == 0, 'lost, replayed or foreign event')
            self._expire(received_at)  # never let a late refresh bridge an expired interval
            self.sequence = msg['sequence']
            self.last_at, self.last_received = msg['at'], received_at
            k, conn = msg['kind'], msg['connection']
            if k == 'open':
                require(conn not in self.used, 'connection generation reused')
                self.used.add(conn)
                self.connection, self.selected = conn, None
                self._reset('awaiting_selection')
                return True
            require(conn == self.connection, 'foreign or disconnected generation')
            if k == 'close':
                self.connection = self.selected = None
                self._reset('disconnected')
            elif k == 'select':
                if msg['asset_id'] != self.selected:
                    self.selected = msg['asset_id']
                    self._reset('selection_requires_new_metadata')
            elif k == 'catalogue':
                records = {r['id']: parse_record(r, msg['at']) for r in msg['rows']}
                if self.selected in records:
                    rec = records[self.selected]
                    # Only an unchanged, active record can renew a still-valid interval.
                    if self.record is None or self.record.evidence_sha256 != rec.evidence_sha256 or not rec.active:
                        self._reset('metadata_changed_or_new')
                    self.record = rec
                elif msg['complete']:
                    self._reset('selected_asset_absent')
            elif k == 'tick':
                require(msg['asset_id'] == self.selected, 'tick does not match selection')
                if self.record is None or not self.record.active or self.record.regime != 'REGULAR':
                    self._reset('regular_identity_unavailable', metadata=False)
                elif msg['at'] >= self.record.observed_at:
                    if self.tick and (msg['at'] == self.tick[0] and msg['price'] != self.tick[1]):
                        return self._poison('conflicting_tick')
                    if self.since is None:
                        self.since = received_at
                    self.tick = (msg['at'], msg['price'], received_at)
                    self.reason = 'regular_continuity_preview'
                else:
                    self._reset('pre_metadata_tick', metadata=False)
            elif k == 'sample':
                require(msg['asset_id'] == self.selected, 'sample does not match selection')
                if self.tick is None or (msg['captured_at'], msg['price']) != self.tick[:2]:
                    self._reset('sample_tick_mismatch', metadata=False)
            return True
        except (ValueError, TypeError, KeyError, OverflowError):
            return self._poison('invalid_or_discontinuous_event')

    def status(self, now):
        if not time_value(now) or now < self.last_received:
            self._poison('invalid_query_clock')
        elif not self.poisoned:
            self._expire(now)
            self.last_received = now
        return dict(mode=MODE, live_binding_allowed=False, deployment_authorized=False,
                    epoch=self.epoch, connection=self.connection, selected=self.selected,
                    poisoned=self.poisoned, regular_since=self.since,
                    last_tick_received=self.tick[2] if self.tick else None,
                    metadata_expires_at=self.record.observed_at + METADATA_TTL if self.record else None,
                    reason=self.reason)

    def covers(self, start, end, now):
        """Only retrospective offline continuity through an observed tick; no future claims."""
        state = self.status(now)
        return (not state['poisoned'] and self.since is not None and self.tick is not None
                and time_value(start) and time_value(end) and self.since <= start <= end <= self.tick[2])
