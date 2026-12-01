# KlyraLink v1.0.0 — Lightweight Python Lavalink Alternative

**KlyraLink** is a lightweight, high-security **Lavalink v4 alternative** written in Python (`~60–80 MB` runtime RAM), built as a drop-in audio node for Discord music bots (`wavelink`, `lavalink.py`, and Lavalink v4 REST/WebSocket clients).

- **Dev Repository:** https://github.com/iamprmgvyt/krylalink
- **Version:** `1.0.0` (Lavalink v4.0.8 protocol compatible)

## Features
- **Lavalink v4 REST & WebSocket API:** Compatible with `wavelink` (`3.5+`), `lavalink.py`, and standard Lavalink v4 clients.
- **Multi-Source Playback:** YouTube (`ytsearch:`, `ytmsearch:`, `ytsearch1:`...), Spotify (`open.spotify.com` / `spsearch:` with automatic YouTube/SoundCloud fallback), SoundCloud (`scsearch:`), and HTTP / 24-7 Radio streams.
- **Audio Filters:** `volume`, `timescale`, `equalizer` (15-band), `karaoke`, `tremolo`, `vibrato`, `rotation`, `lowPass`.
- **YouTube RemoteCipher Support:** Integrates with `remoteCipher` (`plugins.youtube.remoteCipher`) for signature/n-param decryption.
- **Lavalink-Style Configuration:** Uses `application.yml` with environment variable overrides (`KLYRALINK_PORT`, `KLYRALINK_PASSWORD`, `KLYRALINK_PROXIES`, `KLYRALINK_CIPHER_URL`, `KLYRALINK_CIPHER_PASSWORD`).
- **Hardened Security:** Strict root auth (`GET /` returns `200` blank when authorized, `401` closed without auth), constant-time password verification (`hmac.compare_digest`), per-IP brute-force lockout (`429`), SSRF private-IP blocking (`allowPrivateUrls: false`), and security headers.
- **Low-Memory Subprocess Extraction:** Runs `yt-dlp` in ephemeral subprocesses so 1,000+ extractors never bloat node memory.

## REST & WebSocket Endpoints
- `GET /` — Blank page (`200`) with valid `Authorization`; `401` (`Connection: close`) without auth
- `GET /version` — Lavalink protocol compatibility version (`4.0.8`)
- `GET /v4/info` — Node info, active sources, filters, and KlyraLink metadata
- `GET /v4/stats` & `GET /metrics` — Player, CPU, memory, and Prometheus metrics
- `GET /v4/loadtracks?identifier=...` — Resolve tracks, searches, and playlists
- `GET /v4/decodetrack` & `POST /v4/decodetracks` — Base64 track codec
- `GET|PATCH|DELETE /v4/sessions/{sessionId}/players/{guildId}` — Player & voice state control
- `GET|PATCH /v4/sessions/{sessionId}` — Session resuming config
- `GET /v4/routeplanner/status`, `POST /v4/routeplanner/free/address`, `POST /v4/routeplanner/free/all`
- `WS /v4/websocket` — Lavalink v4 event & telemetry stream

## Quickstart
```bash
pip install -r requirements.txt
python main.py
```

Or with Docker / Render (`render.yaml` included):
```bash
docker build -t klyralink .
docker run -p 2333:2333 klyralink
```
