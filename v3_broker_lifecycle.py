"""Source-pinned lifecycle patch preview. Offline fixtures only; no live authorization.

No broker import, activation from environment, provider requests or navigation changes.
"""
import ast
import hashlib
from pathlib import Path
from v3_broker_observation import BROKER_SHA256, OfflineHooks, OfflineSocket

MODE = 'OFFLINE_LIFECYCLE_PREVIEW_ONLY'
MAX_REGISTRATIONS = 4096


class LifecycleHooks(OfflineHooks):
    """Fixture-only lifecycle attribution; a new selection is an explicit assertion."""
    def __init__(self, exporter, clock):
        super().__init__(exporter, clock)
        self.context = None
        self.pages = {}
        self.origins = {}
        self.seen = {}

    def _stop(self):
        super()._stop()
        self.context = None
        self.pages.clear()
        self.origins.clear()
        self.seen.clear()

    def browser_reset(self):
        if self.socket is not None:
            self.closed(self.socket)
        self.context = None
        self.pages.clear()
        self.origins.clear()
        return not self.failed

    def context_started(self, context):
        if context is None or self.context is not None:
            self._stop(); return False
        self.context = context
        return True

    def page_seen(self, context, page):
        if context is not self.context or context is None:
            return False
        if len(self.pages) >= MAX_REGISTRATIONS:
            self._stop(); return False
        self.pages[id(page)] = page
        return True

    def socket_seen(self, context, page, socket):
        if (context is not self.context or context is None
                or self.pages.get(id(page)) is not page):
            return False
        if (type(socket) is not OfflineSocket or socket.closed or id(socket) in self.seen
                or len(self.seen) >= MAX_REGISTRATIONS):
            self._stop(); return False
        self.seen[id(socket)] = socket
        self.origins[id(socket)] = (page, socket)
        return True

    def bind(self, socket, aid):
        record = self.origins.get(id(socket))
        if record is None or record[1] is not socket:
            self._stop(); return False
        return super().bind(socket, aid)

    def socket_closed(self, socket):
        self.origins.pop(id(socket), None)
        return self.closed(socket)

    def page_reset(self, context, page, closed=False):
        if context is not self.context or self.pages.get(id(page)) is not page:
            return False
        for key, (pg, ws) in list(self.origins.items()):
            if pg is page:
                self.origins.pop(key, None)
                self.closed(ws)
        if closed:
            self.pages.pop(id(page), None)
        return not self.failed

    def selection_reset(self, page):
        # A selection attempt is not evidence of a successful new selection.
        if self.socket is not None:
            self.closed(self.socket)
        return not self.failed

    def context_closed(self, context):
        if context is self.context:
            return self.browser_reset()
        return False

    def shutdown(self):
        self.browser_reset()
        self._stop()
        return True

    def status(self):
        return dict(mode=MODE, failed=self.failed, live_binding_allowed=False,
                    deployment_authorized=False)


# New methods inserted into the source preview. Production behavior remains the
# original direct frame callback whenever the observer is absent.
METHODS = '''    def _observe_lifecycle(self, method, *args):
        observer = getattr(self, "_offline_lifecycle_observer", None)
        if observer is None:
            return False
        try:
            return observer.call(method, *args)
        except Exception:
            try:
                observer._stop()
            except Exception:
                pass
            self._offline_lifecycle_observer = None
            return False

    def _observe_navigation(self, context, page, frame):
        try:
            if frame is page.main_frame:
                self._observe_lifecycle("page_reset", context, page)
        except Exception:
            self._observe_lifecycle("shutdown")

    def _attach_observed_page(self, context, page):
        if getattr(self, "_offline_lifecycle_observer", None) is None:
            page.on("websocket", self._on_ws)
            return
        self._observe_lifecycle("page_seen", context, page)
        page.on("websocket", lambda ws: self._on_ws(ws, _context=context, _page=page))
        try:
            page.on("close", lambda *_: self._observe_lifecycle("page_reset", context, page, True))
            page.on("crash", lambda *_: self._observe_lifecycle("page_reset", context, page, True))
            page.on("framenavigated", lambda frame: self._observe_navigation(context, page, frame))
        except Exception:
            self._observe_lifecycle("shutdown")

    def _on_ws(self, ws, _context=None, _page=None) -> None:
        if getattr(self, "_offline_lifecycle_observer", None) is None:
            ws.on("framereceived", self._on_frame)
            return
        self._observe_lifecycle("socket_seen", _context, _page, ws)
        def received(payload):
            self._observe_lifecycle("frame", ws, payload)
            self._on_frame(payload, _origin=ws)
        ws.on("framereceived", received)
        try:
            ws.on("close", lambda *_: self._observe_lifecycle("socket_closed", ws))
            ws.on("socketerror", lambda *_: self._observe_lifecycle("socket_closed", ws))
        except Exception:
            self._observe_lifecycle("shutdown")
'''


