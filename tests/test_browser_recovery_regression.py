"""Offline regressions for the production browser recovery repairs.
Extract only the target AST nodes: no broker import, model load, database,
account/profile access, live provider requests, or order execution.
Run: python tests/test_browser_recovery_regression.py
Set EO_RUN_OFFLINE_CHROMIUM=1 to additionally require Chromium fixtures.
"""
import ast
import asyncio
import logging
import os
import re
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

NAME = "_select_favorite_eurusd"
SOURCE = Path(__file__).resolve().parents[1] / "broker.py"

def functions(s):
    return {n.name: n for n in ast.walk(ast.parse(s))
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}

def lifecycle_cases(source):
    new = functions(source)
    constants = {t.id: ast.literal_eval(n.value) for n in ast.parse(source).body
                 if isinstance(n, ast.Assign) for t in n.targets
                 if isinstance(t, ast.Name) and t.id in {
                     "BROWSER_HEALTH_CHECK_INTERVAL", "PRICE_STALE_SECONDS",
                     "MAX_RELOADS_BEFORE_RELAUNCH", "MAX_BROWSER_RESTARTS",
                     "BROWSER_ENTRY_GRACE_SECONDS"}}
    assert constants == {"BROWSER_HEALTH_CHECK_INTERVAL": 30,
                         "PRICE_STALE_SECONDS": 20,
                         "MAX_RELOADS_BEFORE_RELAUNCH": 2,
                         "MAX_BROWSER_RESTARTS": 3,
                         "BROWSER_ENTRY_GRACE_SECONDS": 120}, constants
    class EndIteration(Exception): pass
    now = datetime.now(timezone.utc)
    class FakePage:
        url = 'https://example.invalid/'
        def __init__(self):
            self.clicks = 0
            self.keyboard = SimpleNamespace(press=AsyncMock())
        def is_closed(self): return self.clicks > 0
        def locator(self, selector):
            async def click(): self.clicks += 1
            return SimpleNamespace(first=SimpleNamespace(count=AsyncMock(return_value=int('Trade Now' in selector)), is_visible=AsyncMock(return_value=True), click=click), count=AsyncMock(return_value=0))
    async def noop(*a, **kw): pass
    clock = SimpleNamespace(monotonic=lambda: 1000)
    mock_async = SimpleNamespace(sleep=noop)
    pick = AsyncMock(return_value=False)
    namespace = dict(asyncio=mock_async, datetime=datetime, timezone=timezone, time=clock,
                     logger=Mock(), BROWSER_HEALTH_CHECK_INTERVAL=30, PRICE_STALE_SECONDS=20,
                     MAX_RELOADS_BEFORE_RELAUNCH=2, MAX_BROWSER_RESTARTS=3,
                     ASSET_ID=0, PRICE_SOURCE='ws', _market_closed=lambda _:False,
                     _select_favorite_eurusd=pick)
    for name in ('_auto_enter_platform', '_health_monitor'):
        node = new[name]
        exec(compile(ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[])), '<isolated method>', 'exec'), namespace)
    enter = namespace['_auto_enter_platform']; health = namespace['_health_monitor']
    async def checks():
        p = FakePage()
        obj = SimpleNamespace(page=p, _ever_had_price=True, last_update_at=now-timedelta(hours=1), _browser_session_started_at=now, _notify_owner_login=AsyncMock())
        await enter(obj)
        assert p.clicks == 1
        print('PASS: previous-session ticks do not skip platform entry (mock only)')
        obj.page = FakePage(); obj.last_update_at = now
        await enter(obj)
        assert obj.page.clicks == 0
        print('PASS: current-session accepted tick prevents unnecessary entry')
        async def iteration(**changes):
            calls = 0
            async def sleep(*a, **kw):
                nonlocal calls
                calls += 1
                if calls > 1: raise EndIteration
            mock_async.sleep = sleep
            p = SimpleNamespace(is_closed=lambda:False, reload=AsyncMock())
            obj = SimpleNamespace(is_running=True, _ever_had_price=True, last_update_at=now-timedelta(hours=1), _browser_entry_deadline=0, _restart_count=0, _reload_count=0, _last_frame_at=None, _auto_id=None, _candidates={}, page=p, _launch_browser=AsyncMock())
            for k,v in changes.items(): setattr(obj,k,v)
            pick.reset_mock()
            try: await health(obj)
            except EndIteration: pass
            return obj
        for opts in ({'_browser_entry_deadline':1120}, {'_platform_entry_task':SimpleNamespace(done=lambda:False)}, {'_restart_count':3}):
            obj = await iteration(**opts)
            assert obj.is_running and not obj.page.reload.called and not obj._launch_browser.called and not pick.called
        print('PASS: grace period, active entry task, and exhausted budget prevent automatic recovery actions')
        obj = await iteration(_reload_count=2)
        assert obj._launch_browser.await_count == 1 and obj._restart_count == 1
        print('PASS: eligible stale session still enters existing relaunch path')
        obj = await iteration(last_update_at=now)
        assert not obj.page.reload.called and not obj._launch_browser.called
        print('PASS: fresh feed is left alone')
    asyncio.run(checks())

