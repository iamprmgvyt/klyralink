# -*- coding: utf-8 -*-
"""KlyraLink Lavalink v4 Compatible REST & WebSocket Server."""
import asyncio
import hmac
import logging
import platform
import secrets
import time
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional

import psutil
from fastapi import FastAPI, Header, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse, Response

try:
    from klyralink import config
    from klyralink.sources import load_tracks
    from klyralink.track_codec import decode_track
    from klyralink.voice_engine import KlyraLinkPlayer
except ImportError:
    import config
    from sources import load_tracks
    from track_codec import decode_track
    from voice_engine import KlyraLinkPlayer

log = logging.getLogger("klyralink.server.io.SocketServer")
rest_log = logging.getLogger("klyralink.server.rest.TrackLoader")
player_log = logging.getLogger("klyralink.server.player.AudioPlayer")

@asynccontextmanager
async def _lifespan(_app: FastAPI):
    yield
    log.info("Shutting down KlyraLink cleanly (closing active sessions and players)...")
    for sess in list(_SESSIONS.values()):
        for p in list(sess.players.values()):
            try:
                await asyncio.wait_for(p.destroy(), timeout=1.0)
            except Exception:
                pass
        if sess.ws is not None:
            try:
                await asyncio.wait_for(sess.ws.close(code=1001, reason="Server shutting down"), timeout=1.0)
            except Exception:
                pass
    _SESSIONS.clear()


app = FastAPI(
    title="KlyraLink — Python Lavalink Alternative",
    version="1.0.1",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=_lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)
_START_TIME = time.time()
_AUTH_FAILURES: Dict[str, int] = {}
_AUTH_LOCKOUTS: Dict[str, float] = {}


@app.middleware("http")
async def _security_headers_middleware(request: Request, call_next):
    ip = _client_ip(request)
    now = time.monotonic()
    if now < _AUTH_LOCKOUTS.get(ip, 0.0):
        return Response(
            status_code=429,
            content="",
            headers={
                "Connection": "close",
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
                "Cache-Control": "no-store",
            },
        )
    auth = request.headers.get("authorization", "")
    if request.url.path != "/version" and config.PASSWORD and not hmac.compare_digest(auth, config.PASSWORD):
        fails = _AUTH_FAILURES.get(ip, 0) + 1
        _AUTH_FAILURES[ip] = fails
        if fails >= config.AUTH_MAX_FAILURES:
            _AUTH_LOCKOUTS[ip] = now + config.AUTH_LOCKOUT_S
            _AUTH_FAILURES[ip] = 0
            log.warning(f"Authorization lockout triggered for {ip} ({config.AUTH_LOCKOUT_S}s)")
        else:
            log.warning(f"Rejected unauthorized request {request.method} {request.url.path} from {ip}")
        return Response(
            status_code=401,
            content="",
            headers={
                "Connection": "close",
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
                "Cache-Control": "no-store",
            },
        )
    _AUTH_FAILURES.pop(ip, None)

    resp = await call_next(request)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Cache-Control"] = "no-store"
    if resp.status_code in (401, 403, 429):
        resp.headers["Connection"] = "close"
    return resp


class SessionState:
    def __init__(self, session_id: str, user_id: str, client_name: str):
        self.session_id = session_id
        self.user_id = user_id
        self.client_name = client_name
        self.resuming = False
        self.timeout = 60
        self.ws: Optional[WebSocket] = None
        self.players: Dict[str, KlyraLinkPlayer] = {}

    async def emit(self, payload: Dict[str, Any]) -> None:
        if self.ws is None:
            return
        try:
            await self.ws.send_json(payload)
        except Exception:
            pass


_SESSIONS: Dict[str, SessionState] = {}


def _client_ip(request: Optional[Request]) -> str:
    if not request:
        return "unknown"
    xff = request.headers.get("x-forwarded-for") or request.headers.get("cf-connecting-ip")
    if xff:
        return xff.split(",")[0].strip() or "unknown"
    return request.client.host if request.client else "unknown"