def preview_source(path):
    """Return transformed source text in memory only; no file writes or imports."""
    raw = Path(path).read_bytes()
    if hashlib.sha256(raw).hexdigest() != BROKER_SHA256:
        raise ValueError('production source checksum mismatch')
    s = raw.decode('utf-8')
    def once(old, new):
        nonlocal s
        if s.count(old) != 1:
            raise ValueError('unexpected source anchor')
        s = s.replace(old, new, 1)
    once('    def _on_ws(self, ws) -> None:\n        ws.on("framereceived", self._on_frame)\n', METHODS)
    once('def _on_frame(self, payload)', 'def _on_frame(self, payload, _origin=None)')
    once('self._accept_price(tick, asset_id=aid)', 'self._accept_price(tick, asset_id=aid, _origin=_origin)')
    once('def _accept_price(self, val: float, asset_id=None)', 'def _accept_price(self, val: float, asset_id=None, _origin=None)')
    a = '_shadow_export.emit("tick", self.last_update_at.timestamp(), val, asset_id, self.last_update_at.timestamp())'
    once(a, a+'\n        self._observe_lifecycle("accepted", _origin, asset_id, self.last_update_at.timestamp(), val)')
    a = '_shadow_export.emit("sample", ts, self.latest_price, getattr(self, "_shadow_asset_id", None), self.last_update_at.timestamp())'
    once(a, a+'\n            self._observe_lifecycle("sample", getattr(self, "_shadow_asset_id", None), ts, self.latest_price, self.last_update_at.timestamp())')
    once('    async def _launch_browser(self) -> None:\n', '    async def _launch_browser(self) -> None:\n        self._observe_lifecycle("browser_reset")\n')
    once('        if PRICE_SOURCE == "ws":\n            self.page.on("websocket", self._on_ws)\n            self.context.on("page", lambda pg: pg.on("websocket", self._on_ws))', '''        if PRICE_SOURCE == "ws":
            context = self.context
            if getattr(self, "_offline_lifecycle_observer", None) is None:
                self.page.on("websocket", self._on_ws)
                context.on("page", lambda pg: pg.on("websocket", self._on_ws))
            else:
                self._observe_lifecycle("context_started", context)
                self._attach_observed_page(context, self.page)
                context.on("page", lambda pg: self._attach_observed_page(context, pg))
                try:
                    context.on("close", lambda *_: self._observe_lifecycle("context_closed", context))
                except Exception:
                    self._observe_lifecycle("shutdown")''')
    once('                    await self.page.reload(timeout=60_000)', '                    self._observe_lifecycle("page_reset", self.context, self.page)\n                    await self.page.reload(timeout=60_000)')
    # All three existing selection attempts revoke evidence before navigation.
    lines = s.splitlines(keepends=True)
    count = 0
    for i in range(len(lines)-1, -1, -1):
        if lines[i].strip() == 'await _select_favorite_eurusd(self.page)':
            indent = lines[i][:len(lines[i])-len(lines[i].lstrip())]
            lines.insert(i, indent+'self._observe_lifecycle("selection_reset", self.page)\n')
            count += 1
    if count != 3:
        raise ValueError('unexpected selection anchors')
    s = ''.join(lines)
    once('    async def stop(self) -> None:\n        self.is_running = False\n        for t in self._tasks:', '    async def stop(self) -> None:\n        self._observe_lifecycle("shutdown")\n        self.is_running = False\n        for t in self._tasks:')
    ast.parse(s)
    compile(s, '<offline lifecycle preview>', 'exec')
    return s


def lifecycle_fixture_class(path, fixture_globals):
    """Compile only selected feed methods; no top-level broker code executes."""
    s = preview_source(path)
    tree = ast.parse(s)
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'PlaywrightScraperFeed')
    names = {'_observe_lifecycle', '_observe_navigation', '_attach_observed_page',
             '_on_ws', '_on_frame', '_accept_price', '_sampler_loop', 'has_fresh_price',
             '_launch_browser', '_health_monitor', 'stop'}
    ns = dict(fixture_globals)
    methods = {}
    for n in cls.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in names:
            exec(compile(ast.get_source_segment(s, n), '<offline lifecycle method>', 'exec'), ns)
            methods[n.name] = ns[n.name]
    if set(methods) != names:
        raise ValueError('missing lifecycle method')
    return type('LifecycleFixture', (), methods)
