"""Stage 3D local transport prototype. No broker hooks, provider calls or live authorization.
Single-threaded caller supplies actual observations in order; never infer selection.
"""
import json
import os
import socket
import stat
import time
import uuid
from v3_identity_telemetry import event, time_value, MAX_RECEIVE_DELAY

SOCKET_NAME = 'eo-identity-v2.sock'
MAX_DATAGRAM = 4096
MAX_GENERATIONS = 4096
MODE = 'ISOLATED_V2_TRANSPORT_TEST_ONLY'


class IdentityExporter:
    """One optional, nonblocking Unix datagram writer, with no automatic retries.
    Any invalid observation or transport failure permanently stops this instance.
    A new explicitly created exporter starts a new epoch with no inherited evidence.
    All observation times and selection assertions remain caller supplied.
    """
    def __init__(self, path='', *, clock=time.time):
        self.clock = clock
        self.sock = None
        self.epoch = None
        self.connection = None
        self.selected = None
        self.last_tick = None
        self.sequence = self.dropped = self.generations = 0
        self.last_at = self.last_clock = 0.0
        self.reason = 'disabled'
        self.enabled = False
        if path == '':
            return
        try:
            if (not isinstance(path, str) or not os.path.isabs(path)
                    or os.path.basename(path) != SOCKET_NAME
                    or os.path.normpath(path) != path or '\x00' in path
                    or len(os.fsencode(path)) >= 104):
                raise ValueError('invalid dedicated socket path')
            parent = os.path.dirname(path)
            if os.path.realpath(parent) != parent:
                raise ValueError('symlinked directory')
            p = os.lstat(parent)
            s = os.lstat(path)
            if (not stat.S_ISDIR(p.st_mode) or p.st_uid != os.getuid()
                    or stat.S_IMODE(p.st_mode) != 0o700
                    or not stat.S_ISSOCK(s.st_mode) or s.st_uid != os.getuid()
                    or stat.S_IMODE(s.st_mode) != 0o600):
                raise ValueError('private local socket required')
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            self.sock.setblocking(False)
            # Pin the destination rather than following a replacement pathname.
            self.sock.connect(path)
            self.epoch = uuid.uuid4().hex
            self.enabled = True
            self.reason = 'ready'
        except Exception:
            self._stop('initialization_failed')

    def _stop(self, reason):
        self.enabled = False
        self.reason = reason
        self.connection = self.selected = self.last_tick = None
        sock, self.sock = self.sock, None
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass

    def _fail(self):
        self.dropped += 1
        self._stop('observation_or_delivery_failed')
        return False

    def _emit(self, kind, connection, at, **payload):
        if not self.enabled:
            return False
        try:
            now = self.clock()
            if (not time_value(now) or not time_value(at)
                    or now < self.last_clock or at < self.last_at
                    or not 0 <= now - at <= MAX_RECEIVE_DELAY):
                raise ValueError('invalid observation chronology')
            if kind != 'open' and (self.connection is None or connection != self.connection):
                raise ValueError('foreign connection')
            self.sequence += 1
            msg = event(epoch=self.epoch, sequence=self.sequence, dropped=self.dropped,
                        connection=connection, at=at, kind=kind, **payload)
            raw = json.dumps(msg, separators=(',', ':'), allow_nan=False).encode('utf-8')
            if len(raw) > MAX_DATAGRAM or self.sock.send(raw) != len(raw):
                raise ValueError('incomplete delivery')
            self.last_at, self.last_clock = at, now
            return True
        except Exception:
            return self._fail()

    def open(self, at):
        """Explicit selected market socket open, never every incidental browser socket."""
        if not self.enabled:
            return None
        try:
            if self.connection is not None or self.generations >= MAX_GENERATIONS:
                raise ValueError('close previous generation first')
            conn = uuid.uuid4().hex
            if not self._emit('open', conn, at):
                return None
            self.connection = conn
            self.generations += 1
            return conn
        except Exception:
            self._fail()
            return None

    def select(self, connection, at, asset_id):
        if not self._emit('select', connection, at, asset_id=asset_id):
            return False
        if asset_id != self.selected:
            self.last_tick = None
        self.selected = asset_id
        return True

    def catalogue(self, connection, at, rows, *, complete=False):
        return self._emit('catalogue', connection, at, rows=rows, complete=complete)

    def tick(self, connection, at, asset_id, price):
        if not self.enabled:
            return False
        if type(asset_id) is not int or asset_id != self.selected:
            return self._fail()
        if not self._emit('tick', connection, at, asset_id=asset_id, price=price, captured_at=at):
            return False
        self.last_tick = (at, price)
        return True

    def sample(self, connection, at, asset_id, price, captured_at):
        if not self.enabled:
            return False
        if (type(asset_id) is not int or asset_id != self.selected or self.last_tick is None
                or type(price) not in (int, float) or type(captured_at) not in (int, float)
                or (captured_at, price) != self.last_tick):
            return self._fail()
        return self._emit('sample', connection, at, asset_id=asset_id,
                          price=price, captured_at=captured_at)

    def close(self, connection, at):
        if not self._emit('close', connection, at):
            return False
        self.connection = self.selected = self.last_tick = None
        return True

    def shutdown(self):
        """Local cleanup only; receiver must expire if close event was not delivered."""
        self._stop('shutdown')

    def status(self):
        return dict(mode=MODE, deployment_authorized=False, live_binding_allowed=False,
                    enabled=self.enabled, epoch=self.epoch, connection=self.connection,
                    sequence=self.sequence, dropped=self.dropped, reason=self.reason)