def _check_auth(auth: str = Header(default=""), request: Optional[Request] = None) -> None:
    ip = _client_ip(request)
    now = time.monotonic()
    lock_until = _AUTH_LOCKOUTS.get(ip, 0.0)
    if now < lock_until:
        raise HTTPException(status_code=429, detail="Too many failed authorization attempts")
    if config.PASSWORD and not hmac.compare_digest(auth or "", config.PASSWORD):
        fails = _AUTH_FAILURES.get(ip, 0) + 1
        _AUTH_FAILURES[ip] = fails
        if fails >= config.AUTH_MAX_FAILURES:
            _AUTH_LOCKOUTS[ip] = now + config.AUTH_LOCKOUT_S
            _AUTH_FAILURES[ip] = 0
            log.warning(f"Authorization lockout triggered for {ip} ({config.AUTH_LOCKOUT_S}s)")
        else:
            log.warning(f"Rejected unauthorized REST request from {ip}")
        raise HTTPException(status_code=401, detail="Unauthorized")
    _AUTH_FAILURES.pop(ip, None)


def _stats_payload() -> Dict[str, Any]:
    proc = psutil.Process()
    mem = proc.memory_info()
    vm = psutil.virtual_memory()
    all_players = [p for s in _SESSIONS.values() for p in s.players.values()]
    playing = sum(1 for p in all_players if p.playing and not p.paused)
    return {
        "players": len(all_players),
        "playingPlayers": playing,
        "uptime": int((time.time() - _START_TIME) * 1000),
        "memory": {
            "free": int(vm.available),
            "used": int(mem.rss),
            "allocated": int(mem.vms),
            "reservable": int(vm.total),
        },
        "cpu": {
            "cores": psutil.cpu_count() or 1,
            "systemLoad": round(psutil.cpu_percent(interval=None) / 100.0, 4),
            "lavalinkLoad": round(proc.cpu_percent(interval=None) / 100.0, 4),
        },
        "frameStats": {"sent": 0, "nulled": 0, "deficit": 0},
    }


@app.get("/", response_class=PlainTextResponse)
async def root_index(request: Request, authorization: str = Header(default="")):
    ip = request.client.host if request.client else "unknown"
    now = time.monotonic()
    if now < _AUTH_LOCKOUTS.get(ip, 0.0):
        return Response(status_code=429, content="", headers={"Connection": "close"})
    if config.PASSWORD and not hmac.compare_digest(authorization or "", config.PASSWORD):
        fails = _AUTH_FAILURES.get(ip, 0) + 1
        _AUTH_FAILURES[ip] = fails
        if fails >= config.AUTH_MAX_FAILURES:
            _AUTH_LOCKOUTS[ip] = now + config.AUTH_LOCKOUT_S
            _AUTH_FAILURES[ip] = 0
            log.warning(f"Authorization lockout triggered for {ip} ({config.AUTH_LOCKOUT_S}s)")
        else:
            log.warning(f"Rejected unauthenticated root request from {ip}")
        return Response(status_code=401, content="", headers={"Connection": "close"})
    _AUTH_FAILURES.pop(ip, None)
    return PlainTextResponse("", status_code=200)


@app.get("/version", response_class=PlainTextResponse)
async def get_version():
    return "4.0.8"


@app.get("/v4/routeplanner/status")
async def get_routeplanner_status(request: Request, authorization: str = Header(default="")):
    _check_auth(authorization, request)
    return {"class": None, "details": None}


@app.post("/v4/routeplanner/free/address")
async def free_routeplanner_address(request: Request, authorization: str = Header(default="")):
    _check_auth(authorization, request)
    return JSONResponse(status_code=204, content=None)


@app.post("/v4/routeplanner/free/all")
async def free_routeplanner_all(request: Request, authorization: str = Header(default="")):
    _check_auth(authorization, request)
    return JSONResponse(status_code=204, content=None)


