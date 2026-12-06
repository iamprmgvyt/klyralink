# -*- coding: utf-8 -*-
"""
KlyraLink Media Source Resolvers:
- YouTube & YouTube Music (ytsearch:, ytmsearch:, URLs, playlists)
- Spotify (open.spotify.com track/album/playlist, spsearch:) -> resolved via YT/SC audio
- SoundCloud (scsearch:, URLs)
- Direct HTTP / 24/7 Radio Streams
"""
import asyncio
import html
import ipaddress
import json
import logging
import re
import socket
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote, urlparse

import aiohttp

try:
    from klyralink import config
    from klyralink.config import CACHE_TTL_S, find_cookie_file, pick_proxy
    from klyralink.track_codec import build_track_object
except ImportError:
    import config
    from config import CACHE_TTL_S, find_cookie_file, pick_proxy
    from track_codec import build_track_object

log = logging.getLogger("klyralink.sources.MediaSourceManager")

_STREAM_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


class _QuietLogger:
    def debug(self, msg): pass
    def info(self, msg): pass
    def warning(self, msg): pass
    def error(self, msg):
        log.debug(f"[yt-dlp] {msg}")


def _base_ytdl_opts(flat: bool = False, proxy: Optional[str] = None) -> Dict[str, Any]:
    opts: Dict[str, Any] = {
        "format": "bestaudio/best",
        "quiet": True,
        "no_warnings": True,
        "nocheckcertificate": True,
        "ignoreerrors": True,
        "socket_timeout": 8,
        "source_address": "0.0.0.0",
        "logger": _QuietLogger(),
        "http_headers": {"User-Agent": _UA, "Accept-Language": "en-US,en;q=0.9"},
        "extractor_args": {"youtube": {"player_client": ["mweb", "web", "android", "tv", "ios"]}},
    }
    if flat:
        opts["extract_flat"] = "in_playlist"
        opts["skip_download"] = True
    cookie_file = find_cookie_file()
    if cookie_file:
        opts["cookiefile"] = cookie_file
    chosen_proxy = pick_proxy(proxy)
    if chosen_proxy:
        opts["proxy"] = chosen_proxy
    return opts


def _entry_to_track(entry: Dict[str, Any], source_name: str = "youtube") -> Optional[Dict[str, Any]]:
    if not entry:
        return None
    vid_id = entry.get("id") or entry.get("url") or "unknown"
    webpage_url = entry.get("webpage_url") or entry.get("original_url") or entry.get("url")
    if webpage_url and not str(webpage_url).startswith(("http://", "https://")) and source_name in ("youtube", "youtubemusic"):
        webpage_url = f"https://www.youtube.com/watch?v={vid_id}"
    dur_s = entry.get("duration") or 0
    is_live = bool(entry.get("is_live"))
    thumbs = entry.get("thumbnails") or []
    artwork = entry.get("thumbnail") or (thumbs[-1].get("url") if thumbs and isinstance(thumbs[-1], dict) else None)
    info = {
        "identifier": str(vid_id),
        "isSeekable": not is_live,
        "author": entry.get("uploader") or entry.get("channel") or entry.get("artist") or "Unknown Artist",
        "length": int(float(dur_s) * 1000) if dur_s else 0,
        "isStream": is_live,
        "position": 0,
        "title": entry.get("title") or "Unknown Track",
        "uri": webpage_url,
        "artworkUrl": artwork,
        "isrc": entry.get("isrc"),
        "sourceName": source_name,
    }
    return build_track_object(info)


async def _ytdl_extract(query: str, flat: bool = True, proxy: Optional[str] = None) -> Dict[str, Any]:
    """Run yt-dlp in an ephemeral subprocess so its 1000+ extractors never bloat KlyraLink's RAM."""
    import sys
    cmd = [
        sys.executable, "-m", "yt_dlp",
        "-J", "--no-warnings", "--quiet", "--no-check-certificate", "--ignore-errors",
        "--socket-timeout", "8",
        "--remote-components", "ejs:github",
        "--extractor-args", "youtube:player_client=mweb,web,android,tv,ios",
        "-f", "bestaudio/best",
    ]
    if flat:
        cmd += ["--flat-playlist", "--skip-download"]
    cookie_file = find_cookie_file()
    if cookie_file:
        cmd += ["--cookies", cookie_file]
    chosen_proxy = pick_proxy(proxy)
    if chosen_proxy:
        cmd += ["--proxy", chosen_proxy]
    cmd.append(query)

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=20.0)
    raw = stdout.decode("utf-8", errors="replace").strip()
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except Exception:
        return {}


