# -*- coding: utf-8 -*-
"""Lavalink v4 Track payload builder and opaque Base64 track codec."""
import base64
import json
from typing import Any, Dict, Optional


def encode_track(info: Dict[str, Any], plugin_info: Optional[Dict[str, Any]] = None) -> str:
    """Encode track info dict into a URL-safe base64 Lavalink-compatible string."""
    payload = {"info": info, "pluginInfo": plugin_info or {}}
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def decode_track(encoded: str) -> Dict[str, Any]:
    """Decode an encoded track string back into a Lavalink v4 Track object."""
    pad = "=" * (-len(encoded) % 4)
    raw = base64.urlsafe_b64decode((encoded + pad).encode("ascii"))
    data = json.loads(raw.decode("utf-8"))
    return build_track_object(
        info=data.get("info", {}),
        encoded=encoded,
        plugin_info=data.get("pluginInfo") or {},
    )


def build_track_object(
    info: Dict[str, Any],
    encoded: Optional[str] = None,
    plugin_info: Optional[Dict[str, Any]] = None,
    user_data: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Construct a strict Lavalink v4 Track object."""
    clean_info = {
        "identifier": str(info.get("identifier") or info.get("uri") or "unknown"),
        "isSeekable": bool(info.get("isSeekable", not info.get("isStream", False))),
        "author": str(info.get("author") or "Unknown Artist"),
        "length": int(info.get("length") or 0),
        "isStream": bool(info.get("isStream", False)),
        "position": int(info.get("position") or 0),
        "title": str(info.get("title") or "Unknown Track"),
        "uri": info.get("uri"),
        "artworkUrl": info.get("artworkUrl"),
        "isrc": info.get("isrc"),
        "sourceName": str(info.get("sourceName") or "http"),
    }
    enc = encoded or encode_track(clean_info, plugin_info)
    return {
        "encoded": enc,
        "info": clean_info,
        "pluginInfo": plugin_info or {},
        "userData": user_data or {},
    }
