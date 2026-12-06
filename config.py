# -*- coding: utf-8 -*-
"""KlyraLink configuration loader — reads Lavalink-style application.yml with env overrides."""
import os
import random
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE_DIR = Path(__file__).resolve().parent


def _load_application_yml() -> Dict[str, Any]:
    yml_path = Path(os.getenv("CONFIG_PATH") or os.getenv("KLYRALINK_CONFIG") or str(BASE_DIR / "application.yml"))
    if not yml_path.is_file():
        return {}
    try:
        import yaml
        with open(yml_path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


_YML = _load_application_yml()
_SERVER = _YML.get("server") or {}
_LL = (_YML.get("lavalink") or {}).get("server") or {}
_VL = _YML.get("klyralink") or _YML.get("voxalink") or _YML.get("pylink") or {}
_SOURCES = _LL.get("sources") or {}
_YT_PLUGIN = ((_YML.get("plugins") or {}).get("youtube") or {})
_CIPHER = _YT_PLUGIN.get("remoteCipher") or {}

HOST = os.getenv("HOST") or os.getenv("KLYRALINK_HOST") or str(_SERVER.get("address") or "0.0.0.0")
PORT = int(
    os.getenv("PORT")
    or os.getenv("SERVER_PORT")
    or os.getenv("KLYRALINK_PORT")
    or _SERVER.get("port")
    or 2333
)
PASSWORD = os.getenv("PASSWORD") or os.getenv("KLYRALINK_PASSWORD") or str(_LL.get("password") or "youshallnotpass")
REMOTE_CIPHER_URL = (os.getenv("CIPHER_URL") or os.getenv("KLYRALINK_CIPHER_URL") or str(_CIPHER.get("url") or "")).strip().rstrip("/")
REMOTE_CIPHER_PASSWORD = (os.getenv("CIPHER_PASSWORD") or os.getenv("KLYRALINK_CIPHER_PASSWORD") or str(_CIPHER.get("password") or "")).strip()

CACHE_TTL_S = int(os.getenv("CACHE_TTL_S") or os.getenv("KLYRALINK_CACHE_TTL_S") or _VL.get("cacheTtlSeconds") or 1800)
MAX_PLAYERS = int(os.getenv("MAX_PLAYERS") or os.getenv("KLYRALINK_MAX_PLAYERS") or _VL.get("maxPlayers") or 25)
PLAYER_UPDATE_INTERVAL = max(1, int(_LL.get("playerUpdateInterval") or 5))
ALLOW_PRIVATE_URLS = str(os.getenv("ALLOW_PRIVATE_URLS", os.getenv("KLYRALINK_ALLOW_PRIVATE_URLS", _VL.get("allowPrivateUrls", False)))).lower() in ("1", "true", "yes")
AUTH_MAX_FAILURES = int(_VL.get("authMaxFailures") or 10)
AUTH_LOCKOUT_S = int(_VL.get("authLockoutSeconds") or 300)

ENABLED_SOURCES = {
    "youtube": bool(_SOURCES.get("youtube", True)),
    "soundcloud": bool(_SOURCES.get("soundcloud", True)),
    "spotify": bool(_SOURCES.get("spotify", True)),
    "http": bool(_SOURCES.get("http", True)),
}

_RAW_PROXIES = (os.getenv("PROXIES") or os.getenv("KLYRALINK_PROXIES") or os.getenv("YTDL_PROXY") or "").strip()
if _RAW_PROXIES:
    PROXY_LIST: List[str] = [p.strip() for p in _RAW_PROXIES.split(",") if p.strip()]
else:
    PROXY_LIST = [str(p).strip() for p in (_VL.get("proxies") or []) if str(p).strip()]


def _tcp_alive(proxy_url: str, timeout: float = 0.8) -> bool:
    try:
        from urllib.parse import urlparse
        import socket
        parsed = urlparse(proxy_url)
        host = parsed.hostname
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        if not host:
            return False
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(timeout)
        res = s.connect_ex((host, port))
        s.close()
        return res == 0
    except Exception:
        return False


HOME_PROXY_CANDIDATES: List[str] = [
    p for p in [
        (os.getenv("HOME_PROXY") or os.getenv("PUBLIC_PROXY_URL") or "").strip(),
        "http://aegix_agent:Agx_SecTunnel_9921_HomeShield!@bore.pub:48899",
        "http://aegix_agent:Agx_SecTunnel_9921_HomeShield!@58.186.47.67:8999",
    ] if p
]


def pick_proxy(explicit: Optional[str] = None) -> Optional[str]:
    if explicit:
        return explicit.strip()
    for hp in HOME_PROXY_CANDIDATES:
        if _tcp_alive(hp, timeout=0.8):
            return hp
    if PROXY_LIST:
        pool = list(PROXY_LIST)
        random.shuffle(pool)
        for wp in pool:
            if _tcp_alive(wp, timeout=1.0):
                return wp
        return pool[0]
    return None


def find_ffmpeg() -> str:
    path = shutil.which("ffmpeg")
    if path:
        return path
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return "ffmpeg"


def find_cookie_file() -> Optional[str]:
    env_path = os.getenv("YOUTUBE_COOKIE_FILE") or os.getenv("YOUTUBE_COOKIES_FILE")
    if env_path and Path(env_path).is_file():
        return env_path
    for cand in ("youtube_cookies.txt", "cookies.txt", "../youtube_cookies.txt", "data/youtube_cookies.txt"):
        p = Path(cand)
        if p.is_file() and p.stat().st_size > 20:
            return str(p)
    return None
