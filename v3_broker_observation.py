"""Stage 3E: source-pinned offline broker replay, not a live integration or deployable patch.
Only selected methods are compiled; no broker import, browser, account or network access.
"""
import ast
import hashlib
import json
import math
from pathlib import Path
from v3_identity_telemetry import public_rows, time_value
from v3_instrument_identity import EXPECTED

BROKER_SHA256 = '31e9c418b19e5440f805614e021f543a715351956887a720ad7fe4295360d5e1'
MAX_FRAME_BYTES = 262144
MODE = 'OFFLINE_BROKER_REPLAY_ONLY'


class OfflineSocket:
    """Fixture object; not a Playwright socket. No provider connection is possible."""
    def __init__(self):
        self.handlers = {}
        self.closed = False

    def on(self, name, callback):
        self.handlers.setdefault(name, []).append(callback)

    def frame(self, payload):
        # Permit late-frame fixtures to test revoked provenance.
        for callback in self.handlers.get('framereceived', ()):
            callback(payload)

    def close(self):
        self.closed = True
        for callback in self.handlers.get('close', ()):
            callback(self)


class OfflineHooks:
    """Fail-isolated observer. Selection is an explicit fixture assertion, never inferred.
    Exporter is the Stage 3D test transport; no environment-driven activation.
    """
    def __init__(self, exporter, clock):
        self.exporter, self.clock = exporter, clock
        self.socket = self.connection = self.selected = self.tick = None
        self.failed = False

    def _stop(self):
        self.failed = True
        self.socket = self.connection = self.selected = self.tick = None
        try:
            self.exporter.shutdown()
        except Exception:
            pass

    def call(self, method, *args):
        if self.failed:
            return False
        try:
            return getattr(self, method)(*args)
        except Exception:
            self._stop()
            return False

    def bind(self, socket, aid):
        if (self.failed or type(socket) is not OfflineSocket or socket.closed
                or type(aid) is not int or aid not in EXPECTED):
            self._stop()
            return False
        if self.socket is socket and self.selected == aid:
            return True
        if self.socket is not socket:
            if self.connection is not None and not self.exporter.close(self.connection, self.clock()):
                self._stop(); return False
            self.connection = self.exporter.open(self.clock())
            if self.connection is None:
                self._stop(); return False
        self.socket, self.selected, self.tick = socket, aid, None
        if not self.exporter.select(self.connection, self.clock(), aid):
            self._stop(); return False
        return True

    def closed(self, socket):
        if socket is self.socket:
            if not self.exporter.close(self.connection, self.clock()):
                self._stop(); return False
            self.socket = self.connection = self.selected = self.tick = None
        return True

    def frame(self, socket, payload):
        if socket is not self.socket or socket is None:
            return
        if socket.closed:
            self._stop(); return
        if not isinstance(payload, (str, bytes, bytearray)) or len(payload) > MAX_FRAME_BYTES:
            self._stop(); return
        if isinstance(payload, (bytes, bytearray)):
            payload = bytes(payload).decode('utf-8')
        if len(payload.encode('utf-8')) > MAX_FRAME_BYTES:
            self._stop(); return
        obj = json.loads(payload)
        if not isinstance(obj, dict):
            self._stop(); return
        msg = obj.get('message')
        if obj.get('action') == 'assets':
            if not isinstance(msg, dict):
                self._stop(); return
            at = self.clock()
            rows = public_rows(msg.get('assets'), at)
            # Never infer a complete catalogue from its length.
            if not self.exporter.catalogue(self.connection, at, rows, complete=False):
                self._stop()
        elif obj.get('action') == 'candles':
            if not isinstance(msg, dict) or type(msg.get('assetId')) is not int:
                self._stop(); return
            if msg['assetId'] == self.selected:
                candles = msg.get('candles')
                if not isinstance(candles, list):
                    self._stop(); return
                for c in candles:
                    if not isinstance(c, dict):
                        self._stop(); return
                    if c.get('tf') == 0:
                        v = c.get('v')
                        if (type(c.get('tf')) is not int or not isinstance(v, list) or not v
                                or type(v[0]) not in (int, float) or not math.isfinite(v[0])):
                            self._stop(); return

    def accepted(self, origin, aid, at, price):
        if self.connection is None:
            return
        if (origin is not self.socket or self.socket.closed or type(aid) is not int
                or aid != self.selected or not time_value(at)):
            self._stop(); return
        if not self.exporter.tick(self.connection, at, aid, price):
            self._stop(); return
        self.tick = (aid, at, price)

    def sample(self, aid, at, price, captured):
        if self.connection is None or self.tick is None:
            return
        if (aid, captured, price) != self.tick or self.socket.closed:
            self._stop(); return
        if not self.exporter.sample(self.connection, at, aid, price, captured):
            self._stop()

    def status(self):
        return dict(mode=MODE, failed=self.failed, live_binding_allowed=False,
                    deployment_authorized=False)