async def _fetch_spotify_metadata(url: str, proxy: Optional[str] = None) -> Dict[str, Any]:
    """Fetch Spotify track/playlist metadata from public embed/oEmbed without an API key."""
    parsed = urlparse(url)
    path_parts = [p for p in parsed.path.split("/") if p]
    kind = path_parts[0] if len(path_parts) >= 2 else "track"
    sp_id = path_parts[1] if len(path_parts) >= 2 else ""

    headers = {"User-Agent": _UA, "Accept-Language": "en-US,en;q=0.9"}
    timeout = aiohttp.ClientTimeout(total=10.0)
    connector = aiohttp.TCPConnector(resolver=aiohttp.ThreadedResolver())

    async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
        # 1. Try Spotify embed page (__NEXT_DATA__ contains full track/playlist metadata)
        if sp_id:
            embed_url = f"https://open.spotify.com/embed/{kind}/{sp_id}"
            try:
                async with session.get(embed_url, headers=headers, proxy=pick_proxy(proxy)) as resp:
                    if resp.status == 200:
                        raw_html = await resp.text(errors="replace")
                        m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', raw_html, re.S)
                        if m:
                            nd = json.loads(m.group(1))
                            entity = (
                                nd.get("props", {})
                                .get("pageProps", {})
                                .get("state", {})
                                .get("data", {})
                                .get("entity", {})
                            )
                            if entity:
                                return {"kind": kind, "entity": entity, "url": url}
            except Exception as e:
                log.debug(f"[Spotify embed] {e}")

        # 2. Fallback to oEmbed
        oembed_url = f"https://open.spotify.com/oembed?url={quote(url, safe='')}"
        async with session.get(oembed_url, headers=headers, proxy=pick_proxy(proxy)) as resp:
            if resp.status == 200:
                data = await resp.json()
                return {
                    "kind": "track",
                    "entity": {
                        "id": sp_id or url,
                        "name": data.get("title") or "Spotify Track",
                        "artists": [{"name": data.get("author_name") or "Spotify"}],
                        "coverArt": {"sources": [{"url": data.get("thumbnail_url")}]} if data.get("thumbnail_url") else {},
                    },
                    "url": url,
                }
    return {}


async def _load_spotify(identifier: str, proxy: Optional[str] = None) -> Dict[str, Any]:
    if identifier.startswith("spsearch:"):
        q = identifier[len("spsearch:"):].strip()
        return await _load_ytdl_search(f"ytmsearch5:{q}", source_name="spotify", proxy=proxy)

    meta = await _fetch_spotify_metadata(identifier, proxy=proxy)
    entity = meta.get("entity") or {}
    kind = meta.get("kind", "track")
    if not entity:
        return {"loadType": "empty", "data": {}}

    def _sp_track_to_obj(item: Dict[str, Any], fallback_art: Optional[str] = None) -> Dict[str, Any]:
        title = item.get("name") or item.get("title") or "Spotify Track"
        artists = item.get("artists") or []
        author = ", ".join(a.get("name", "") for a in artists if a.get("name")) or item.get("subtitle") or "Spotify"
        dur_ms = int(item.get("duration") or item.get("duration_ms") or 0)
        sources = (item.get("coverArt") or {}).get("sources") or []
        art = sources[0].get("url") if sources else fallback_art
        tid = item.get("id") or item.get("uri") or title
        uri = f"https://open.spotify.com/track/{tid}" if not str(tid).startswith("http") else str(tid)
        return build_track_object({
            "identifier": str(tid),
            "isSeekable": True,
            "author": author,
            "length": dur_ms,
            "isStream": False,
            "position": 0,
            "title": html.unescape(title),
            "uri": uri,
            "artworkUrl": art,
            "sourceName": "spotify",
        })

    if kind in ("playlist", "album") and entity.get("trackList"):
        cover_sources = (entity.get("coverArt") or {}).get("sources") or []
        cover_art = cover_sources[0].get("url") if cover_sources else None
        tracks = [_sp_track_to_obj(t, cover_art) for t in entity["trackList"][:50]]
        return {
            "loadType": "playlist",
            "data": {
                "info": {"name": entity.get("name") or "Spotify Playlist", "selectedTrack": 0},
                "pluginInfo": {},
                "tracks": tracks,
            },
        }

    return {"loadType": "track", "data": _sp_track_to_obj(entity)}