@app.get("/metrics", response_class=PlainTextResponse)
async def get_metrics(request: Request, authorization: str = Header(default="")):
    _check_auth(authorization, request)
    st = _stats_payload()
    return (
        f"lavalink_players_total {st['players']}\n"
        f"lavalink_players_playing {st['playingPlayers']}\n"
        f"lavalink_memory_used_bytes {st['memory']['used']}\n"
        f"lavalink_uptime_ms {st['uptime']}\n"
    )


@app.get("/v4/info")
async def get_info(request: Request, authorization: str = Header(default="")):
    _check_auth(authorization, request)
    active_sources = [k for k, v in config.ENABLED_SOURCES.items() if v]
    if "youtube" in active_sources:
        active_sources.append("youtubemusic")
    return {
        "version": {"semver": "4.0.8", "major": 4, "minor": 0, "patch": 8, "preRelease": None, "build": None},
        "klyralink": {
            "version": "1.0.1",
            "role": "Lavalink v4 Alternative",
            "repository": "https://github.com/iamprmgvyt/krylalink",
        },
        "buildTime": int(_START_TIME * 1000),
        "git": {"branch": "main", "commit": "klyralink", "commitTime": int(_START_TIME * 1000)},
        "jvm": f"Python {platform.python_version()}",
        "lavaplayer": "KlyraLink-Audio-1.0",
        "sourceManagers": active_sources,
        "filters": ["volume", "timescale", "equalizer", "karaoke", "tremolo", "vibrato", "rotation", "lowPass"],
        "plugins": [],
    }


@app.get("/v4/stats")
async def get_stats(request: Request, authorization: str = Header(default="")):
    _check_auth(authorization, request)
    return _stats_payload()


@app.get("/v4/loadtracks")
async def api_load_tracks(
    request: Request,
    identifier: str = Query(...),
    proxy: Optional[str] = Query(default=None),
    authorization: str = Header(default=""),
):
    _check_auth(authorization, request)
    res = await load_tracks(identifier, proxy=proxy)
    lt = res.get("loadType", "empty")
    rest_log.info(f"GET /v4/loadtracks identifier='{identifier[:80]}' -> loadType={lt}")
    return res


@app.get("/v4/resolve-stream")
async def api_resolve_stream(
    request: Request,
    identifier: str = Query(...),
    proxy: Optional[str] = Query(default=None),
    authorization: str = Header(default=""),
):
    _check_auth(authorization, request)
    from sources import resolve_playable_stream
    raw = (identifier or "").strip()
    lower = raw.lower()
    if lower.startswith(("ytsearch:", "ytsearch1:", "ytmsearch:", "scsearch:", "scsearch1:")):
        prefix, q = raw.split(":", 1)
        src = "soundcloud" if prefix.lower().startswith("sc") else "youtube"
        info = {"sourceName": src, "title": q.strip(), "author": "", "uri": f"{prefix}:{q.strip()}" if src == "soundcloud" else ""}
        resolved = await resolve_playable_stream(info, proxy=proxy)
        return {"title": q.strip(), "author": "", "uri": "", **resolved}

    res = await load_tracks(identifier, proxy=proxy)
    lt = res.get("loadType", "empty")
    track_obj = None
    if lt == "track":
        track_obj = res.get("data")
    elif lt in ("search", "playlist"):
        items = res.get("data") if isinstance(res.get("data"), list) else res.get("data", {}).get("tracks", [])
        if items:
            track_obj = items[0]
    if not track_obj or not isinstance(track_obj, dict):
        raise HTTPException(status_code=404, detail="No tracks found")
    info = track_obj.get("info") or {}
    resolved = await resolve_playable_stream(info, proxy=proxy)
    return {
        "title": info.get("title"),
        "author": info.get("author"),
        "uri": info.get("uri"),
        **resolved,
    }


@app.get("/v4/decodetrack")
async def api_decode_track(request: Request, encodedTrack: str = Query(...), authorization: str = Header(default="")):
    _check_auth(authorization, request)
    try:
        return decode_track(encodedTrack)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Invalid encoded track: {e}")