async def browser_cases(source, executable=None):
    from playwright.async_api import async_playwright
    ns = {'re': re, 'logger': logging.getLogger('selector_test')}
    node = functions(source)[NAME]
    exec(compile(ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[])), '<isolated selector>', 'exec'), ns)
    select = ns[NAME]
    # All requests are intercepted; no external service is contacted.
    html = '''<!doctype html><meta charset="utf-8"><style>button,div[tabindex]{padding:12px;display:block} [hidden]{display:none!important}</style>
    <div tabindex="0" data-testid="at_trade_room_asset_selector_button_asset_press"><span id="asset">Smarty</span><span>\ue001</span></div>
    <section hidden data-testid="at_assets_selection_popup">
      <div tabindex="0" data-testid="at_asset_cell_button_press"><div>EUR / USD</div><div>\u200e90%</div><span>\ue994</span></div>
      <div tabindex="0" data-testid="at_asset_cell_button_press"><div>EUR / USD (OTC)</div><div>90%</div></div>
      <div tabindex="0" data-testid="at_asset_cell_button_press"><div>Smarty</div><div>86%</div></div>
    </section><footer hidden><button data-testid="at_assets_list_component_button_confirm">Select Asset</button></footer><button id="order">BUY</button><script>
    (()=>{
    const opener=document.querySelector('[data-testid="at_trade_room_asset_selector_button_asset_press"]');
    const popup=document.querySelector('section'); const footer=document.querySelector('footer'); const confirm=footer.querySelector('button');
    window.fixturePath='/'; window.events=[]; let chosen='Smarty'; window.keepDrawer=false; window.wrongLabel=false;
    opener.onclick=()=>{events.push('open');popup.hidden=false;footer.hidden=false;window.fixturePath='/assets-list'};
    for(const row of popup.querySelectorAll('[tabindex]')) row.onclick=()=>{chosen=row.firstElementChild.textContent;events.push(chosen)};
    confirm.onclick=()=>{events.push('confirm');if(!keepDrawer){popup.hidden=true;footer.hidden=true;window.fixturePath='/';document.querySelector('#asset').textContent=wrongLabel?'Smarty':chosen}};
    document.querySelector('#order').onclick=()=>events.push('ORDER');
    })();
    </script>'''
    async with async_playwright() as p:
        kw = {'headless': True}
        if executable: kw['executable_path'] = executable
        browser = await p.chromium.launch(**kw)
        context = await browser.new_context(service_workers='block')
        async def route(r):
            await r.abort()
        await context.route('**/*', route)
        page = await context.new_page()
        class FixturePage:
            # The fixture simulates navigation state; real DOM operations use Chromium.
            def __init__(self, inner): self.inner = inner; self.path = '/'
            @property
            def url(self): return 'https://app.expertoption.com' + self.path
            def __getattr__(self, key): return getattr(self.inner, key)
            def get_by_test_id(self, key): return FixtureLocator(self.inner.get_by_test_id(key), self)
        class FixtureLocator:
            def __init__(self, inner, owner): self.inner = inner; self.owner = owner
            def __getattr__(self, key): return getattr(self.inner, key)
            def get_by_test_id(self, key): return FixtureLocator(self.inner.get_by_test_id(key), self.owner)
            def filter(self, **kw): return FixtureLocator(self.inner.filter(**kw), self.owner)
            async def click(self, **kw):
                await self.inner.click(**kw)
                self.owner.path = await self.owner.inner.evaluate('window.fixturePath')
        cases = [
            ('Smarty to spot', '', True, ['open','EUR / USD','confirm']),
            ('AI Index to spot', "document.querySelector('#asset').textContent='AI Index'", True, ['open','EUR / USD','confirm']),
            ('drawer already open', "document.querySelector('div[tabindex]').click();events.length=0", True, ['EUR / USD','confirm']),
            ('OTC only', "document.querySelector('section div[tabindex]').remove()", False, ['open']),
            ('ambiguous spot rows', "let r=document.querySelector('section div[tabindex]');r.after(r.cloneNode(true))", False, ['open']),
            ('missing confirmation', "document.querySelector('footer button').remove()", False, ['open']),
            ('wrong confirmation text', "document.querySelector('footer button').textContent='BUY'", False, ['open']),
            ('wrong post-selection label', 'window.wrongLabel=true', False, ['open','EUR / USD','confirm']),
            ('drawer remains open', 'window.keepDrawer=true', False, ['open','EUR / USD','confirm']),
            ('unexpected route', "window.fixturePath='/deposit'", False, []),
            ('ambiguous dropdown', "let o=document.querySelector('div[tabindex]');o.after(o.cloneNode(true))", False, []),
            ('duplicate page-level confirmation', "let b=document.querySelector('footer button');b.after(b.cloneNode(true))", False, ['open']),
            ('matching row outside popup', "let r=document.querySelector('section div[tabindex]');document.body.append(r)", False, ['open']),
            ('OTC with directional mark', "document.querySelector('section div[tabindex] div:first-child').textContent='EUR / USD (OTC)'", False, ['open']),
            ('unexpected format mark', "document.querySelector('section div[tabindex] div:nth-child(2)').textContent='\\u200f90%'", False, ['open']),
            ('inactive spot row', "document.querySelector('section div[tabindex] div:nth-child(2)').textContent='Inactive until 21:00'", False, ['open']),
        ]
        try:
            for name, setup, expected, events in cases:
                await page.set_content(html)
                if name == 'Smarty to spot':
                    observed = await page.locator('section div[tabindex]').first.text_content()
                    assert '\u200e90%' in observed and '\ue994' in observed, repr(observed)
                    # Measure actual innerText while the drawer is visible.
                    await page.evaluate("document.querySelector('section').hidden=false")
                    actual_text = await page.locator('section div[tabindex]').first.inner_text()
                    assert actual_text == 'EUR / USD\n\u200e90%\n\ue994', repr(actual_text)
                    await page.evaluate("document.querySelector('section').hidden=true")
                    assert await page.locator('section').get_by_test_id('at_assets_list_component_button_confirm').count() == 0
                if setup: await page.evaluate(setup)
                fixture_page = FixturePage(page)
                fixture_page.path = await page.evaluate('window.fixturePath')
                result = await select(fixture_page)
                actual = await page.evaluate('window.events')
                if result != expected or actual != events:
                    raise RuntimeError(f'{name}: result={result}, events={actual}')
                print('PASS:', name, flush=True)
        finally:
            await browser.close()
    print(f'PASS: {len(cases)} offline Chromium cases; no live website test')


class RecoveryRegression(unittest.TestCase):
    def test_lifecycle(self):
        lifecycle_cases(SOURCE.read_text(encoding="utf-8"))

    @unittest.skipUnless(os.getenv("EO_RUN_OFFLINE_CHROMIUM") == "1",
                         "set EO_RUN_OFFLINE_CHROMIUM=1 to run intercepted Chromium cases")
    def test_asset_selector(self):
        asyncio.run(browser_cases(SOURCE.read_text(encoding="utf-8"),
                                  os.getenv("EO_TEST_CHROMIUM_PATH") or None))


if __name__ == "__main__":
    unittest.main(verbosity=2)