def replay_class(source_path, globals_for_fixture):
    """Compile only exact pinned production methods in a synthetic replay namespace.
    The returned class is not a patched broker application. Caller supplies fake clocks,
    archive, V1 exporter and asyncio; never imports or executes broker.py as a module.
    """
    raw = Path(source_path).read_bytes()
    if hashlib.sha256(raw).hexdigest() != BROKER_SHA256:
        raise ValueError('production source checksum mismatch')
    source = raw.decode('utf-8')
    tree = ast.parse(source)
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'PlaywrightScraperFeed')
    names = ('_on_frame', '_accept_price', '_sampler_loop', 'has_fresh_price')
    fragments = {n.name: ast.get_source_segment(source, n) for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in names}
    def replace_once(s, before, after):
        if s.count(before) != 1:
            raise ValueError('unexpected source anchor')
        return s.replace(before, after)
    f = fragments['_on_frame']
    f = replace_once(f, 'def _on_frame(self, payload)', 'def _on_frame(self, payload, _origin=None)')
    f = replace_once(f, 'self._accept_price(tick, asset_id=aid)', 'self._accept_price(tick, asset_id=aid, _origin=_origin)')
    fragments['_on_frame'] = f
    f = fragments['_accept_price']
    f = replace_once(f, 'asset_id=None)', 'asset_id=None, _origin=None)')
    anchor = '_shadow_export.emit("tick", self.last_update_at.timestamp(), val, asset_id, self.last_update_at.timestamp())'
    fragments['_accept_price'] = replace_once(f, anchor, anchor + '\n        self._observe("accepted", _origin, asset_id, self.last_update_at.timestamp(), val)')
    f = fragments['_sampler_loop']
    anchor = '_shadow_export.emit("sample", ts, self.latest_price, getattr(self, "_shadow_asset_id", None), self.last_update_at.timestamp())'
    fragments['_sampler_loop'] = replace_once(f, anchor, anchor + '\n            self._observe("sample", getattr(self, "_shadow_asset_id", None), ts, self.latest_price, self.last_update_at.timestamp())')
    # Methods extracted with original internal indentation; compile separately.
    ns = dict(globals_for_fixture)
    methods = {}
    for name, fragment in fragments.items():
        exec(compile(fragment, '<source-pinned offline replay>', 'exec'), ns)
        methods[name] = ns[name]
    def observe(self, method, *args):
        hooks = getattr(self, '_offline_hooks', None)
        if hooks is not None:
            hooks.call(method, *args)
    def on_ws(self, ws):
        if type(ws) is not OfflineSocket:
            raise TypeError('synthetic socket required')
        def received(payload):
            self._observe('frame', ws, payload)
            self._on_frame(payload, _origin=ws)
        ws.on('framereceived', received)
        ws.on('close', lambda _: self._observe('closed', ws))
    methods.update(_observe=observe, _on_ws=on_ws)
    return type('OfflineBrokerReplay', (), methods)