@app.post("/v4/decodetracks")
async def api_decode_tracks(request: Request, authorization: str = Header(default="")):
    _check_auth(authorization, request)
    body = await request.json()
    tracks = body.get("tracks", []) if isinstance(body, dict) else body
    if not isinstance(tracks, list):
        raise HTTPException(status_code=400, detail="Invalid tracks payload")
    return [decode_track(t) for t in tracks]


@app.get("/v4/sessions/{session_id}")
async def get_session(request: Request, session_id: str, authorization: str = Header(default="")):
    _check_auth(authorization, request)
    sess = _SESSIONS.get(session_id)
    if not sess:
        raise HTTPException(status_code=404, detail="Session not found")
    return {"resuming": sess.resuming, "timeout": sess.timeout}


@app.patch("/v4/sessions/{session_id}")
async def update_session(request: Request, session_id: str, body: Dict[str, Any], authorization: str = Header(default="")):
    _check_auth(authorization, request)
    sess = _SESSIONS.get(session_id)
    if not sess:
        raise HTTPException(status_code=404, detail="Session not found")
    if "resuming" in body:
        sess.resuming = bool(body["resuming"])
    if "timeout" in body:
        sess.timeout = int(body["timeout"])
    return {"resuming": sess.resuming, "timeout": sess.timeout}


@app.get("/v4/sessions/{session_id}/players")
async def list_players(request: Request, session_id: str, authorization: str = Header(default="")):
    _check_auth(authorization, request)
    sess = _SESSIONS.get(session_id)
    if not sess:
        raise HTTPException(status_code=404, detail="Session not found")
    return [p.to_lavalink_dict() for p in sess.players.values()]


@app.get("/v4/sessions/{session_id}/players/{guild_id}")
async def get_player(request: Request, session_id: str, guild_id: str, authorization: str = Header(default="")):
    _check_auth(authorization, request)
    sess = _SESSIONS.get(session_id)
    if not sess or guild_id not in sess.players:
        raise HTTPException(status_code=404, detail="Player not found")
    return sess.players[guild_id].to_lavalink_dict()


@app.patch("/v4/sessions/{session_id}/players/{guild_id}")
async def update_player(
    session_id: str,
    guild_id: str,
    request: Request,
    noReplace: bool = Query(default=False),
    authorization: str = Header(default=""),
):
    _check_auth(authorization, request)
    sess = _SESSIONS.get(session_id)
    if not sess:
        raise HTTPException(status_code=404, detail="Session not found")

    body = await request.json()
    player = sess.players.get(guild_id)
    if not player:
        if len(sess.players) >= config.MAX_PLAYERS:
            raise HTTPException(status_code=429, detail="Max players reached")
        player = KlyraLinkPlayer(guild_id, sess.user_id, sess.emit, asyncio.get_running_loop())
        sess.players[guild_id] = player

    if "voice" in body and isinstance(body["voice"], dict):
        voice_payload = dict(body["voice"])
        if not voice_payload.get("channelId") and body.get("channelId"):
            voice_payload["channelId"] = body["channelId"]
        asyncio.create_task(player.update_voice(voice_payload))

    if "volume" in body and body["volume"] is not None:
        player.volume = max(0, min(1000, int(body["volume"])))

    if "paused" in body and body["paused"] is not None:
        player.paused = bool(body["paused"])

    if "filters" in body and isinstance(body["filters"], dict):
        player.filters = body["filters"]

    track_spec = body.get("track")
    encoded = (track_spec.get("encoded") if isinstance(track_spec, dict) else None) or body.get("encodedTrack")
    ident = track_spec.get("identifier") if isinstance(track_spec, dict) else None

    if encoded is not None or ident is not None:
        if not (noReplace and player.playing):
            if encoded:
                trk = decode_track(encoded)
                pos = int(body.get("position") or 0)
                player_log.info(f"Playing track '{trk['info'].get('title', 'Unknown')}' [{trk['info'].get('identifier', '?')}] in guild {guild_id}")
                await player.play_track(trk, position_ms=pos)
            elif ident:
                res = await load_tracks(ident)
                if res["loadType"] == "track":
                    player_log.info(f"Playing track '{res['data']['info'].get('title', 'Unknown')}' in guild {guild_id}")
                    await player.play_track(res["data"], position_ms=int(body.get("position") or 0))
                elif res["loadType"] in ("search", "playlist"):
                    items = res["data"] if isinstance(res["data"], list) else res["data"].get("tracks", [])
                    if items:
                        player_log.info(f"Playing track '{items[0]['info'].get('title', 'Unknown')}' in guild {guild_id}")
                        await player.play_track(items[0], position_ms=int(body.get("position") or 0))
    elif (track_spec is not None or ("encodedTrack" in body and body["encodedTrack"] is None)) and encoded is None and ident is None:
        player_log.info(f"Stopping player in guild {guild_id}")
        await player.stop_playback(reason="stopped")
    elif "position" in body and body["position"] is not None and player.current_track and player.playing:
        seek_ms = max(0, int(body["position"]))
        player_log.info(f"Seeking player in guild {guild_id} to {seek_ms}ms")
        await player.play_track(player.current_track, position_ms=seek_ms)

    return player.to_lavalink_dict()


