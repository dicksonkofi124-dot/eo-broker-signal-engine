"""Loopback-only research website. Run with a separate Uvicorn service."""
import asyncio
import json
import os
import re
import sqlite3
from dashboard_journal import recent
from dashboard_health import snapshot
from pathlib import Path
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

def access_policy(host):
    hosts=["localhost","127.0.0.1"]
    origins=["http://localhost:8765","http://127.0.0.1:8765"]
    sockets=["ws://localhost:8765","ws://127.0.0.1:8765"]
    if host:
        if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.ts\.net",host):
            raise ValueError("EO_DASHBOARD_HTTPS_HOST must be an exact Tailscale hostname")
        hosts.append(host)
        origins.append("https://"+host)
        sockets.append("wss://"+host)
    return hosts, origins, sockets

HOSTS, ORIGINS, SOCKETS=access_policy(os.environ.get("EO_DASHBOARD_HTTPS_HOST",""))
app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
app.add_middleware(TrustedHostMiddleware,allowed_hosts=HOSTS)
ROOT=Path(os.environ.get("EO_RESEARCH_ROOT","/home/ubuntu/eo-v3-research"))
STATIC=Path(__file__).resolve().parent/"web_dashboard"

@app.get("/")
async def index():
    return FileResponse(STATIC/"index.html",headers={"Cache-Control":"no-store","Content-Security-Policy":"default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self' "+" ".join(SOCKETS)+"; frame-ancestors 'none'; base-uri 'none'","X-Content-Type-Options":"nosniff"})

@app.get("/app.js")
async def js():
    return FileResponse(STATIC/"app.js",media_type="application/javascript")

@app.get("/style.css")
async def css():
    return FileResponse(STATIC/"style.css",media_type="text/css")

@app.websocket("/ws")
async def stream(ws: WebSocket):
    if ws.headers.get("origin") not in ORIGINS:
        await ws.close(code=1008)
        return
    await ws.accept()
    last=None
    previous_rows=None
    try:
        while True:
            try:
                raw=await asyncio.to_thread((ROOT/"dashboard/latest.json").read_text)
                if len(raw)>1_000_000: raise ValueError("Report too large")
                data=json.loads(raw)
                stamp=data["generated_at"]
                if stamp!=last:
                    await asyncio.wait_for(ws.send_json({"type":"report","data":data}),5)
                    last=stamp
                else:
                    await asyncio.wait_for(ws.send_json({"type":"heartbeat"}),5)
            except (OSError,ValueError,KeyError):
                await asyncio.wait_for(ws.send_json({"type":"unavailable"}),5)
            try:
                rows=await asyncio.to_thread(recent,ROOT/"shadow.sqlite3")
                if rows!=previous_rows:
                    await asyncio.wait_for(ws.send_json({"type":"journal","data":rows}),5)
                    previous_rows=rows
            except (OSError,sqlite3.Error,ValueError):
                previous_rows=None
                await asyncio.wait_for(ws.send_json({"type":"journal_unavailable"}),5)
            try:
                health=await asyncio.to_thread(snapshot)
                await asyncio.wait_for(ws.send_json({"type":"health","data":health}),5)
            except (OSError,ValueError,KeyError):
                await asyncio.wait_for(ws.send_json({"type":"health_unavailable"}),5)
            await asyncio.sleep(5)
    except (WebSocketDisconnect,RuntimeError,TimeoutError):
        return
