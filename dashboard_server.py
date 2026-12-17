"""Loopback-only research website. Run with a separate Uvicorn service."""
import asyncio
import json
import os
import re
from urllib.parse import parse_qs
from dashboard_auth import Auth
import sqlite3
from dashboard_journal import recent
from dashboard_health import snapshot
from dashboard_notifications import snapshot as notification_snapshot
from pathlib import Path
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, PlainTextResponse, JSONResponse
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
NOTIFICATION_DB=Path(os.environ.get("EO_NOTIFICATION_STATE_DIR",str(Path.home()/".local/state/eo-broker-notifications")))/"notifications.sqlite3"
STATIC=Path(__file__).resolve().parent/"web_dashboard"

AUTH_MODE=os.environ.get("EO_DASHBOARD_AUTH","")
if AUTH_MODE not in ("","required"): raise ValueError("Invalid authentication mode")
AUTH=Auth(Path(os.environ["CREDENTIALS_DIRECTORY"])/"dashboard-password") if AUTH_MODE=="required" else None
COOKIE="__Host-eo-session"
LOGIN_HEADERS={"Cache-Control":"no-store","Content-Security-Policy":"default-src 'none'; style-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'","X-Content-Type-Options":"nosniff","Referrer-Policy":"same-origin"}
def authorized(request):
    return AUTH is None or AUTH.valid(request.cookies.get(COOKIE))
def login_page(error=False):
    return HTMLResponse("""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>EO Terminal | Sign in</title><link rel="stylesheet" href="/login.css"><main><p class="brand">EO TERMINAL</p><h1>Welcome back</h1><p>Private research intelligence</p>"""+("<p role='alert'>Sign-in failed or temporarily rate limited.</p>" if error else "")+"""<form method="post" action="/login"><label for="password">Access password</label><input id="password" name="password" type="password" autocomplete="current-password" required maxlength="256"><button>Sign in</button></form><small>Authorized access only · Shadow research</small></main></html>""",status_code=401 if error else 200,headers=LOGIN_HEADERS)

@app.get("/login.css")
async def login_css():
    return FileResponse(STATIC/"login.css",media_type="text/css")

@app.get("/login")
async def login_get():
    return login_page() if AUTH else RedirectResponse("/",303)

@app.post("/login")
async def login_post(request:Request):
    if AUTH is None: return PlainTextResponse("Unavailable",404)
    if request.headers.get("origin") not in ORIGINS or not request.headers.get("origin","").startswith("https://"):
        return PlainTextResponse("Forbidden",403)
    if request.headers.get("content-type","").split(";")[0]!="application/x-www-form-urlencoded":
        return PlainTextResponse("Unsupported",415)
    body=bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body)>4096: return PlainTextResponse("Too large",413)
    try:
        password=parse_qs(body.decode("utf-8"),max_num_fields=4).get("password",[""])[0]
    except (UnicodeError,ValueError): return login_page(True)
    token=AUTH.login(password)
    if not token: return login_page(True)
    response=RedirectResponse("/",303,headers={"Cache-Control":"no-store"})
    response.set_cookie(COOKIE,token,max_age=28800,secure=True,httponly=True,samesite="strict",path="/")
    return response

@app.get("/session")
async def session(request:Request):
    return JSONResponse({"authenticated":authorized(request),"required":AUTH is not None},headers={"Cache-Control":"no-store"})

@app.post("/logout")
async def logout(request:Request):
    if request.headers.get("origin") not in ORIGINS: return PlainTextResponse("Forbidden",403)
    if AUTH: AUTH.revoke(request.cookies.get(COOKIE))
    response=RedirectResponse("/login",303,headers={"Cache-Control":"no-store"})
    response.delete_cookie(COOKIE,path="/",secure=True,httponly=True,samesite="strict")
    return response

@app.get("/")
async def index(request:Request):
    if not authorized(request): return RedirectResponse('/login',303,headers={'Cache-Control':'no-store'})
    return FileResponse(STATIC/"index.html",headers={"Cache-Control":"no-store","Content-Security-Policy":"default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self' "+" ".join(SOCKETS)+"; frame-ancestors 'none'; base-uri 'none'","X-Content-Type-Options":"nosniff"})

@app.get("/app.js")
async def js():
    return FileResponse(STATIC/"app.js",media_type="application/javascript")

@app.get("/style.css")
async def css():
    return FileResponse(STATIC/"style.css",media_type="text/css")

@app.websocket("/ws")
async def stream(ws: WebSocket):
    if ws.headers.get("origin") not in ORIGINS or not authorized(ws):
        await ws.close(code=1008)
        return
    await ws.accept()
    last=None
    previous_rows=None
    previous_notifications=None
    try:
        while True:
            if not authorized(ws):
                await ws.close(code=1008)
                return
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
            except (OSError,sqlite3.Error,ValueError,RuntimeError):
                previous_rows=None
                await asyncio.wait_for(ws.send_json({"type":"journal_unavailable"}),5)
            try:
                notifications=await asyncio.to_thread(notification_snapshot,NOTIFICATION_DB)
                if notifications!=previous_notifications:
                    await asyncio.wait_for(ws.send_json({"type":"notifications","data":notifications}),5)
                    previous_notifications=notifications
            except (OSError,sqlite3.Error,ValueError,RuntimeError):
                previous_notifications=None
                await asyncio.wait_for(ws.send_json({"type":"notifications_unavailable"}),5)
            try:
                health=await asyncio.to_thread(snapshot)
                await asyncio.wait_for(ws.send_json({"type":"health","data":health}),5)
            except (OSError,ValueError,KeyError):
                await asyncio.wait_for(ws.send_json({"type":"health_unavailable"}),5)
            await asyncio.sleep(5)
    except (WebSocketDisconnect,RuntimeError,TimeoutError):
        return