@app.delete("/v4/sessions/{session_id}/players/{guild_id}")
async def destroy_player(request: Request, session_id: str, guild_id: str, authorization: str = Header(default="")):
    _check_auth(authorization, request)
    sess = _SESSIONS.get(session_id)
    if sess and guild_id in sess.players:
        player = sess.players.pop(guild_id)
        await player.destroy()
        player_log.info(f"Destroyed player in guild {guild_id}")
    return JSONResponse(status_code=204, content=None)


@app.websocket("/v4/websocket")
async def lavalink_ws(websocket: WebSocket):
    auth = websocket.headers.get("authorization", "")
    peer_ip = websocket.client.host if websocket.client else "unknown"
    if config.PASSWORD and not hmac.compare_digest(auth or "", config.PASSWORD):
        log.warning(f"Rejected unauthorized WebSocket handshake from {peer_ip}")
        await websocket.close(code=1008, reason="Unauthorized")
        return

    user_id = websocket.headers.get("user-id", "0")
    client_name = websocket.headers.get("client-name", "wavelink")
    req_sid = websocket.headers.get("session-id", "")

    resumed = False
    if req_sid and req_sid in _SESSIONS:
        sess = _SESSIONS[req_sid]
        resumed = True
    else:
        sid = secrets.token_hex(8)
        sess = SessionState(sid, user_id, client_name)
        _SESSIONS[sid] = sess

    sess.ws = websocket
    await websocket.accept()
    log.info(
        f"Connection successfully established from {peer_ip} "
        f"(client={client_name}, session={sess.session_id}, resumed={str(resumed).lower()})"
    )
    await websocket.send_json({"op": "ready", "resumed": resumed, "sessionId": sess.session_id})

    async def _telemetry_loop():
        try:
            while True:
                await asyncio.sleep(config.PLAYER_UPDATE_INTERVAL)
                await sess.emit({"op": "stats", **_stats_payload()})
                for p in list(sess.players.values()):
                    if p.connected:
                        await sess.emit({"op": "playerUpdate", "guildId": p.guild_id, "state": p.state_dict()})
        except asyncio.CancelledError:
            pass
        except Exception:
            pass

    t_task = asyncio.create_task(_telemetry_loop())
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        t_task.cancel()
        if sess.ws is websocket:
            sess.ws = None
        log.info(f"Session {sess.session_id} disconnected (resuming={str(sess.resuming).lower()})")
        if not sess.resuming:
            for p in list(sess.players.values()):
                await p.destroy()
            _SESSIONS.pop(sess.session_id, None)
