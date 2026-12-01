# KlyraLink

**KlyraLink** is a lightweight, Lavalink v4-compatible audio node written in Python (`~48 KB` source footprint, `~70–80 MB` runtime RSS), supporting YouTube, YouTube Music, Spotify, SoundCloud, and HTTP/24-7 Radio streams with Discord Voice Gateway v8 + DAVE E2EE (`davey`).

## Features
- **Lavalink v4 REST & WebSocket API:** Drop-in compatible with `wavelink` (`3.5+`), `lavalink.py`, and standard Lavalink v4 clients.
- **Multi-Source Playback:** YouTube (`ytsearch:` / `ytmsearch:`), Spotify (`open.spotify.com` / `spsearch:` via embed/oEmbed + automatic YouTube/SoundCloud audio fallback), SoundCloud (`scsearch:`), and HTTP/Radio streams.
- **Lavalink-Style Configuration:** Uses `application.yml` (`server`, `lavalink.server`, `klyralink`, `metrics`) with environment variable overrides (`KLYRALINK_PORT`, `KLYRALINK_PASSWORD`, `KLYRALINK_PROXIES`).
- **Hardened Security:** Constant-time password verification (`hmac.compare_digest`), per-IP brute-force lockout (`429`), SSRF private-IP blocking (`allowPrivateUrls: false`), and strict response headers.
- **Low-Memory Subprocess Extraction:** Runs `yt-dlp` in ephemeral subprocesses so 1,000+ extractors never bloat the node's memory.

## Quickstart
```bash
pip install -r klyralink/requirements.txt
python -m klyralink.main
```
Default endpoint: `http://0.0.0.0:2333` (`Authorization: TheAEGIX`, configurable in `klyralink/application.yml`).