async def _load_ytdl_search(query: str, source_name: str = "youtube", proxy: Optional[str] = None) -> Dict[str, Any]:
    info = await _ytdl_extract(query, flat=True, proxy=proxy)
    if not info:
        return {"loadType": "empty", "data": {}}
    entries = info.get("entries")
    if entries is not None:
        tracks = [t for e in entries if (t := _entry_to_track(e, source_name=source_name)) is not None]
        if not tracks:
            return {"loadType": "empty", "data": {}}
        if query.startswith(("ytsearch", "ytmsearch", "scsearch")):
            return {"loadType": "search", "data": tracks}
        return {
            "loadType": "playlist",
            "data": {
                "info": {"name": info.get("title") or "Playlist", "selectedTrack": 0},
                "pluginInfo": {},
                "tracks": tracks,
            },
        }
    trk = _entry_to_track(info, source_name=source_name)
    if not trk:
        return {"loadType": "empty", "data": {}}
    return {"loadType": "track", "data": trk}


async def _is_private_or_blocked_url(url: str) -> bool:
    if config.ALLOW_PRIVATE_URLS:
        return False
    parsed = urlparse(url)
    host = (parsed.hostname or "").strip().lower()
    if not host or host in ("localhost", "127.0.0.1", "::1"):
        return True
    try:
        loop = asyncio.get_running_loop()
        infos = await loop.getaddrinfo(host, None)
        for info in infos:
            ip = ipaddress.ip_address(info[4][0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
                return True
        return False
    except Exception:
        return True


async def load_tracks(identifier: str, proxy: Optional[str] = None) -> Dict[str, Any]:
    """Lavalink v4 /v4/loadtracks compatible source resolver."""
    raw = (identifier or "").strip()
    if not raw:
        return {"loadType": "empty", "data": {}}

    try:
        m = re.match(r"^(ytm?search|scsearch|spsearch)(\d*):(.*)$", raw, flags=re.IGNORECASE)
        if m:
            prefix = m.group(1).lower()
            count = max(1, min(15, int(m.group(2) or 5)))
            q = m.group(3).strip()
            if prefix == "spsearch":
                if not config.ENABLED_SOURCES.get("spotify", True):
                    return {"loadType": "empty", "data": {}}
                return await _load_spotify(f"spsearch:{q}", proxy=proxy)
            if prefix == "ytmsearch":
                if not config.ENABLED_SOURCES.get("youtube", True):
                    return {"loadType": "empty", "data": {}}
                return await _load_ytdl_search(f"ytsearch{count}:{q}", source_name="youtubemusic", proxy=proxy)
            if prefix == "ytsearch":
                if not config.ENABLED_SOURCES.get("youtube", True):
                    return {"loadType": "empty", "data": {}}
                return await _load_ytdl_search(f"ytsearch{count}:{q}", source_name="youtube", proxy=proxy)
            if prefix == "scsearch":
                if not config.ENABLED_SOURCES.get("soundcloud", True):
                    return {"loadType": "empty", "data": {}}
                return await _load_ytdl_search(f"scsearch{count}:{q}", source_name="soundcloud", proxy=proxy)

        if "open.spotify.com/" in raw:
            if not config.ENABLED_SOURCES.get("spotify", True):
                return {"loadType": "empty", "data": {}}
            return await _load_spotify(raw, proxy=proxy)

        if raw.startswith(("http://", "https://")):
            if await _is_private_or_blocked_url(raw):
                return {
                    "loadType": "error",
                    "data": {"message": "Blocked private or internal URL (SSRF protection).", "severity": "common", "cause": "SSRFBlocked"},
                }
            host = (urlparse(raw).hostname or "").lower()
            if any(d in host for d in ("youtube.com", "youtu.be")):
                return await _load_ytdl_search(raw, source_name="youtube", proxy=proxy)
            if "soundcloud.com" in host:
                return await _load_ytdl_search(raw, source_name="soundcloud", proxy=proxy)
            if not config.ENABLED_SOURCES.get("http", True):
                return {"loadType": "empty", "data": {}}
            # Direct HTTP / Radio stream
            trk = build_track_object({
                "identifier": raw,
                "isSeekable": False,
                "author": host or "Live Radio",
                "length": 0,
                "isStream": True,
                "position": 0,
                "title": raw.rsplit("/", 1)[-1] or host or "HTTP Stream",
                "uri": raw,
                "sourceName": "http",
            })
            return {"loadType": "track", "data": trk}

        return await _load_ytdl_search(f"ytsearch5:{raw}", source_name="youtube", proxy=proxy)
    except Exception as e:
        log.warning(f"[KlyraLink LoadTracks] Error for '{raw}': {e}")
        return {
            "loadType": "error",
            "data": {"message": str(e)[:250], "severity": "common", "cause": type(e).__name__},
        }


async def cipher_resolve_url(
    stream_url: str,
    player_url: str,
    n_param: Optional[str] = None,
    sig_param: Optional[str] = None,
) -> Optional[str]:
    """Call AEGIX RemoteCipherManager (/yt-cipher/resolve_url) to decrypt YouTube n/sig challenges."""
    if not config.REMOTE_CIPHER_URL:
        return None
    headers = {"Content-Type": "application/json"}
    if config.REMOTE_CIPHER_PASSWORD:
        headers["Authorization"] = config.REMOTE_CIPHER_PASSWORD
    body: Dict[str, Any] = {"stream_url": stream_url, "player_url": player_url}
    if n_param:
        body["n"] = n_param
    if sig_param:
        body["encrypted_signature"] = sig_param
    try:
        timeout = aiohttp.ClientTimeout(total=6.0)
        connector = aiohttp.TCPConnector(resolver=aiohttp.ThreadedResolver())
        async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
            async with session.post(f"{config.REMOTE_CIPHER_URL}/resolve_url", json=body, headers=headers) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    return data.get("resolved_url") or data.get("url")
    except Exception as e:
        log.debug(f"[KlyraLink RemoteCipher] resolve_url error: {e}")
    return None


async def resolve_playable_stream(track_info: Dict[str, Any], proxy: Optional[str] = None) -> Dict[str, Any]:
    """Resolve a track's info into a direct FFmpeg-playable audio URL + headers + proxy."""
    src = (track_info.get("sourceName") or "http").lower()
    uri = track_info.get("uri") or ""
    title = track_info.get("title") or ""
    author = track_info.get("author") or ""

    if src == "http" and uri.startswith(("http://", "https://")):
        return {"stream_url": uri, "headers": {"User-Agent": "VLC/3.0.18 LibVLC/3.0.18"}, "proxy": pick_proxy(proxy), "is_stream": True}

    cache_key = f"{src}:{uri or title}"
    now = time.time()
    cached = _STREAM_CACHE.get(cache_key)
    if cached and (now - cached[0]) < CACHE_TTL_S:
        return cached[1]

    # Spotify tracks resolve audio via YouTube search ("title author"), with automatic SoundCloud fallback
    # if YouTube blocks the datacenter IP.
    extract_target = f"ytsearch1:{title} {author}".strip() if src == "spotify" else (uri or f"ytsearch1:{title} {author}")
    used_proxy = pick_proxy(proxy)
    has_home_proxy = bool(used_proxy and ("aegix_agent" in used_proxy or "bore.pub" in used_proxy))
    info = None
    if has_home_proxy or src not in ("youtube", "youtubemusic", "spotify"):
        info = await _ytdl_extract(extract_target, flat=False, proxy=used_proxy)
        if info and info.get("entries"):
            info = next((e for e in info["entries"] if e), None)
    elif not title and extract_target:
        flat_info = await _ytdl_extract(extract_target, flat=True, proxy=used_proxy)
        if flat_info and flat_info.get("entries"):
            flat_info = next((e for e in flat_info["entries"] if e), None)
        if flat_info and flat_info.get("title"):
            title = flat_info["title"]

    if (not info or not info.get("url")) and src in ("youtube", "youtubemusic", "spotify") and title:
        sc_query = f"scsearch3:{title} {author}".strip()
        log.info(f"[KlyraLink Fallback] YouTube stream blocked/unavailable for '{title}'; trying SoundCloud: '{sc_query}'")
        sc_info = await _ytdl_extract(sc_query, flat=False, proxy=used_proxy)
        if sc_info and sc_info.get("entries"):
            entries = [e for e in sc_info["entries"] if e and e.get("url")]
            full_track = next((e for e in entries if "/preview/" not in str(e.get("url", ""))), None)
            info = full_track or (entries[0] if entries else None)

    if not info or not info.get("url"):
        raise RuntimeError(f"Could not resolve playable audio stream for '{title or uri}'")

    resolved = {
        "stream_url": info["url"],
        "headers": info.get("http_headers") or {"User-Agent": _UA},
        "proxy": used_proxy,
        "is_stream": bool(info.get("is_live")),
    }
    _STREAM_CACHE[cache_key] = (now, resolved)
    return resolved
