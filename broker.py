"""
EO Broker Live Price Scraper + Adaptive Signal Engine  (v2 – reviewed)
======================================================================
Scrapes live prices from Expert Option using a headful Playwright browser
(persistent profile, so your login survives restarts) and feeds them into
adaptive online logistic-regression models that generate PAPER-trading signals.

IMPORTANT: Automated access to Expert Option likely violates their Terms of
Service. Personal paper-trading research only, at your own risk.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import time
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Optional
from pathlib import Path
from training_data import chronological_samples
from ensemble_models import MIN_SAMPLES_TO_TRAIN

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI
from playwright.async_api import async_playwright, BrowserContext, Page, Playwright
from supabase import create_client, Client
from telegram_notifications import NotificationStore, notification_worker

if TYPE_CHECKING:
    from ensemble_models import DualModelEnsemble

load_dotenv()

SUPABASE_URL = os.getenv("SUPABASE_URL", "")
SUPABASE_KEY = os.getenv("SUPABASE_KEY", "")
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
USER_DATA_DIR = os.getenv("USER_DATA_DIR", "./eo_profile")
BROWSER_CHANNEL = os.getenv("BROWSER_CHANNEL", "").strip()  # "chrome" = use installed Google Chrome
BROWSER_PATH = os.getenv("BROWSER_PATH", "").strip()        # or full path to a browser executable
BROWSER_ARGS = os.getenv("BROWSER_ARGS", "").split()          # e.g. --disable-gpu
BROWSER_HEADLESS = os.getenv("BROWSER_HEADLESS", "").strip().lower() in ("1", "true", "yes", "on")
ENSEMBLE_ENABLED = os.getenv("ENSEMBLE_ENABLED", "true").strip().lower() in ("1", "true", "yes", "on")
ENSEMBLE_CHECK_SECONDS = 1200  # how often to look at retraining (limits Supabase traffic)


def _viewport() -> dict:
    m = re.match(r"^(\d+)x(\d+)$", os.getenv("BROWSER_VIEWPORT", "1180x560").strip())
    return {"width": int(m.group(1)), "height": int(m.group(2))} if m else {"width": 1180, "height": 560}


PRICE_SOURCE = os.getenv("PRICE_SOURCE", "ws").strip().lower()  # ws = page's websocket ticks, dom = page text
SIGNAL_TEST_MODE = os.getenv("SIGNAL_TEST_MODE", "").strip().lower() in ("1", "true", "yes", "on")
TEST_INTERVAL_SECONDS = max(30, int(os.getenv("TEST_INTERVAL_SECONDS", "120") or 120))
_ASSET_RAW = os.getenv("ASSET_ID", "").strip()
ASSET_AUTO = _ASSET_RAW.lower() == "auto"       # pick the single asset ticking in the price range
ASSET_ID = int(_ASSET_RAW) if _ASSET_RAW.isdigit() else 0                  # EUR/USD asset id in the websocket feed
PRICE_SELECTOR = os.getenv("PRICE_SELECTOR", "").strip()  # exact CSS selector (from find_selector.py)
PRICE_MIN = float(os.getenv("PRICE_MIN", "0") or 0)       # sanity range, e.g. 0.9 for EUR/USD
PRICE_MAX = float(os.getenv("PRICE_MAX", "0") or 0)             # e.g. 1.4 ; 0 = no range check

SIGNAL_GATE = os.getenv("SIGNAL_GATE", "relaxed").lower()  # off|relaxed|strict
_raw_hours = os.getenv("ALLOWED_UTC_HOURS", "").strip()
ALLOWED_UTC_HOURS = {int(h.strip()) for h in _raw_hours.split(",") if h.strip().isdigit()}
EDGE_MODE = os.getenv("EDGE_MODE", "adaptive").lower()


def _float_env(name: str, default: float, lo: float, hi: float) -> float:
    try:
        return max(lo, min(hi, float(os.getenv(name, str(default)))))
    except ValueError:
        return default


SIGNAL_TOP_PERCENT = _float_env("SIGNAL_TOP_PERCENT", 3.0, 0.5, 50.0)
PAYOUT = _float_env("PAYOUT", 0.85, 0.5, 1.0)  # broker payout on a win
BREAKEVEN = 1.0 / (1.0 + PAYOUT)  # win rate needed to break even

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
SEQUENCE_LENGTH = 20
OBSERVATION_SECONDS = 12
TRADE_EXPIRATION_SECONDS = 300
RESOLUTION_POLL_INTERVAL = 3.0
VOID_AFTER_SECONDS = 120  # trade older than this with no exit price -> VOID
LEARNING_HISTORY_START_AT = datetime(2026, 10, 28, 12, tzinfo=timezone.utc)
LEARNING_HISTORY_LIMIT = 200

LEARNING_SAMPLE_SECONDS = 5
PRED_LOG_BUFFER_MAX = 2000        # unflushed prediction_logs rows kept in memory
PRED_LOG_RETENTION_DAYS = 14      # Supabase keeps 14 days; local predictions/*.csv.gz keep everything
MODEL_STATE_ID = "eobroker_live_v2"  # new id: feature set changed (5 -> 9)
MODEL_SAVE_SECONDS = 300

LR_START = 0.02
LR_FLOOR = 0.002
LR_DECAY_SAMPLES = 300
L2_STRENGTH = 0.01
GRAD_CLIP = 3.0
STATS_MIN_ALPHA = 0.002  # stats forget old regimes (~500-sample memory)

# (name, horizon seconds, feature window seconds, min relative move to learn)
HORIZONS = [
    ("30s", 30, None, 0.00002),
    ("1m", 60, 60, 0.00003),
    ("5m", 300, 300, 0.00005),
    ("15m", 900, 900, 0.00008),
    ("1h", 3600, 1800, 0.00015),
]
HISTORY_SECONDS = 1800
STORE_EVERY_N = 3
SAMPLE_FLUSH_SECONDS = 60
SAMPLE_BUFFER_MAX = 3000
MIN_TRAIN_SAMPLES = 300
MIN_EDGE = 0.08
MEDIUM_EDGE = 0.10
HIGH_EDGE = 0.15
SIGNAL_COOLDOWN_SECONDS = 55

# Browser recovery
BROWSER_HEALTH_CHECK_INTERVAL = 30
PRICE_STALE_SECONDS = 20
MAX_RELOADS_BEFORE_RELAUNCH = 2
MAX_BROWSER_RESTARTS = 10000
MAX_PRICE_JUMP = 0.05  # reject >5% tick-to-tick jumps as mis-scrapes
JUMP_ACCEPT_AFTER = 8  # ...unless it persists (asset switched)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s – %(message)s",
)
for noisy in ("httpx", "httpcore", "playwright"):
    logging.getLogger(noisy).setLevel(logging.WARNING)
logger = logging.getLogger("EO_Scraping_Engine")


async def db(fn):
    """Run a blocking supabase call off the event loop."""
    return await asyncio.to_thread(fn)


# ---------------------------------------------------------------------------
# Telegram helpers
# ---------------------------------------------------------------------------
def _safe_err(exc: Exception) -> str:
    """Error text that never contains the bot token (httpx puts URLs in errors)."""
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    msg, code = getattr(exc, "message", None), getattr(exc, "code", None)  # Supabase APIError
    if msg or code:
        return f"{type(exc).__name__} code={code} message={msg}"
    return type(exc).__name__


def format_signal(direction: str, price: float, score: float, expiry: int,
                  confidence: Optional[str] = None, gate: Optional[str] = None,
                  test: bool = False) -> str:
    """Telegram message: green block for BUY, red block for SELL (Telegram cannot colour text)."""
    buy = direction == "BUY"
    dot = "🟢" if buy else "🔴"
    arrow = "▲" if buy else "▼"
    bar = dot * 8
    lines = []
    if test:
        lines += ["🧪 <b>TEST ONLY, DO NOT TRADE</b>", ""]
    lines += [bar, f"<b>{direction} {arrow}  EUR/USD</b>", bar, ""]
    lines += [f"💰 Price: <code>{price:.5f}</code>", f"⏱ Expiry: {expiry}s"]
    if confidence:
        lines.append(f"🎯 Confidence: {confidence}")
    lines.append(f"📊 Score: <code>{score:+.4f}</code>")
    lines.append(f"🕒 Time: {datetime.now().strftime('%H:%M:%S')}")
    if gate:
        lines.append(f"🚦 Gate: {gate}")
    lines.append("")
    lines.append("<i>Pipeline check only: the model has shown no edge.</i>" if test
                 else "<i>Paper signal, not financial advice.</i>")
    return "\n".join(lines)


_TG_BLOCKED_AT: dict[str, float] = {}


async def broadcast_telegram(
    message: str, db_client: Client, subscribers: set[str] | None = None, broadcast_all: bool = True
) -> None:
    if not TELEGRAM_BOT_TOKEN or TELEGRAM_BOT_TOKEN.startswith("YOUR_"):
        logger.warning("Telegram token not configured – skipping broadcast.")
        return

    targets: set[str] = set()
    if subscribers:
        targets.update(subscribers)
    if broadcast_all:
        if TELEGRAM_CHAT_ID:
            targets.add(TELEGRAM_CHAT_ID)
        try:
            response = await db(lambda: db_client.table("bot_users").select("chat_id").execute())
            for user in response.data or []:
                targets.add(str(user["chat_id"]))
        except Exception as exc:
            logger.error("Error fetching subscriber list: %s", _safe_err(exc))
    elif not targets and TELEGRAM_CHAT_ID:
        targets.add(TELEGRAM_CHAT_ID)
    now_m = time.monotonic()
    targets = {c for c in targets if now_m - _TG_BLOCKED_AT.get(c, -1e9) >= 3600}

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    async with httpx.AsyncClient(timeout=12) as client:
        for chat_id in targets:
            try:
                resp = await client.post(
                    url, json={"chat_id": chat_id, "text": message, "parse_mode": "HTML"}
                )
                resp.raise_for_status()
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code == 403:
                    _TG_BLOCKED_AT[chat_id] = time.monotonic()
                    logger.warning("Telegram chat %s has blocked or never started the bot (403); skipping it for 1 hour.", chat_id)
                else:
                    logger.error("Telegram send to %s failed: %s", chat_id, _safe_err(exc))
            except Exception as exc:
                logger.error("Telegram send to %s failed: %s", chat_id, _safe_err(exc))


# ---------------------------------------------------------------------------
# Price parsing
# ---------------------------------------------------------------------------
_NUM_RE = re.compile(r"\d{1,3}(?:,\d{3})+(?![\d,])(?:\.\d+)?|\d+(?:[.,]\d+)?")


def parse_price(text: str) -> Optional[float]:
    """First number in text. Handles '1,234.56', '1.08543', '1,08543'.
    Ignores trailing things like '+0.2%' (old code glued them together)."""
    m = _NUM_RE.search(text or "")
    if not m:
        return None
    s = m.group(0)
    if "," in s and "." in s:
        s = s.replace(",", "")
    elif "," in s:
        # '1,234' / '12,345,678' = thousands separators; '1,08543' = decimal comma
        s = s.replace(",", "") if re.fullmatch(r"\d{1,3}(?:,\d{3})+", s) else s.replace(",", ".")
    try:
        v = float(s)
    except ValueError:
        return None
    return v if math.isfinite(v) and v > 0 else None


# ---------------------------------------------------------------------------
# Playwright price feed with recovery
# ---------------------------------------------------------------------------
def _flush_tick_archive() -> None:
    buf = getattr(_archive_tick, "_buf", [])
    if not buf:
        return
    _archive_tick._buf = []
    _archive_tick._last_flush = time.monotonic()
    import gzip, pathlib
    tdir = pathlib.Path("ticks")
    tdir.mkdir(exist_ok=True)
    by_day = {}
    for day, line in buf:
        by_day.setdefault(day, []).append(line)
    for day, lines in by_day.items():
        fp = tdir / f"{day}.csv.gz"
        is_new = not fp.exists()
        with gzip.open(fp, "at", encoding="utf-8") as fh:
            if is_new:
                fh.write("ts_utc,price\n")
            fh.writelines(lines)

def _archive_tick(ts_dt: datetime, val: float) -> None:
    try:
        buf = getattr(_archive_tick, "_buf", [])
        buf.append((ts_dt.strftime("%Y-%m-%d"), f"{ts_dt.timestamp():.3f},{val:.6f}\n"))
        _archive_tick._buf = buf
        if len(buf) >= 500 or (time.monotonic() - getattr(_archive_tick, "_last_flush", 0.0)) >= 60.0:
            _flush_tick_archive()
    except Exception:
        pass

def _classify_vol_regime(vol_bps: float, vol_ratio: float) -> str:
    if vol_ratio > 3.0 or vol_bps > 4.0:
        return "spike"
    if vol_bps < 0.6:
        return "low"
    if vol_bps > 1.8:
        return "high"
    return "normal"

def _archive_prediction_local(row: dict) -> None:
    try:
        import gzip, json, pathlib
        pdir = pathlib.Path("predictions")
        pdir.mkdir(exist_ok=True)
        day = str(row["predicted_at"])[:10]
        fp = pdir / f"{day}.csv.gz"
        cols = ["predicted_at","resolved_at","utc_hour","direction","confidence","entry_price","exit_price","outcome","correct","lgb_proba","nn_proba","ensemble_proba","edge","volatility","vol_regime","gate_open","features"]
        is_new = not fp.exists()
        import csv, io
        buf = io.StringIO()
        w = csv.writer(buf)  # quotes the features list, which contains commas
        if is_new:
            w.writerow(cols)
        w.writerow([json.dumps(row[c]) if c == "features" else ("" if row[c] is None else row[c]) for c in cols])
        with gzip.open(fp, "at", encoding="utf-8") as fh:
            fh.write(buf.getvalue())
    except Exception as exc:
        logger.warning("Local prediction archive write failed: %s", exc)

def _market_closed(now: datetime) -> bool:
    # Retail FX is shut from Friday ~21:00-22:00 UTC to Sunday ~21:00-22:00 UTC depending on US daylight time.
    # These bounds are deliberately the certain-closed part in both seasons.
    wd, minutes = now.weekday(), now.hour * 60 + now.minute
    if wd == 4:
        return minutes >= 22 * 60 + 15
    if wd == 5:
        return True
    if wd == 6:
        return minutes < 21 * 60 + 45
    return False


async def _select_favorite_eurusd(page) -> bool:
    """Open Assets (Favorites/Search) and select active spot EUR/USD only (React Native Web DIVs)."""
    if page is None or page.is_closed():
        return False
    try:
        select_btn = page.get_by_text("Select Asset", exact=False).first
        drawer_open = await select_btn.count() > 0 and await select_btn.is_visible(timeout=400)
        if not drawer_open:
            for opener in (
                r"text=/^\s*GBP\s*\/\s*USD/i",
                r"text=/^\s*[A-Z]{3}\s*\/\s*[A-Z]{3}/",
                r"text=/^\s*EUR\s*\/\s*USD/i",
            ):
                loc = page.locator(opener).first
                if await loc.count() > 0 and await loc.is_visible(timeout=300):
                    await loc.click()
                    await asyncio.sleep(1.0)
                    break

        async def _pick_spot_row() -> bool:
            rows = page.locator("div").filter(has_text=re.compile(r"EUR\s*/\s*USD", re.I))
            cnt = min(await rows.count(), 35)
            for idx in range(cnt):
                row = rows.nth(idx)
                if not await row.is_visible(timeout=150):
                    continue
                txt = " ".join((await row.inner_text()).split())
                if len(txt) > 60 or not re.search(r"EUR\s*/\s*USD", txt, re.I):
                    continue
                if "OTC" in txt.upper():
                    continue
                m_pay = re.search(r"(\d{2,3})\s*%", txt)
                if not m_pay:
                    continue
                await row.click()
                await asyncio.sleep(0.5)
                btn = page.get_by_text("Select Asset", exact=False).first
                if await btn.count() > 0 and await btn.is_visible(timeout=400):
                    await btn.click()
                    await asyncio.sleep(1.0)
                logger.info("Selected spot EUR/USD (%s%%) from Assets drawer automatically.", m_pay.group(1))
                return True
            return False

        if await _pick_spot_row():
            return True

        search_inp = page.locator("input[placeholder*='Search' i], input[type='search'], input").first
        if await search_inp.count() > 0 and await search_inp.is_visible(timeout=300):
            await search_inp.fill("EUR / USD")
            await asyncio.sleep(0.8)
            return await _pick_spot_row()
    except Exception as exc:
        logger.debug("Asset drawer selection attempt failed: %s", exc)
    return False


class PlaywrightScraperFeed:
    def __init__(self) -> None:
        self.playwright: Optional[Playwright] = None
        self.context: Optional[BrowserContext] = None
        self.page: Optional[Page] = None

        self.price_buffer: deque[float] = deque(maxlen=SEQUENCE_LENGTH)
        self.history: deque[tuple[float, float]] = deque(maxlen=HISTORY_SECONDS + 60)
        self.latest_price: Optional[float] = None
        self.last_update_at: Optional[datetime] = None
        self._last_sample_ts: Optional[float] = None
        self._pending_jump: list[float] = []
        self._candidates: dict = {}
        self._last_frame_at: Optional[float] = None
        self._frames_seen = 0
        self._auto_id = None
        self._seen_ticks: dict = {}
        self._cand_logged_at = 0.0

        self.is_running = True
        self._restart_count = 0
        self._reload_count = 0
        self._ever_had_price = False
        self._waiting_logged_at = datetime.now(timezone.utc)
        self._tasks: list[asyncio.Task] = []

        # Best-effort selectors – inspect the live page (F12) and put the
        # most specific one FIRST. Broad ones like div[class*='price'] can
        # match balance/payout widgets; the jump filter below is a safety net.
        self.price_selectors = ([PRICE_SELECTOR] if PRICE_SELECTOR else []) + [
            ".current-price",
            ".price-value",
            "div[class*='currentPrice']",
            "span[class*='deal-price']",
            "[data-testid*='price']",
            ".chart-price",
            ".asset-price",
            "div[class*='price']",
        ]

    async def start(self) -> None:
        logger.info("Starting Playwright scraper (headful, persistent profile)...")
        await self._launch_browser()
        self._tasks = [
            *([asyncio.create_task(self._extraction_loop(), name="extract")] if PRICE_SOURCE == "dom" else []),
            asyncio.create_task(self._sampler_loop(), name="sampler"),
            asyncio.create_task(self._health_monitor(), name="health"),
        ]

    async def _launch_browser(self) -> None:
        if self.context:
            try:
                await self.context.close()
            except Exception:
                pass
        if self.playwright is None:
            self.playwright = await async_playwright().start()

        # Persistent profile => login cookies survive relaunches.
        kwargs: dict = {"headless": BROWSER_HEADLESS, "viewport": _viewport(), "timeout": 60_000}
        kwargs["args"] = ["--window-position=0,0"] + BROWSER_ARGS  # keep the window on screen
        if BROWSER_PATH:
            kwargs["executable_path"] = BROWSER_PATH
        elif BROWSER_CHANNEL:
            kwargs["channel"] = BROWSER_CHANNEL
        self.context = await self.playwright.chromium.launch_persistent_context(USER_DATA_DIR, **kwargs)
        self.page = self.context.pages[0] if self.context.pages else await self.context.new_page()
        if PRICE_SOURCE == "ws":
            self.page.on("websocket", self._on_ws)
            self.context.on("page", lambda pg: pg.on("websocket", self._on_ws))
        logger.info("Browser ready. Log in manually if needed, then open the EUR/USD chart.")
        await self.page.goto("https://expertoption.com", timeout=90_000)
        asyncio.create_task(self._auto_enter_platform())

    async def _notify_owner_login(self, reason: str) -> None:
        now = time.monotonic()
        if now - getattr(self, "_last_login_alert_at", 0.0) < 1800:
            return
        if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
            return
        self._last_login_alert_at = now
        msg = (
            "🔐 <b>Manual Login Required</b>\n"
            f"Reason: {reason}\n"
            "Open Windows App (<code>84.12.112.16</code>) to sign back into Expert Option."
        )
        try:
            async with httpx.AsyncClient(timeout=12) as client:
                resp = await client.post(
                    f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
                    json={"chat_id": TELEGRAM_CHAT_ID, "text": msg, "parse_mode": "HTML"},
                )
                resp.raise_for_status()
            logger.warning("Sent owner-only manual login alert to TELEGRAM_CHAT_ID.")
        except Exception as exc:
            logger.error("Failed to send owner login alert: %s", exc)

    async def _auto_enter_platform(self) -> None:
        for _ in range(15):
            await asyncio.sleep(2)
            if self._ever_had_price or self.page is None or self.page.is_closed():
                break
            try:
                trade_btn = self.page.locator("a:has-text('Trade Now'), button:has-text('Trade Now')").first
                if await trade_btn.count() > 0 and await trade_btn.is_visible(timeout=500):
                    await trade_btn.click()
                    logger.info("Clicked 'Trade Now' automatically.")
                    await asyncio.sleep(3)
                await self.page.keyboard.press("Escape")
                if "/login" in self.page.url or await self.page.locator("input[type=password]").count() > 0:
                    await self._notify_owner_login("Login screen detected in browser.")
                for sel in ("[class*='modal'] [class*='close']", "[class*='popup'] [class*='close']", "button[aria-label='Close']"):
                    btn = self.page.locator(sel).first
                    if await btn.count() > 0 and await btn.is_visible(timeout=300):
                        await btn.click()
                        logger.info("Dismissed popup/deposit modal automatically.")
            except Exception:
                pass

    # ---- websocket price source (read-only: only incoming market ticks are used) ----
    def _on_ws(self, ws) -> None:
        ws.on("framereceived", self._on_frame)

    def _on_frame(self, payload) -> None:
        self._last_frame_at = datetime.now(timezone.utc).timestamp()
        self._frames_seen += 1
        try:
            if isinstance(payload, (bytes, bytearray)):
                payload = bytes(payload).decode("utf-8")
            if '"candles"' not in payload:  # ignore everything except market candles
                return
            obj = json.loads(payload)
            if obj.get("action") != "candles":
                return
            msg = obj.get("message")
            if not isinstance(msg, dict):
                return
            aid = msg.get("assetId")
            ticks: list[float] = []
            for c in msg.get("candles") or []:
                v = c.get("v")
                if c.get("tf") == 0 and isinstance(v, list) and v and isinstance(v[0], (int, float)):
                    ticks.append(float(v[0]))  # tf=0 is a live tick: v = [price]
            if not ticks:
                return
            if (PRICE_MAX <= 0 or PRICE_MIN <= ticks[-1] <= PRICE_MAX) and len(self._seen_ticks) < 20:
                self._seen_ticks[aid] = ticks[-1]
            target = ASSET_ID or self._auto_id
            if target is None:
                if PRICE_MAX > 0 and PRICE_MIN <= ticks[-1] <= PRICE_MAX:
                    self._candidates[aid] = ticks[-1]
                if ASSET_AUTO and len(self._candidates) == 1:
                    self._auto_id = next(iter(self._candidates))
                    logger.info("ASSET_ID=auto: using asset id %s (the only asset ticking in your price range). "
                                "Check that its price matches your EUR/USD chart.", self._auto_id)
                    target = self._auto_id
                else:
                    now = datetime.now(timezone.utc).timestamp()
                    if self._candidates and now - self._cand_logged_at > 20:
                        self._cand_logged_at = now
                        logger.warning("ASSET_ID is not set. Assets with prices in range: %s. "
                                       "Put ASSET_ID=<id> (or auto) in .env.", self._candidates)
                    if target is None:
                        return
            if aid != target:
                return
            for tick in ticks:
                self._accept_price(tick)
        except Exception as exc:
            logger.debug("ws frame ignored: %s", exc)

    async def _extraction_loop(self) -> None:
        while self.is_running:
            try:
                if self.page is None or self.page.is_closed():
                    await asyncio.sleep(1)
                    continue

                price_text: Optional[str] = None
                for selector in self.price_selectors:
                    try:
                        locator = self.page.locator(selector).first
                        if await locator.count() > 0 and await locator.is_visible(timeout=300):
                            text = await locator.inner_text(timeout=500)
                            if text and any(c.isdigit() for c in text):
                                price_text = text
                                break
                    except Exception:
                        continue

                val = parse_price(price_text) if price_text else None
                if val is not None:
                    self._accept_price(val)
            except Exception as exc:
                logger.debug("Extraction tick error (non-fatal): %s", exc)
            await asyncio.sleep(0.25)

    def _accept_price(self, val: float) -> None:
        if PRICE_MAX > 0 and not (PRICE_MIN <= val <= PRICE_MAX):
            return  # wrong element (balance, payout, %, ...) – ignore
        prev = self.latest_price
        if prev is not None and abs(val / prev - 1) > MAX_PRICE_JUMP:
            self._pending_jump.append(val)
            if len(self._pending_jump) < JUMP_ACCEPT_AFTER:
                return  # probably a mis-scrape
            logger.warning("Price level changed %.5f -> %.5f persistently; resetting buffers.", prev, val)
            self.price_buffer.clear()
            self.history.clear()
        self._pending_jump.clear()
        if not self._ever_had_price:
            logger.info("First price received: %.5f (compare with your chart)", val)
        self.latest_price = val
        self.last_update_at = datetime.now(timezone.utc)
        self._ever_had_price = True
        self._reload_count = 0
        self._restart_count = 0
        _archive_tick(self.last_update_at, val)

    async def _sampler_loop(self) -> None:
        while self.is_running:
            await asyncio.sleep(1)
            if self.latest_price is None or not self.has_fresh_price():
                continue
            ts = datetime.now(timezone.utc).timestamp()
            # A gap means old samples are not contiguous with new ones.
            if self._last_sample_ts is not None and ts - self._last_sample_ts > 3.5:
                self.price_buffer.clear()
            self._last_sample_ts = ts
            self.price_buffer.append(self.latest_price)
            self.history.append((ts, self.latest_price))

    async def _health_monitor(self) -> None:
        while self.is_running:
            await asyncio.sleep(BROWSER_HEALTH_CHECK_INTERVAL)
            now = datetime.now(timezone.utc)

            if not self._ever_had_price:
                # Still waiting for the user to log in – never restart here.
                if (now - self._waiting_logged_at).total_seconds() >= 60:
                    fa = (now.timestamp() - self._last_frame_at) if self._last_frame_at else None
                    logger.info(
                        "Waiting for EUR/USD ticks. Site data frames received: %s (last %s). "
                        "Assets ticking in range: %s. ASSET_ID=%s",
                        self._frames_seen, "never" if fa is None else f"{fa:.0f}s ago",
                        self._seen_ticks or "none", ASSET_ID or "unset")
                    if self._frames_seen == 0:
                        logger.info("-> No data from the site at all: is the page loaded and logged in?")
                    elif ASSET_ID and self._seen_ticks and ASSET_ID not in self._seen_ticks:
                        logger.warning("-> Ticks exist for other asset ids (see list above). Set ASSET_ID=auto, or the id matching your chart.")
                    elif not self._seen_ticks:
                        logger.info("-> Site is connected but no EUR/USD ticks yet: checking Favorites for spot EUR/USD...")
                    self._waiting_logged_at = now
                if self._frames_seen > 0 and not _market_closed(now) and now.timestamp() - getattr(self, "_last_asset_pick_at", 0.0) >= 35:
                    self._last_asset_pick_at = now.timestamp()
                    await _select_favorite_eurusd(self.page)
                continue

            age = (now - self.last_update_at).total_seconds() if self.last_update_at else 1e9
            if age <= PRICE_STALE_SECONDS:
                continue

            if _market_closed(now):
                if now.timestamp() - getattr(self, "_closed_logged_at", 0.0) >= 3600:
                    self._closed_logged_at = now.timestamp()
                    logger.info("FX market closed for the weekend: feed recovery paused until Sunday about 21:45 UTC.")
                continue

            if not ASSET_ID:
                self._auto_id = None
                self._candidates.clear()

            frame_age = (now.timestamp() - self._last_frame_at) if self._last_frame_at else 1e9
            if PRICE_SOURCE == "ws" and frame_age < 15 and age <= 120:
                logger.warning(
                    "No EUR/USD ticks for %.0fs, but the site's data IS flowing. Checking Favorites for EUR/USD or EUR/USD OTC...", age)
                if now.timestamp() - getattr(self, "_last_asset_pick_at", 0.0) >= 35:
                    self._last_asset_pick_at = now.timestamp()
                    await _select_favorite_eurusd(self.page)
                continue
            logger.warning("Price stale for %.0fs (last site data %.0fs ago).", age, min(frame_age, 9999))
            try:
                if self.page is None or self.page.is_closed() or self._reload_count >= MAX_RELOADS_BEFORE_RELAUNCH:
                    if self._restart_count >= MAX_BROWSER_RESTARTS:
                        logger.error("Max browser restarts reached. Stopping scraper.")
                        self.is_running = False
                        break
                    self._restart_count += 1
                    self._reload_count = 0
                    logger.warning("Relaunching browser (restart #%s)", self._restart_count)
                    await self._launch_browser()
                else:
                    self._reload_count += 1
                    logger.warning("Reloading page and selecting EUR/USD favorite (attempt %s)", self._reload_count)
                    await self.page.reload(timeout=60_000)
                    await asyncio.sleep(3)
                    await _select_favorite_eurusd(self.page)
            except Exception as exc:
                logger.error("Browser recovery failed: %s", exc)
                await asyncio.sleep(10)

    # Public helpers
    def get_latest_prices(self, n: int) -> list[float]:
        return list(self.price_buffer)[-n:]

    def get_current_price(self) -> Optional[float]:
        return self.price_buffer[-1] if self.price_buffer else None

    def has_full_price_window(self) -> bool:
        return len(self.price_buffer) == SEQUENCE_LENGTH

    def has_fresh_price(self, max_age_seconds: float = 5.0) -> bool:
        if self.last_update_at is None:
            return False
        return 0 <= (datetime.now(timezone.utc) - self.last_update_at).total_seconds() <= max_age_seconds

    def price_at(self, ts: float, tolerance: float = 3.0) -> Optional[float]:
        """Sampled price closest to unix time ts (None if no sample within tolerance)."""
        best: Optional[tuple[float, float]] = None
        for t, p in reversed(self.history):
            d = abs(t - ts)
            if best is None or d < best[0]:
                best = (d, p)
            if t < ts - tolerance:
                break
        return best[1] if best and best[0] <= tolerance else None

    def newest_ts(self) -> Optional[float]:
        return self.history[-1][0] if self.history else None

    def get_window(self, seconds: float, points: int = SEQUENCE_LENGTH) -> Optional[list[float]]:
        if not self.history:
            return None
        newest_ts = self.history[-1][0]
        recent = [(ts, p) for ts, p in self.history if newest_ts - ts <= seconds]
        if len(recent) < 0.8 * seconds or newest_ts - recent[0][0] < 0.9 * seconds:
            return None
        last = len(recent) - 1
        return [recent[round(i * last / (points - 1))][1] for i in range(points)]

    async def stop(self) -> None:
        self.is_running = False
        for t in self._tasks:
            t.cancel()
        try:
            if self.context:
                await self.context.close()
        except Exception:
            pass
        try:
            if self.playwright:
                await self.playwright.stop()
        except Exception:
            pass
        logger.info("Playwright scraper stopped.")


# ---------------------------------------------------------------------------
# Adaptive ML components
# ---------------------------------------------------------------------------
FEATURE_NAMES = [
    "trend", "mom5", "mom10", "last_move", "zscore",
    "vol_bps", "vol_ratio", "range_pos", "up_down_bal",
]
N_FEATURES = len(FEATURE_NAMES)


class RunningStats:
    """Welford-style mean/variance that gradually forgets (exponential floor on alpha)."""

    def __init__(self, size: int) -> None:
        self.n = 0
        self.mean = [0.0] * size
        self.var = [0.0] * size

    def update(self, x: list[float]) -> None:
        self.n += 1
        a = max(1.0 / self.n, STATS_MIN_ALPHA)
        for i, v in enumerate(x):
            d = v - self.mean[i]
            self.mean[i] += a * d
            self.var[i] = (1 - a) * (self.var[i] + a * d * d)

    def standardize(self, x: list[float]) -> list[float]:
        if self.n < 30:
            return [0.0] * len(x)
        out = []
        for i, v in enumerate(x):
            std = math.sqrt(self.var[i]) if self.var[i] > 0 else 0.0
            out.append(0.0 if std < 1e-9 else max(-5.0, min(5.0, (v - self.mean[i]) / std)))
        return out


class OnlineLogisticModel:
    def __init__(self, n_features: int = N_FEATURES, l2: float = L2_STRENGTH) -> None:
        self.w = [0.0] * n_features
        self.b = 0.0
        self.l2 = l2
        self.stats = RunningStats(n_features)
        self.n_updates = 0

    @staticmethod
    def _sigmoid(z: float) -> float:
        z = max(-30.0, min(30.0, z))
        return 1.0 / (1.0 + math.exp(-z))

    def predict_proba(self, features: list[float]) -> float:
        x = self.stats.standardize(features)
        return self._sigmoid(self.b + sum(w * v for w, v in zip(self.w, x)))

    def update(self, features: list[float], label: float) -> None:
        self.stats.update(features)
        x = self.stats.standardize(features)
        p = self._sigmoid(self.b + sum(w * v for w, v in zip(self.w, x)))
        err = max(-GRAD_CLIP, min(GRAD_CLIP, p - label))
        lr = max(LR_FLOOR, LR_START / (1 + self.n_updates / LR_DECAY_SAMPLES))
        for i in range(len(self.w)):
            self.w[i] -= lr * (err * x[i] + self.l2 * self.w[i])
        self.b -= lr * err  # bias is not regularised
        self.n_updates += 1

    def to_dict(self) -> dict:
        return {
            "w": self.w, "b": self.b, "n_updates": self.n_updates,
            "stats_n": self.stats.n, "stats_mean": self.stats.mean, "stats_var": self.stats.var,
        }

    def load_dict(self, d: dict) -> None:
        n = len(self.w)
        w, mean, var = d["w"], d["stats_mean"], d["stats_var"]
        if not (len(w) == len(mean) == len(var) == n):
            raise ValueError(f"saved model has {len(w)} features, expected {n}")
        self.w = [float(v) for v in w]
        self.b = float(d["b"])
        self.n_updates = int(d["n_updates"])
        self.stats.n = int(d["stats_n"])
        self.stats.mean = [float(v) for v in mean]
        self.stats.var = [float(v) for v in var]


def extract_features(prices: list[float]) -> Optional[list[float]]:
    n = len(prices)
    if n < 10 or min(prices) <= 0:
        return None
    returns = [math.log(prices[i] / prices[i - 1]) for i in range(1, n)]
    mean_r = sum(returns) / len(returns)
    vol = math.sqrt(sum((r - mean_r) ** 2 for r in returns) / len(returns))
    if vol == 0:
        return None
    x_mean = (n - 1) / 2
    y_mean = sum(prices) / n
    sxx = sum((i - x_mean) ** 2 for i in range(n))
    slope = sum((i - x_mean) * (prices[i] - y_mean) for i in range(n)) / sxx
    price_std = math.sqrt(sum((p - y_mean) ** 2 for p in prices) / n)

    trend = slope / (vol * prices[-1])
    mom5 = sum(returns[-5:]) / (vol * math.sqrt(5))
    mom10 = sum(returns[-10:]) / (vol * math.sqrt(min(10, len(returns))))
    last_move = returns[-1] / vol
    zscore = (prices[-1] - y_mean) / (price_std + 1e-12)
    vol_bps = min(vol * 1e4, 50.0)
    rms_all = math.sqrt(sum(r * r for r in returns) / len(returns))
    rms_recent = math.sqrt(sum(r * r for r in returns[-5:]) / 5)
    vol_ratio = min(rms_recent / rms_all, 5.0) if rms_all > 0 else 1.0
    hi, lo = max(prices), min(prices)
    range_pos = 0.0 if hi == lo else 2 * (prices[-1] - lo) / (hi - lo) - 1
    up = sum(r for r in returns if r > 0)
    dn = -sum(r for r in returns if r < 0)
    balance = (up - dn) / (up + dn) if (up + dn) > 0 else 0.0

    feats = [trend, mom5, mom10, last_move, zscore, vol_bps, vol_ratio, range_pos, balance]
    return [max(-10.0, min(10.0, f)) for f in feats]


class JarvisLearningModule:
    def __init__(self, memory_size: int = 200) -> None:
        self.outcome_memory: deque[tuple[float, bool]] = deque(maxlen=memory_size)
        self.total_wins = 0
        self.total_trades = 0
        self.model = OnlineLogisticModel()
        self.last_edge: Optional[float] = None
        self.recent_abs_edges: deque[float] = deque(maxlen=1500)
        self.shadow_memory: deque[bool] = deque(maxlen=60)
        self.last_shadow_at: Optional[datetime] = None

    extract_features = staticmethod(extract_features)

    def evaluate_sequence(self, prices: list[float]) -> tuple[int, float, int, str]:
        features = self.extract_features(prices)
        if features is None or self.model.n_updates < MIN_TRAIN_SAMPLES:
            return 0, 0.0, TRADE_EXPIRATION_SECONDS, "Low"

        edge = self.model.predict_proba(features) - 0.5
        self.last_edge = edge
        self.recent_abs_edges.append(abs(edge))

        min_edge, medium_edge, high_edge = self.thresholds()
        if abs(edge) < min_edge:
            return 0, edge, TRADE_EXPIRATION_SECONDS, "Low"

        direction = 1 if edge > 0 else -1
        confidence = "High" if abs(edge) >= high_edge else ("Medium" if abs(edge) >= medium_edge else "Low")
        if confidence != "Low" and not self.gate_allows():
            confidence = "Low"
        return direction, edge, TRADE_EXPIRATION_SECONDS, confidence

    def thresholds(self) -> tuple[float, float, float]:
        if EDGE_MODE != "adaptive" or len(self.recent_abs_edges) < 300:
            return MIN_EDGE, MEDIUM_EDGE, HIGH_EDGE
        ranked = sorted(self.recent_abs_edges)
        last = len(ranked) - 1
        medium = ranked[int(last * (1 - SIGNAL_TOP_PERCENT / 100))]
        high = ranked[int(last * (1 - SIGNAL_TOP_PERCENT / 500))]
        return max(medium, 0.002), medium, max(high, medium)

    def record_shadow(self, edge: float, correct: bool, when: datetime) -> None:
        if abs(edge) < self.thresholds()[0]:
            return
        if self.last_shadow_at is not None and (when - self.last_shadow_at).total_seconds() < TRADE_EXPIRATION_SECONDS:
            return
        self.last_shadow_at = when
        self.shadow_memory.append(bool(correct))

    def gate_allows(self) -> bool:
        if ALLOWED_UTC_HOURS and datetime.now(timezone.utc).hour not in ALLOWED_UTC_HOURS:
            return False
        outcomes = list(self.shadow_memory)
        if SIGNAL_GATE == "off":
            return True
        if SIGNAL_GATE == "strict":
            # Needs positive evidence: enough data AND lower bound above 50%.
            return len(outcomes) >= 30 and self.wilson_lower_bound(outcomes) >= 0.5
        # relaxed: only blocks when provably worse than a coin flip
        return not (len(outcomes) >= 30 and self.wilson_upper_bound(outcomes) < 0.50)

    def gate_status(self) -> str:
        outcomes = list(self.shadow_memory)
        if not outcomes:
            return f"{SIGNAL_GATE}:{'open' if self.gate_allows() else 'BLOCKED'}(no data)"
        return (
            f"{SIGNAL_GATE}:{'open' if self.gate_allows() else 'BLOCKED'}"
            f"(win={100 * sum(outcomes) / len(outcomes):.0f}% n={len(outcomes)}, "
            f"breakeven={100 * BREAKEVEN:.0f}%)"
        )

    @staticmethod
    def _wilson(outcomes: list[bool], sign: int, default: float) -> float:
        n = len(outcomes)
        if n == 0:
            return default
        p = sum(outcomes) / n
        z = 1.96
        denom = 1 + z**2 / n
        return (p + z**2 / (2 * n) + sign * z * math.sqrt((p * (1 - p) + z**2 / (4 * n)) / n)) / denom

    @staticmethod
    def wilson_upper_bound(outcomes: list[bool]) -> float:
        return JarvisLearningModule._wilson(outcomes, +1, 1.0)

    @staticmethod
    def wilson_lower_bound(outcomes: list[bool]) -> float:
        return JarvisLearningModule._wilson(outcomes, -1, 0.0)

    def _record_outcome(self, score: float, was_win: bool) -> None:
        self.outcome_memory.append((score, was_win))
        self.total_trades += 1
        if was_win:
            self.total_wins += 1

    def learn_from_outcome(self, score: float, was_win: bool) -> None:
        self._record_outcome(score, was_win)
        wins = sum(won for _, won in self.outcome_memory)
        logger.info(
            "[JARVIS] recent_signals=%s win_rate=%.1f%% (breakeven %.1f%%)",
            len(self.outcome_memory),
            100 * wins / len(self.outcome_memory) if self.outcome_memory else 0,
            100 * BREAKEVEN,
        )


# ---------------------------------------------------------------------------
# Horizon trackers
# ---------------------------------------------------------------------------
class HorizonTracker:
    def __init__(self, name: str, seconds: int, window_seconds: Optional[int], min_move: float) -> None:
        self.name = name
        self.seconds = seconds
        self.window_seconds = window_seconds
        self.min_move = min_move  # RELATIVE move (fraction of entry price)
        self.model = OnlineLogisticModel()
        self.pending: deque = deque()
        self.hits: deque[bool] = deque(maxlen=500)
        self.strong_hits: deque[bool] = deque(maxlen=500)
        self.ties = 0
        self.small_moves = 0
        self.seen = 0
        self.on_result = None
        self.recent_abs: deque[float] = deque(maxlen=1000)

    def add_sample(self, now: datetime, features: list[float], price: float) -> None:
        edge = (self.model.predict_proba(features) - 0.5) if self.model.n_updates >= 30 else None
        self.pending.append((now, features, price, edge))

    def resolve(self, now: datetime, price: float) -> list[dict]:
        finished = []
        while self.pending:
            sampled_at, features, entry, edge = self.pending[0]
            age = (now - sampled_at).total_seconds()
            if age < self.seconds:
                break
            self.pending.popleft()

            if age > self.seconds + 10:
                continue  # resolved too late (feed gap) – exit price not comparable
            if price == entry:
                self.ties += 1
                continue

            went_up = price > entry
            if edge is not None:
                correct = (edge > 0) == went_up
                self.hits.append(correct)
                if self.on_result:
                    self.on_result(edge, correct, now)
                self.recent_abs.append(abs(edge))
                strong_cut = (
                    sorted(self.recent_abs)[int(0.9 * (len(self.recent_abs) - 1))]
                    if len(self.recent_abs) >= 100 else MEDIUM_EDGE
                )
                if abs(edge) >= strong_cut:
                    self.strong_hits.append(correct)

            if abs(price / entry - 1) < self.min_move:
                self.small_moves += 1
            else:
                self.model.update(features, 1 if went_up else 0)

            self.seen += 1
            if self.seen % STORE_EVERY_N == 0:
                finished.append({
                    "created_at": sampled_at.isoformat(),
                    "horizon_seconds": self.seconds,
                    "features": [round(f, 6) for f in features],
                    "entry_price": entry,
                    "exit_price": round(price, 5),
                    "label": 1 if went_up else 0,
                    "predicted_edge": None if edge is None else round(edge, 4),
                })
        return finished

    def summary(self) -> str:
        def pct(v: deque) -> str:
            return f"{100 * sum(v) / len(v):.1f}% (n={len(v)})" if v else "n/a"
        return f"{self.name}: learned={self.model.n_updates} acc={pct(self.hits)} strong={pct(self.strong_hits)}"


# ---------------------------------------------------------------------------
# Main bot engine
# ---------------------------------------------------------------------------
class EOLivePredictorBot:
    def __init__(self) -> None:
        for name, value in (
            ("SUPABASE_URL", SUPABASE_URL), ("SUPABASE_KEY", SUPABASE_KEY),
            ("TELEGRAM_BOT_TOKEN", TELEGRAM_BOT_TOKEN), ("TELEGRAM_CHAT_ID", TELEGRAM_CHAT_ID),
        ):
            if not value:
                raise RuntimeError(f"Missing required environment variable: {name}")

        self.feed = PlaywrightScraperFeed()
        self.jarvis = JarvisLearningModule()
        self.trackers = [HorizonTracker(*h) for h in HORIZONS]
        self.ensemble: Optional[DualModelEnsemble] = None
        if ENSEMBLE_ENABLED:
            from ensemble_models import DualModelEnsemble

            self.ensemble = DualModelEnsemble(horizon_seconds=TRADE_EXPIRATION_SECONDS)
        self.ensemble_sample_count = 0
        self._ens_pending: deque = deque()
        self.ens_shadow: deque[bool] = deque(maxlen=60)   # signal-grade ensemble predictions, >= 30 s apart
        self.ens_hits: deque[bool] = deque(maxlen=500)    # every ensemble prediction
        self._ens_last_shadow_at: Optional[datetime] = None
        self._ens_checked_at = 0.0
        self.last_ai_output: Optional[dict] = None
        self.last_ai_status_log_at = 0.0
        self._ensemble_samples: list[dict] = []
        self.trackers[2].model = self.jarvis.model
        self.trackers[2].on_result = self.jarvis.record_shadow

        self.sample_buffer: list[dict] = []
        self.subscribers: set[str] = set()
        self.is_running = True
        self.trading_unlocked = False
        self.unlock_time = datetime.now() + timedelta(seconds=OBSERVATION_SECONDS)
        self.last_signal_time = datetime.now() - timedelta(seconds=60)
        self.last_test_time = datetime.now() - timedelta(seconds=TEST_INTERVAL_SECONDS)
        self.last_model_save = datetime.now(timezone.utc)

        self.db_client: Client = create_client(SUPABASE_URL, SUPABASE_KEY)
        notification_dir = os.getenv("EO_NOTIFICATION_STATE_DIR", str(Path.home() / ".local/state/eo-broker-notifications"))
        self.notifications = NotificationStore(notification_dir)
        self._notification_stop = asyncio.Event()
        logger.info("Connected to Supabase.")

    def load_samples_for_ensemble(self, pages: int = 3) -> list[dict]:
        """Recent 30 s learning samples for ensemble training.

        Filtered server-side. Supabase returns at most 1000 rows per request, so the old
        `.limit(8000)` silently returned 1000 rows of ALL horizons (about 200 of them 30 s ones,
        which is why the warm-up counter never reached 400). We page through instead.
        """
        min_move = next(h[3] for h in HORIZONS if h[1] == TRADE_EXPIRATION_SECONDS)
        samples: list[dict] = []
        try:
            for p in range(pages):
                lo = p * 1000
                resp = (
                    self.db_client.table("learning_samples")
                    .select("id, created_at, features, label, entry_price, exit_price")
                    .eq("horizon_seconds", TRADE_EXPIRATION_SECONDS)
                    .order("id", desc=True)
                    .range(lo, lo + 999)
                    .execute()
                )
                rows = resp.data or []
                for r in rows:
                    feats, label = r.get("features"), r.get("label")
                    if feats is None or label is None:
                        continue
                    if isinstance(feats, str):
                        feats = json.loads(feats)
                    if len(feats) != 9:
                        continue
                    try:  # same filter as the online model: ignore moves too small to mean anything
                        if abs(float(r["exit_price"]) / float(r["entry_price"]) - 1) < min_move:
                            continue
                    except Exception:
                        continue
                    samples.append({"id": r.get("id"), "created_at": r.get("created_at"), "features": feats, "label": label})
                if len(rows) < 1000:
                    break
            return chronological_samples(samples)
        except Exception as exc:
            logger.error("Failed to load samples for ensemble: %s", _safe_err(exc))
            return []

    async def maybe_retrain_ensemble(self) -> None:
        """Retrain LightGBM + Neural Net when due. Network and training both run off the event loop."""
        if self.ensemble is None:
            return
        now = datetime.now(timezone.utc).timestamp()
        if now - self._ens_checked_at < ENSEMBLE_CHECK_SECONDS:
            return
        self._ens_checked_at = now
        samples = await db(lambda: self.load_samples_for_ensemble())
        self.ensemble_sample_count = len(samples)
        if len(samples) < MIN_SAMPLES_TO_TRAIN:
            logger.info(
                "Local AI ensemble warming up: %s/%s labeled samples available.",
                len(samples), MIN_SAMPLES_TO_TRAIN,
            )
            return
        trained = await asyncio.to_thread(self.ensemble.maybe_retrain, samples)
        if not trained and not self.ensemble.is_ready:
            logger.warning(
                "Local AI ensemble is not ready; %s labeled samples loaded but training did not complete.",
                len(samples),
            )

    # ---- ensemble shadow tracking: judge it on its own out-of-sample record ----
    def _ens_add_sample(self, now: datetime, features: list[float], price: float) -> None:
        if self.ensemble is None or not self.ensemble.is_ready:
            return
        pred = self.ensemble.predict(features)
        self._ens_pending.append((now, price, pred, list(features), self._ens_gate_allows()))

    def _ens_resolve(self, now: datetime, price: float) -> None:
        while self._ens_pending:
            t0, entry, pred, feats, gate_open = self._ens_pending[0]
            age = (now - t0).total_seconds()
            if age < TRADE_EXPIRATION_SECONDS:
                break
            self._ens_pending.popleft()
            edge, conf = pred.edge, pred.confidence
            if age > TRADE_EXPIRATION_SECONDS + 10:
                continue
            vol_bps = float(feats[5]) if len(feats) > 5 else 0.0
            vol_ratio = float(feats[6]) if len(feats) > 6 else 1.0
            if price == entry:
                outcome, correct = "TIE", False
            else:
                correct = (edge > 0) == (price > entry)
                outcome = "WIN" if correct else "LOSS"
            row = {
                "predicted_at": t0.isoformat(),
                "resolved_at": now.isoformat(),
                "utc_hour": int(t0.hour),
                "direction": "BUY" if edge >= 0 else "SELL",
                "confidence": conf,
                "entry_price": round(float(entry), 6),
                "exit_price": round(float(price), 6),
                "outcome": outcome,
                "correct": bool(correct),
                "lgb_proba": round(float(pred.lgb_proba), 6) if pred.lgb_proba is not None else None,
                "nn_proba": round(float(pred.nn_proba), 6) if pred.nn_proba is not None else None,
                "ensemble_proba": round(float(pred.proba), 6),
                "edge": round(float(edge), 6),
                "volatility": round(vol_bps, 4),
                "vol_regime": _classify_vol_regime(vol_bps, vol_ratio),
                "gate_open": bool(gate_open),
                "features": [round(float(x), 6) for x in feats],
            }
            _archive_prediction_local(row)
            q = getattr(self, "_pred_log_buffer", None)
            if q is None:
                q = []
                self._pred_log_buffer = q
            if len(q) < PRED_LOG_BUFFER_MAX:
                q.append(row)
            if price == entry or edge == 0:
                continue
            self.ens_hits.append(correct)
            if conf in ("Medium", "High") and (
                self._ens_last_shadow_at is None
                or (now - self._ens_last_shadow_at).total_seconds() >= TRADE_EXPIRATION_SECONDS
            ):
                self._ens_last_shadow_at = now
                self.ens_shadow.append(correct)

    def _ens_gate_allows(self) -> bool:
        if ALLOWED_UTC_HOURS and datetime.now(timezone.utc).hour not in ALLOWED_UTC_HOURS:
            return False
        o = list(self.ens_shadow)
        if SIGNAL_GATE == "off":
            return True
        if SIGNAL_GATE == "strict":
            return len(o) >= 30 and JarvisLearningModule.wilson_lower_bound(o) >= BREAKEVEN
        return not (len(o) >= 30 and JarvisLearningModule.wilson_upper_bound(o) < 0.5)

    def _ens_gate_status(self) -> str:
        o = list(self.ens_shadow)
        wr = f"win={100 * sum(o) / len(o):.0f}% n={len(o)}" if o else "no data yet"
        return (f"ensemble {SIGNAL_GATE}:{'open' if self._ens_gate_allows() else 'BLOCKED'}"
                f"({wr}, breakeven={100 * BREAKEVEN:.0f}%)")

    def check_database(self) -> None:
        """Fail loudly and clearly if Supabase is mis-set-up (wrong key / missing tables)."""
        try:
            import base64, json
            part = SUPABASE_KEY.split(".")[1]
            role = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))).get("role")
            if role == "anon":
                logger.warning("SUPABASE_KEY is the ANON key. Use the service_role key "
                               "(Supabase > Project Settings > API), or turn off RLS on the tables.")
        except Exception:
            pass
        for table in ("bot_users", "paper_trades", "model_state", "learning_samples"):
            try:
                self.db_client.table(table).select("*").limit(1).execute()
            except Exception as exc:
                logger.error("Supabase table '%s' NOT usable: %s  -> run the SQL from the README "
                             "and use the service_role key.", table, _safe_err(exc))

    async def start(self) -> None:
        logger.info("EO Live Predictor Bot starting...")
        await db(self.check_database)
        await db(self.restore_model_state)
        await db(self.restore_learning_history)
        try:
            users = await db(lambda: self.db_client.table("bot_users").select("chat_id,username").execute())
            for user in users.data or []: self.notifications.import_subscriber(user["chat_id"], user.get("username"))
        except Exception as exc:
            logger.warning("Could not refresh Telegram subscribers: %s", _safe_err(exc))
        await self.maybe_retrain_ensemble()
        await self.feed.start()

        tasks = [
            asyncio.create_task(self.monitor_phase(), name="monitor"),
            asyncio.create_task(self.telegram_listener_loop(), name="telegram"),
            asyncio.create_task(self.execution_loop(), name="execution"),
            asyncio.create_task(self.learning_loop(), name="learning"),
            asyncio.create_task(self.resolve_trades(), name="resolve"),
            asyncio.create_task(self.periodic_maintenance(), name="maintenance"),
            asyncio.create_task(self.notification_sync_loop(), name="notification-sync"),
            asyncio.create_task(self.notification_delivery_loop(), name="notification-delivery"),
        ]
        try:
            await asyncio.gather(*tasks)
        except asyncio.CancelledError:
            logger.info("Bot tasks cancelled.")
        finally:
            _flush_tick_archive()
            self._notification_stop.set()
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self.notifications.close()

    def restore_model_state(self) -> None:
        try:
            response = self.db_client.table("model_state").select("state").eq("id", MODEL_STATE_ID).execute()
            if not response.data:
                return
            saved = response.data[0]["state"].get("horizons", {})
            for tracker in self.trackers:
                if tracker.name in saved:
                    try:
                        tracker.model.load_dict(saved[tracker.name])
                    except Exception as exc:
                        logger.warning("Skipping saved model %s: %s", tracker.name, exc)
            for b in response.data[0]["state"].get("ens_shadow", [])[-60:]:
                self.ens_shadow.append(bool(b))
            for b in response.data[0]["state"].get("ens_hits", [])[-500:]:
                self.ens_hits.append(bool(b))
            logger.info("Model state restored (shadow=%d).", len(self.ens_shadow))
        except Exception as exc:
            logger.error("Error restoring model state: %s", _safe_err(exc))

    def model_state_snapshot(self) -> dict:
        return {"version": 3, "features": FEATURE_NAMES, "horizons": {t.name: t.model.to_dict() for t in self.trackers}, "ens_shadow": [bool(x) for x in self.ens_shadow], "ens_hits": [bool(x) for x in self.ens_hits]}

    def save_model_state(self, state: Optional[dict] = None) -> None:
        try:
            self.db_client.table("model_state").upsert(
                {
                    "id": MODEL_STATE_ID,
                    "state": state or self.model_state_snapshot(),
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                },
                on_conflict="id",
            ).execute()
            logger.info("Model state saved.")
        except Exception as exc:
            logger.error("Error saving model state: %s", _safe_err(exc))

    async def flush_samples(self) -> None:
        batch = self.sample_buffer[:500]
        if not batch:
            return
        try:
            await db(lambda: self.db_client.table("learning_samples").insert(batch).execute())
            del self.sample_buffer[: len(batch)]
        except Exception as exc:
            logger.error("Error flushing samples: %s", _safe_err(exc))
        pbuf = getattr(self, "_pred_log_buffer", [])
        pbatch = pbuf[:300]
        if pbatch:
            try:
                await db(lambda: self.db_client.table("prediction_logs").insert(pbatch).execute())
                del pbuf[: len(pbatch)]
            except Exception as exc:
                now_m = time.monotonic()
                if now_m - getattr(self, "_pred_flush_warn_at", -1e9) >= 600:
                    self._pred_flush_warn_at = now_m
                    logger.warning(
                        "prediction_logs insert failing (%s buffered rows, cap %s; rows past the cap are dropped from "
                        "Supabase but still saved in predictions/*.csv.gz): %s",
                        len(pbuf), PRED_LOG_BUFFER_MAX, _safe_err(exc))

    def restore_learning_history(self) -> None:
        try:
            response = (
                self.db_client.table("paper_trades")
                .select("asset_pair,pytorch_output,status,executed_at")
                .eq("asset_pair", "EO Broker Live Chart")
                .in_("status", ["WIN", "LOSS"])
                .gte("executed_at", LEARNING_HISTORY_START_AT.isoformat())
                .order("executed_at", desc=True)
                .limit(LEARNING_HISTORY_LIMIT)
                .execute()
            )
            for trade in reversed(response.data or []):
                self.jarvis._record_outcome(float(trade["pytorch_output"]), trade["status"] == "WIN")
            logger.info("Restored %s historical paper trades.", len(response.data or []))
        except Exception as exc:
            logger.error("Error restoring learning history: %s", _safe_err(exc))

    async def monitor_phase(self) -> None:
        while self.is_running:
            if not self.trading_unlocked and datetime.now() >= self.unlock_time:
                self.trading_unlocked = True
                await broadcast_telegram(
                    "🚀 <b>Scraping Engine Live</b>\nSignals will be calculated once live prices arrive.",
                    self.db_client, {TELEGRAM_CHAT_ID} if TELEGRAM_CHAT_ID else set(), broadcast_all=False,
                )
                logger.info("Trading unlocked – observation period complete.")
            await asyncio.sleep(0.5)

    async def _send_owner_stats(self, cid: str) -> None:
        now = datetime.now(timezone.utc)
        ds = now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        res = await db(lambda: self.db_client.table('paper_trades').select('status,executed_at').in_('status', ('WIN', 'LOSS')).limit(10000).execute())
        rows = res.data or ()
        payout = float(globals().get('PAYOUT', 0.85))
        aw = sum(1 for r in rows if r.get('status') == 'WIN')
        al = sum(1 for r in rows if r.get('status') == 'LOSS')
        atot = aw + al
        apnl = aw * payout - al
        at_txt = f'{aw}W / {al}L ({100*aw/atot:.1f}% | {apnl:+.2f}u)' if atot else '0 trades yet'
        trows = [r for r in rows if (r.get('executed_at') or '') >= ds]
        w = sum(1 for r in trows if r.get('status') == 'WIN')
        l = sum(1 for r in trows if r.get('status') == 'LOSS')
        tot = w + l
        pnl = w * payout - l
        td_txt = f'{w}W / {l}L ({100*w/tot:.1f}% | {pnl:+.2f}u)' if tot else '0 trades yet'
        sh, ht = list(self.ens_shadow), list(self.ens_hits)
        w15 = self.feed.get_window(900)
        f15 = self.jarvis.extract_features(w15) if w15 else None
        t15 = f'{next(iter(f15)):+.2f}' if f15 else 'warming up'
        st = f'{sum(sh)}/{len(sh)} ({100*sum(sh)/len(sh):.1f}%)' if sh else 'none yet'
        ht_s = f'{sum(ht)}/{len(ht)} ({100*sum(ht)/len(ht):.1f}%)' if ht else 'none yet'
        fd = 'Live' if self.feed.has_fresh_price() else 'Stale'
        hr = 'PAUSED' if getattr(self, '_manual_paused', False) else ('OPEN' if now.hour in {8, 9, 21, 22} else 'MUTED')
        tm = now.strftime('%H:%M')
        rep = (
            f'📊 <b>EO 5m AI Stats</b>\n'
            f'• Feed: {fd}\n'
            f'• UTC: {tm} ({hr})\n'
            f'• Today: <b>{td_txt}</b>\n'
            f'• All-Time: <b>{at_txt}</b>\n'
            f'• Gate: <code>{self._ens_gate_status()}</code>\n'
            f'• 5m Signal-Grade: {st}\n'
            f'• 5m All Shadow: {ht_s}\n'
            f'• 15m Slope: <code>{t15}</code>'
        )
        await broadcast_telegram(rep, self.db_client, {cid}, broadcast_all=False)

    async def telegram_listener_loop(self) -> None:
        offset = 0
        url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/getUpdates"
        try:
            async with httpx.AsyncClient(timeout=15) as c_init:
                cmds = [
                    {"command": "start", "description": "Subscribe to paper-trading signals"},
                    {"command": "stop", "description": "Unsubscribe from signals"},
                    {"command": "stats", "description": "View live AI status, daily & all-time PnL"},
                    {"command": "pause", "description": "Manually pause all live signals"},
                    {"command": "resume", "description": "Resume signals and clear cooldowns"},
                ]
                await c_init.post(f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/setMyCommands", json={"commands": cmds})
        except Exception as exc:
            logger.warning("Failed to register Telegram menu: %s", _safe_err(exc))
        while self.is_running:
            try:
                async with httpx.AsyncClient(timeout=45) as client:
                    response = await client.get(url, params={"offset": offset, "timeout": 20})
                    data = response.json()
                    for update in (data.get("result") or []) if data.get("ok") else []:
                        offset = update["update_id"] + 1
                        message = update.get("message")
                        if not message:
                            continue
                        text = message.get("text", "")
                        chat_id = str(message["chat"]["id"])
                        command = text.split(maxsplit=1)[0].split("@", 1)[0].lower() if text else ""
                        if command == "/start":
                            self.subscribers.add(chat_id)
                            name = message["chat"].get("first_name", "Trader")
                            self.notifications.opt_in(chat_id, name)
                            try:
                                await db(lambda: self.db_client.table("bot_users").upsert(
                                    {"chat_id": chat_id, "username": name}, on_conflict="chat_id").execute())
                                await broadcast_telegram("✅ Subscribed to EO Broker signals. Send /stop to unsubscribe.",
                                                         self.db_client, {chat_id}, broadcast_all=False)
                            except Exception as exc:
                                logger.error("Error registering subscriber: %s", _safe_err(exc))
                        elif command in ("/stop", "/end"):
                            self.subscribers.discard(chat_id)
                            self.notifications.opt_out(chat_id)
                            try:
                                await db(lambda: self.db_client.table("bot_users").delete().eq("chat_id", chat_id).execute())
                            except Exception as exc:
                                logger.error("Error removing subscriber: %s", _safe_err(exc))
                        elif command == "/stats" and chat_id == TELEGRAM_CHAT_ID:
                            await self._send_owner_stats(chat_id)
                        elif command == "/pause" and chat_id == TELEGRAM_CHAT_ID:
                            self._manual_paused = True
                            await broadcast_telegram("⏸️ <b>Signals PAUSED</b> manually. Send /resume to re-enable.", self.db_client, {chat_id}, broadcast_all=False)
                        elif command == "/resume" and chat_id == TELEGRAM_CHAT_ID:
                            self._manual_paused = False
                            self._loss_pause_until = 0.0
                            self._vol_pause_until = 0.0
                            await broadcast_telegram("▶️ <b>Signals RESUMED</b>.", self.db_client, {chat_id}, broadcast_all=False)
            except Exception as exc:
                logger.warning("Telegram listener error: %s", _safe_err(exc))
                await asyncio.sleep(5)
            await asyncio.sleep(2)

    async def notification_sync_loop(self) -> None:
        """Consume existing shadow journals away from execution and market loops."""
        adaptive = os.getenv("EO_ADAPTIVE_SESSION_DB", "")
        evidence = os.getenv("EO_INTEGRATED_EVIDENCE_DB", "")
        while self.is_running:
            if adaptive:
                self.notifications.consume_adaptive(adaptive)
            else:
                self.notifications.set_source('adaptive','unavailable','EO_ADAPTIVE_SESSION_DB is not configured')
            if evidence:
                self.notifications.reconcile_evidence(evidence)
            else:
                self.notifications.set_source('evidence','unavailable','EO_INTEGRATED_EVIDENCE_DB is not configured')
            await asyncio.sleep(2)

    async def notification_delivery_loop(self) -> None:
        """Adaptive notifications stay shadow-only during this validation pass."""
        await notification_worker(self.notifications, TELEGRAM_BOT_TOKEN, enabled=False,
                                  stop_event=self._notification_stop)

    async def log_trade(self, direction: str, price: float, score: float,
                        asset_pair: str = "EO Broker Live Chart") -> bool:
        try:
            await db(lambda: self.db_client.table("paper_trades").insert({
                "asset_pair": asset_pair,
                "direction": direction,
                "entry_price": round(price, 6),
                "pytorch_output": round(score, 4),
                "status": "PENDING",
                # our own clock, so resolution uses the same timebase as price history
                "executed_at": datetime.now(timezone.utc).isoformat(),
            }).execute())
            return True
        except Exception as exc:
            logger.error("DB insertion fault: %s", _safe_err(exc))
            return False

    async def _check_filters(self, dec: int, feat) -> tuple:
        if getattr(self, '_manual_paused', False):
            return 0, 'manually paused via /pause'
        if time.monotonic() < getattr(self, '_loss_pause_until', 0.0):
            return 0, '3-loss streak cooldown'
        vol = tuple(feat).__getitem__(6)
        if vol > 3.0:
            self._vol_pause_until = time.monotonic() + 900
            return 0, f'volatility spike breaker (vol={vol:.2f})'
        if time.monotonic() < getattr(self, '_vol_pause_until', 0.0):
            return 0, 'volatility spike cooldown'
        w15 = self.feed.get_window(900)
        f15 = self.jarvis.extract_features(w15) if w15 else None
        if f15 is not None:
            s15 = next(iter(f15))
            if (dec == 1 and s15 < -0.15) or (dec == -1 and s15 > 0.15):
                return 0, f'15m trend conflict (slope={s15:+.2f})'
        now = datetime.now(timezone.utc)
        ds = now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        res = await db(lambda: self.db_client.table('paper_trades').select('status').gte('executed_at', ds).in_('status', ('WIN', 'LOSS')).order('executed_at', desc=True).execute())
        rows = res.data or ()
        payout = float(globals().get('PAYOUT', 0.85))
        w = sum(1 for r in rows if r.get('status') == 'WIN')
        l = sum(1 for r in rows if r.get('status') == 'LOSS')
        if (w * payout - l) <= -3.0:
            return 0, f'daily stop-loss reached ({w * payout - l:+.2f}u)'
        if len(rows) >= 3 and all(r.get('status') == 'LOSS' for r in rows[:3]):
            if getattr(self, '_last_streak_key', None) != len(rows):
                self._last_streak_key = len(rows)
                self._loss_pause_until = time.monotonic() + 1800
                return 0, '3 consecutive losses - 30m cooldown'
        return dec, ''

    async def execution_loop(self) -> None:
        while self.is_running:
            try:
                if self.trading_unlocked and self.feed.has_fresh_price() and self.feed.has_full_price_window():
                    prices = self.feed.get_window(300) or self.feed.get_latest_prices(SEQUENCE_LENGTH)
                    features = self.jarvis.extract_features(prices)
                    gate_text = self.jarvis.gate_status()
                    model_source = "online_logistic"
                    probability = 0.5
                    prediction_edge = 0.0
                    reason = "model abstained"
                    if self.ensemble is not None and self.ensemble.is_ready and features is not None:
                        pred = self.ensemble.predict(features)
                        model_source = "lightgbm_mlp_ensemble"
                        gate_text = self._ens_gate_status()
                        decision = pred.direction
                        score = pred.edge
                        probability = pred.proba
                        prediction_edge = pred.edge
                        confidence = pred.confidence
                        if confidence not in ("Medium", "High"):
                            reason = "ensemble confidence below signal threshold"
                            decision = 0
                        elif not self._ens_gate_allows():
                            reason = "ensemble outcome gate blocked"
                            decision = 0
                        else:
                            decision, reason = await self._check_filters(decision, features)
                        expiration = TRADE_EXPIRATION_SECONDS
                    else:
                        decision, score, expiration, confidence = self.jarvis.evaluate_sequence(prices)
                        probability = score + 0.5
                        prediction_edge = score
                        if self.jarvis.model.n_updates < MIN_TRAIN_SAMPLES:
                            if features is not None:
                                probability = self.jarvis.model.predict_proba(features)
                                prediction_edge = probability - 0.5
                            reason = (
                                f"online learner warming up: "
                                f"{self.jarvis.model.n_updates}/{MIN_TRAIN_SAMPLES} outcomes"
                            )
                        elif confidence == "Low":
                            reason = "edge/confidence below signal threshold or outcome gate blocked"
                        else:
                            reason = ""
                    price = prices[-1]
                    since_last = (datetime.now() - self.last_signal_time).total_seconds()
                    eff_cd = max(SIGNAL_COOLDOWN_SECONDS, TRADE_EXPIRATION_SECONDS)
                    if decision and since_last < eff_cd:
                        reason = "active trade / signal cooldown"

                    self.last_ai_output = {
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                        "source": model_source,
                        "ready": (
                            self.ensemble.is_ready
                            if model_source == "lightgbm_mlp_ensemble" and self.ensemble is not None
                            else self.jarvis.model.n_updates >= MIN_TRAIN_SAMPLES
                        ),
                        "probability_up": round(probability, 6),
                        "edge": round(prediction_edge, 6),
                        "confidence": confidence,
                        "prediction_direction": (
                            "BUY" if prediction_edge > 0 else
                            ("SELL" if prediction_edge < 0 else None)
                        ),
                        "signal_candidate": bool(decision and confidence != "Low"
                                                 and since_last >= eff_cd),
                        "reason": reason,
                    }
                    now_monotonic = time.monotonic()
                    if now_monotonic - self.last_ai_status_log_at >= 60:
                        logger.info(
                            "AI output: source=%s probability_up=%.4f edge=%+.4f "
                            "confidence=%s signal_candidate=%s reason=%s",
                            model_source, probability, prediction_edge, confidence,
                            self.last_ai_output["signal_candidate"], reason or "eligible",
                        )
                        self.last_ai_status_log_at = now_monotonic

                    if SIGNAL_TEST_MODE and score != 0 and \
                            (datetime.now() - self.last_test_time).total_seconds() >= TEST_INTERVAL_SECONDS:
                        self.last_test_time = datetime.now()
                        direction = "BUY" if score > 0 else "SELL"
                        if await self.log_trade(direction, price, score, asset_pair="EO Broker TEST"):
                            opted_in = set(self.notifications.opted_in())
                            if opted_in:
                                await broadcast_telegram(
                                    format_signal(direction, price, score, TRADE_EXPIRATION_SECONDS, test=True),
                                    self.db_client, opted_in, broadcast_all=False)

                    if decision != 0 and confidence != "Low" and since_last >= eff_cd:
                        direction = "BUY" if decision == 1 else "SELL"
                        self.last_signal_time = datetime.now()  # set first: no double-fire on DB retry
                        if not await self.log_trade(direction, price, score):
                            await asyncio.sleep(1)
                            continue
                        msg = format_signal(direction, price, score, expiration,
                                            confidence=confidence, gate=gate_text)
                        opted_in = set(self.notifications.opted_in())
                        if opted_in:
                            await broadcast_telegram(msg, self.db_client, opted_in, broadcast_all=False)
            except Exception as exc:
                logger.error("Execution loop error: %s", exc)
            await asyncio.sleep(1)

    async def learning_loop(self) -> None:
        last_sample_at: Optional[datetime] = None
        while self.is_running:
            try:
                now = datetime.now(timezone.utc)
                if self.feed.has_fresh_price() and self.feed.has_full_price_window():
                    price = self.feed.get_current_price()
                    if price is None:
                        await asyncio.sleep(1)
                        continue

                    if last_sample_at is None or (now - last_sample_at).total_seconds() >= LEARNING_SAMPLE_SECONDS:
                        last_sample_at = now
                        for tracker in self.trackers:
                            window = (
                                self.feed.get_latest_prices(SEQUENCE_LENGTH)
                                if tracker.window_seconds is None
                                else self.feed.get_window(tracker.window_seconds)
                            )
                            if not window:
                                continue
                            features = self.jarvis.extract_features(window)
                            if features is not None:
                                tracker.add_sample(now, features, price)
                                if tracker.window_seconds is None:
                                    self._ens_add_sample(now, features, price)

                    for tracker in self.trackers:
                        self.sample_buffer.extend(tracker.resolve(now, price))
                    self._ens_resolve(now, price)

                    if len(self.sample_buffer) > SAMPLE_BUFFER_MAX:
                        self.sample_buffer = self.sample_buffer[-SAMPLE_BUFFER_MAX:]
            except Exception as exc:
                logger.error("Learning loop error: %s", exc)
            await asyncio.sleep(1)

    async def resolve_trades(self) -> None:
        """Resolve each trade at the price nearest executed_at + expiry (not 'whenever we poll')."""
        fails = 0
        while self.is_running:
            try:
                response = await db(lambda: self.db_client.table("paper_trades").select("*").eq("status", "PENDING").execute())
                fails = 0
                now_ts = datetime.now(timezone.utc).timestamp()
                for trade in response.data or []:
                    executed_at_str = trade.get("executed_at")
                    if not executed_at_str:
                        continue
                    executed_ts = datetime.fromisoformat(executed_at_str.replace("Z", "+00:00")).timestamp()
                    due_ts = executed_ts + TRADE_EXPIRATION_SECONDS
                    newest = self.feed.newest_ts()
                    if now_ts < due_ts or newest is None or newest < due_ts - 1:
                        continue

                    exit_price = self.feed.price_at(due_ts)
                    trade_id = trade["id"]
                    if exit_price is None:
                        if now_ts - due_ts > VOID_AFTER_SECONDS:
                            await db(lambda: self.db_client.table("paper_trades").update({"status": "VOID"})
                                     .eq("id", trade_id).eq("status", "PENDING").execute())
                            logger.warning("Trade %s voided (no price at expiry).", trade_id)
                        continue

                    direction = trade["direction"]
                    entry = float(trade["entry_price"])
                    score = float(trade.get("pytorch_output") or 0)
                    was_win = (direction == "BUY" and exit_price > entry) or (direction == "SELL" and exit_price < entry)
                    result = "TIE" if round(exit_price, 5) == round(entry, 5) else ("WIN" if was_win else "LOSS")

                    upd = await db(lambda: self.db_client.table("paper_trades").update(
                        {"status": result, "exit_price": round(exit_price, 6)}
                    ).eq("id", trade_id).eq("status", "PENDING").execute())
                    if not upd.data:
                        continue  # another instance resolved it first

                    if result != "TIE" and trade.get("asset_pair") == "EO Broker Live Chart":
                        self.jarvis.learn_from_outcome(score, was_win)
                    logger.info("Resolved trade %s → %s (entry=%.5f exit=%.5f)", trade_id, result, entry, exit_price)
                    if TELEGRAM_CHAT_ID and trade.get("asset_pair") == "EO Broker Live Chart":
                        payout = float(globals().get("PAYOUT", 0.85))
                        icon = "✅" if result == "WIN" else ("❌" if result == "LOSS" else "➖")
                        u = f"+{payout:.2f}u" if result == "WIN" else ("-1.00u" if result == "LOSS" else "0.00u")
                        await broadcast_telegram(f"{icon} <b>5m {direction} Result: {result}</b> ({u})\n• Entry: <code>{entry:.5f}</code> → Exit: <code>{exit_price:.5f}</code>", self.db_client, {TELEGRAM_CHAT_ID})
            except Exception as exc:
                fails += 1
                if fails <= 2 or fails % 20 == 0:
                    logger.error("Resolution loop error (x%s): %s", fails, _safe_err(exc))
            await asyncio.sleep(min(60.0, RESOLUTION_POLL_INTERVAL * (1 + fails)))

    async def _maybe_send_digest(self, now: datetime) -> None:
        d = now.date().isoformat()
        if not (now.hour == 23 and now.minute >= 5 and getattr(self, '_last_digest_date', None) != d and TELEGRAM_CHAT_ID):
            return
        self._last_digest_date = d
        ds = now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        res = await db(lambda: self.db_client.table('paper_trades').select('status').gte('executed_at', ds).in_('status', ('WIN', 'LOSS')).execute())
        rows = res.data or ()
        w = sum(1 for r in rows if r.get('status') == 'WIN')
        l = sum(1 for r in rows if r.get('status') == 'LOSS')
        tot = w + l
        wr = f'{100*w/tot:.1f}%' if tot else 'n/a'
        msg = (
            f'📈 <b>Daily 5m Digest ({d})</b>\n'
            f'• Trades: {tot} ({w}W / {l}L)\n'
            f'• Win Rate: <b>{wr}</b>\n'
            f'• Shadow: {sum(self.ens_shadow)}/{len(self.ens_shadow)}'
        )
        await broadcast_telegram(msg, self.db_client, {TELEGRAM_CHAT_ID})

    async def periodic_maintenance(self) -> None:
        while self.is_running:
            try:
                await self.flush_samples()
                if time.monotonic() - getattr(self, "_last_db_prune_at", 0.0) >= 86400:
                    self._last_db_prune_at = time.monotonic()
                    cutoff = (datetime.now(timezone.utc) - timedelta(days=14)).isoformat()
                    try:
                        await db(lambda: self.db_client.table("learning_samples").delete().lt("created_at", cutoff).execute())
                        logger.info("Pruned learning_samples older than 14 days.")
                    except Exception as exc:
                        logger.warning("learning_samples prune failed: %s", _safe_err(exc))
                    pcutoff = (datetime.now(timezone.utc) - timedelta(days=PRED_LOG_RETENTION_DAYS)).isoformat()
                    try:
                        await db(lambda: self.db_client.table("prediction_logs").delete().lt("predicted_at", pcutoff).execute())
                        logger.info("Pruned prediction_logs older than %s days.", PRED_LOG_RETENTION_DAYS)
                    except Exception as exc:
                        logger.warning("prediction_logs prune failed: %s", _safe_err(exc))
                now = datetime.now(timezone.utc)
                await self._maybe_send_digest(now)
                if (now - self.last_model_save).total_seconds() >= MODEL_SAVE_SECONDS:
                    snapshot = self.model_state_snapshot()
                    await db(lambda: self.save_model_state(snapshot))
                    await self.maybe_retrain_ensemble()
                    self.last_model_save = now
                    for t in self.trackers:
                        logger.info(t.summary())
                    if self.ensemble is not None:
                        h, sh = list(self.ens_hits), list(self.ens_shadow)
                        logger.info("%s | all predictions: %s | signal-grade: %s",
                                    self.ensemble.status(),
                                    f"{100 * sum(h) / len(h):.1f}% (n={len(h)})" if h else "n/a",
                                    f"{100 * sum(sh) / len(sh):.1f}% (n={len(sh)})" if sh else "n/a")
            except Exception as exc:
                logger.error("Maintenance error: %s", exc)
            await asyncio.sleep(SAMPLE_FLUSH_SECONDS)

    async def stop(self) -> None:
        logger.info("Shutting down bot...")
        self.is_running = False
        await db(self.save_model_state)
        await self.flush_samples()
        await self.feed.stop()
        logger.info("Bot stopped cleanly.")


# ---------------------------------------------------------------------------
# FastAPI application
# ---------------------------------------------------------------------------
@asynccontextmanager
async def lifespan(app: FastAPI):
    bot = EOLivePredictorBot()
    app.state.bot = bot
    task = asyncio.create_task(bot.start())

    def _log_failure(t: asyncio.Task) -> None:
        if not t.cancelled() and t.exception():
            logger.error("Bot crashed: %r", t.exception())

    task.add_done_callback(_log_failure)
    try:
        yield
    finally:
        await bot.stop()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


app = FastAPI(title="EO Broker Signal Engine", lifespan=lifespan)


@app.api_route("/", methods=["GET", "HEAD"])
async def health():
    bot: Optional[EOLivePredictorBot] = getattr(app.state, "bot", None)
    info = {"status": "Bot is alive and running", "timestamp": datetime.now(timezone.utc).isoformat()}
    if bot:
        info.update({
            "fresh_price": bot.feed.has_fresh_price(),
            "model_updates_5m": bot.jarvis.model.n_updates,
            "gate": bot.jarvis.gate_status(),
            "ensemble_enabled": bot.ensemble is not None,
            "ensemble_status": bot.ensemble.status() if bot.ensemble is not None else "disabled",
            "ensemble_training_samples": bot.ensemble_sample_count,
            "ensemble_signal_grade_record": (
                f"{sum(bot.ens_shadow)}/{len(bot.ens_shadow)}" if bot.ens_shadow else "none yet"),
            "ensemble_all_predictions_record": (
                f"{sum(bot.ens_hits)}/{len(bot.ens_hits)}" if bot.ens_hits else "none yet"),
            "last_ai_output": bot.last_ai_output,
        })
    return info


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("broker:app", host="0.0.0.0", port=8000, log_level="info", reload=False)
