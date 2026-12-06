# -*- coding: utf-8 -*-
"""Lavalink-style Spring Boot logging formatter and startup banner for KlyraLink."""
import logging
import os
import platform
import sys
import time
from datetime import datetime
from typing import Any, Dict

_START_MONO = time.monotonic()

_BANNER = r"""
  _  __ _                  _      _         _
 | |/ /| |_   _ _ __ __ _ | |    (_)_ __   | | __
 | ' / | | | | | '__/ _` || |    | | '_ \  | |/ /
 | . \ | | |_| | | | (_| || |___ | | | | | |   <
 |_|\_\|_|\__, |_|  \__,_||_____||_|_| |_| |_|\_\
          |___/
       :: KlyraLink ::               (v1.0.1)
"""


_LOGGER_ALIASES = {
    "uvicorn": "klyralink.server.http.Server",
    "uvicorn.error": "klyralink.server.io.WebSocket",
    "uvicorn.access": "klyralink.server.http.Access",
    "uvicorn.asgi": "klyralink.server.http.ASGI",
}


def _abbreviate_logger(name: str, max_len: int = 40) -> str:
    name = _LOGGER_ALIASES.get(name, name)
    if len(name) <= max_len:
        return name.ljust(max_len)
    parts = name.split(".")
    for i in range(len(parts) - 1):
        parts[i] = parts[i][0] if parts[i] else ""
        candidate = ".".join(parts)
        if len(candidate) <= max_len:
            return candidate.ljust(max_len)
    return name[-max_len:].ljust(max_len)


class LavalinkFormatter(logging.Formatter):
    """Formats Python log records in Lavalink v4 / Spring Boot log style."""

    _LEVEL_MAP = {
        "WARNING": "WARN",
        "CRITICAL": "FATAL",
    }

    def format(self, record: logging.LogRecord) -> str:
        dt = datetime.fromtimestamp(record.created).astimezone()
        ts = dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{int(record.msecs):03d}" + dt.strftime("%z")
        if len(ts) >= 5 and ts[-5] in ("+", "-"):
            ts = f"{ts[:-2]}:{ts[-2:]}"

        lvl = self._LEVEL_MAP.get(record.levelname, record.levelname)
        lvl_str = f"{lvl:>5}"
        pid = os.getpid()

        tname = record.threadName or "main"
        if tname == "MainThread":
            tname = "main"
        if len(tname) > 15:
            tname = tname[-15:]
        thread_str = f"[{tname:>15}]"

        logger_str = _abbreviate_logger(record.name, 40)
        msg = record.getMessage()
        line = f"{ts} {lvl_str} {pid} --- {thread_str} {logger_str} : {msg}"
        if record.exc_info:
            line += "\n" + self.formatException(record.exc_info)
        return line


def setup_logging(level: int = logging.INFO) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(LavalinkFormatter())

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level)

    for uv_name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uv_log = logging.getLogger(uv_name)
        uv_log.handlers.clear()
        uv_log.addHandler(handler)
        uv_log.propagate = False
        uv_log.setLevel(logging.WARNING if uv_name == "uvicorn.access" else level)


def uvicorn_log_config() -> Dict[str, Any]:
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {
            "lavalink": {"()": f"{__name__}.LavalinkFormatter"},
        },
        "handlers": {
            "default": {
                "class": "logging.StreamHandler",
                "formatter": "lavalink",
                "stream": "ext://sys.stdout",
            },
        },
        "root": {"level": "INFO", "handlers": ["default"]},
        "loggers": {
            "uvicorn": {"level": "INFO", "handlers": ["default"], "propagate": False},
            "uvicorn.error": {"level": "INFO", "handlers": ["default"], "propagate": False},
            "uvicorn.access": {"level": "WARNING", "handlers": ["default"], "propagate": False},
        },
    }


def log_startup_banner(cfg: Any) -> None:
    print(_BANNER, flush=True)
    log = logging.getLogger("klyralink.server.Launcher")
    log.info(
        f"Starting KlyraLink v1.0.1 (Lavalink v4.0.8 alternative) using Python {platform.python_version()} "
        f"on {platform.node() or 'container'} with PID {os.getpid()}"
    )
    log.info("Dev repository: https://github.com/iamprmgvyt/krylalink")
    log.info("Loading configuration from application.yml")
    if getattr(cfg, "REMOTE_CIPHER_URL", ""):
        log.info(f"YouTube RemoteCipher enabled at {cfg.REMOTE_CIPHER_URL}")
    enabled = [k for k, v in getattr(cfg, "ENABLED_SOURCES", {}).items() if v]
    log.info(f"Registered source managers: [{', '.join(enabled)}]")
    elapsed = time.monotonic() - _START_MONO
    log.info(f"KlyraLink is ready to accept connections on {cfg.HOST}:{cfg.PORT} (started in {elapsed:.2f}s)")
