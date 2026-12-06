# -*- coding: utf-8 -*-
"""
KlyraLink Discord Voice Engine:
- Discord Voice Gateway v8 WebSocket + Heartbeat
- DAVE E2EE (MLS via davey) support
- UDP IP Discovery + aead_xchacha20_poly1305_rtpsize RTP encryption
- FFmpeg PCM -> Opus 20ms drift-compensated streaming + DSP filters
"""
import asyncio
import json
import logging
import socket
import struct
import subprocess
import threading
import time
from typing import Any, Awaitable, Callable, Dict, Optional

import aiohttp
import nacl.secret

try:
    from klyralink.config import find_ffmpeg
    from klyralink.sources import resolve_playable_stream
except ImportError:
    from config import find_ffmpeg
    from sources import resolve_playable_stream

log = logging.getLogger("klyralink.voice.DiscordVoice")

try:
    import davey
    DAVEY_AVAILABLE = True
except ImportError:
    davey = None
    DAVEY_AVAILABLE = False

discord_opus = None


class KlyraLinkPlayer:
    """Manages one guild's Discord voice connection, FFmpeg audio stream, and Lavalink v4 state."""

    def __init__(
        self,
        guild_id: str,
        user_id: str,
        emit_event: Callable[[Dict[str, Any]], Awaitable[None]],
        loop: asyncio.AbstractEventLoop,
    ):
        self.guild_id = str(guild_id)
        self.user_id = str(user_id)
        self._emit = emit_event
        self.loop = loop

        self.channel_id: Optional[str] = None
        self.voice_token: Optional[str] = None
        self.voice_endpoint: Optional[str] = None
        self.voice_session_id: Optional[str] = None

        self.current_track: Optional[Dict[str, Any]] = None
        self.volume: int = 100
        self.paused: bool = False
        self.playing: bool = False
        self.filters: Dict[str, Any] = {}
        self.position_ms: int = 0
        self.ping_ms: int = -1
        self.connected: bool = False

        # Voice transport state
        self._ws_task: Optional[asyncio.Task] = None
        self._hb_task: Optional[asyncio.Task] = None
        self._voice_ws: Optional[aiohttp.ClientWebSocketResponse] = None
        self._http_session: Optional[aiohttp.ClientSession] = None
        self._udp_sock: Optional[socket.socket] = None
        self._udp_addr: Optional[tuple[str, int]] = None
        self._ssrc: int = 0
        self._secret_key: Optional[bytes] = None
        self._aead: Optional[nacl.secret.Aead] = None
        self._seq: int = 0
        self._timestamp: int = 0
        self._nonce_counter: int = 0

        # DAVE state
        self._dave_session: Any = None
        self._dave_version: int = 0
        self._dave_ready_evt = asyncio.Event()
        self._voice_ready_evt = asyncio.Event()
        self._recognized_users: set[int] = set()

        # Audio thread state
        self._stop_flag = threading.Event()
        self._play_thread: Optional[threading.Thread] = None
        self._ffmpeg_proc: Optional[subprocess.Popen] = None
        self._stream_gen: int = 0

    def state_dict(self) -> Dict[str, Any]:
        return {
            "time": int(time.time() * 1000),
            "position": int(self.position_ms),
            "connected": bool(self.connected),
            "ping": int(self.ping_ms),
        }

    def to_lavalink_dict(self) -> Dict[str, Any]:
        return {
            "guildId": self.guild_id,
            "track": self.current_track,
            "volume": self.volume,
            "paused": self.paused,
            "state": self.state_dict(),
            "voice": {
                "token": self.voice_token or "",
                "endpoint": self.voice_endpoint or "",
                "sessionId": self.voice_session_id or "",
            },
            "filters": self.filters,
        }

    async def update_voice(self, voice_data: Dict[str, Any]) -> None:
        token = voice_data.get("token") or self.voice_token
        endpoint = voice_data.get("endpoint") or self.voice_endpoint
        session_id = voice_data.get("sessionId") or self.voice_session_id
        if voice_data.get("channelId"):
            self.channel_id = str(voice_data["channelId"])

        changed = (token != self.voice_token or endpoint != self.voice_endpoint or session_id != self.voice_session_id)
        self.voice_token = token
        self.voice_endpoint = endpoint
        self.voice_session_id = session_id

        if token and endpoint and session_id and (changed or not self.connected):
            await self._connect_voice_gateway()

    async def _connect_voice_gateway(self) -> None:
        await self._close_voice_ws()
        self._voice_ready_evt.clear()
        self._dave_ready_evt.clear()
        self._ws_task = asyncio.create_task(self._voice_ws_loop())
        await asyncio.wait_for(self._voice_ready_evt.wait(), timeout=12.0)

    async def _close_voice_ws(self) -> None:
        self.connected = False
        for t in (self._hb_task, self._ws_task):
            if t and not t.done():
                t.cancel()
        self._hb_task = None
        self._ws_task = None
        if self._voice_ws and not self._voice_ws.closed:
            try:
                await self._voice_ws.close()
            except Exception:
                pass
        self._voice_ws = None
        if self._http_session and not self._http_session.closed:
            try:
                await self._http_session.close()
            except Exception:
                pass
        self._http_session = None
        if self._udp_sock:
            try:
                self._udp_sock.close()
            except Exception:
                pass
            self._udp_sock = None

    async def _voice_ws_loop(self) -> None:
        endpoint = (self.voice_endpoint or "").replace("wss://", "").replace("ws://", "").split(":")[0]
        ws_url = f"wss://{endpoint}/?v=8"
        connector = aiohttp.TCPConnector(resolver=aiohttp.ThreadedResolver())
        self._http_session = aiohttp.ClientSession(connector=connector)
        try:
            async with self._http_session.ws_connect(ws_url, timeout=15.0) as ws:
                self._voice_ws = ws
                await ws.send_json({
                    "op": 0,
                    "d": {
                        "server_id": self.guild_id,
                        "user_id": self.user_id,
                        "session_id": self.voice_session_id,
                        "token": self.voice_token,
                        "max_dave_protocol_version": 1 if DAVEY_AVAILABLE else 0,
                    },
                })
                async for msg in ws:
                    if msg.type == aiohttp.WSMsgType.TEXT:
                        await self._handle_voice_json(ws, json.loads(msg.data))
                    elif msg.type == aiohttp.WSMsgType.BINARY:
                        await self._handle_voice_binary(ws, msg.data)
                    elif msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                        break
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning(f"[KlyraLink Voice] Guild {self.guild_id} WS error: {e}")
        finally:
            self.connected = False
            await self._emit({
                "op": "event",
                "type": "WebSocketClosedEvent",
                "guildId": self.guild_id,
                "code": 1006,
                "reason": "Voice WS closed",
                "byRemote": True,
            })

    async def _handle_voice_json(self, ws: aiohttp.ClientWebSocketResponse, payload: Dict[str, Any]) -> None:
        op = payload.get("op")
        d = payload.get("d") or {}

        if op == 8:  # HELLO
            interval_s = max(5.0, float(d.get("heartbeat_interval", 15000)) / 1000.0)
            if self._hb_task and not self._hb_task.done():
                self._hb_task.cancel()
            self._hb_task = asyncio.create_task(self._heartbeat_loop(ws, interval_s))

        elif op == 2:  # READY
            self._ssrc = int(d["ssrc"])
            ip = d["ip"]
            port = int(d["port"])
            self._udp_addr = (ip, port)
            self._udp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self._udp_sock.setblocking(False)
            ext_ip, ext_port = await self._udp_discover(ip, port, self._ssrc)
            modes = d.get("modes") or []
            mode = "aead_xchacha20_poly1305_rtpsize" if "aead_xchacha20_poly1305_rtpsize" in modes else modes[0]
            await ws.send_json({
                "op": 1,
                "d": {
                    "protocol": "udp",
                    "data": {"address": ext_ip, "port": ext_port, "mode": mode},
                },
            })

        elif op == 4:  # SESSION_DESCRIPTION
            self._secret_key = bytes(d["secret_key"])
            self._aead = nacl.secret.Aead(self._secret_key)
            self._dave_version = int(d.get("dave_protocol_version", 0))
            self.connected = True
            self._voice_ready_evt.set()
            if self._dave_version > 0 and DAVEY_AVAILABLE and self.channel_id:
                self._dave_session = davey.DaveSession(self._dave_version, int(self.user_id), int(self.channel_id))
                kp = self._dave_session.get_serialized_key_package()
                await ws.send_bytes(struct.pack(">B", 26) + kp)
            else:
                self._dave_ready_evt.set()

        elif op == 6:  # HEARTBEAT_ACK
            t_sent = d.get("t")
            if t_sent:
                self.ping_ms = max(1, int(time.time() * 1000) - int(t_sent))

        elif op == 11:  # CLIENTS_CONNECT
            for uid in d.get("user_ids") or []:
                self._recognized_users.add(int(uid))

        elif op == 13:  # CLIENT_DISCONNECT
            uid = d.get("user_id")
            if uid:
                self._recognized_users.discard(int(uid))

        elif op in (21, 22, 24):  # DAVE JSON transitions
            if op == 21 and self._dave_session and DAVEY_AVAILABLE:
                # DAVE_PREPARE_TRANSITION
                tid = int(d.get("transition_id", 0))
                pv = int(d.get("protocol_version", 0))
                if pv == 0:
                    self._dave_version = 0
                await ws.send_json({"op": 23, "d": {"transition_id": tid}})
            elif op == 22:
                # DAVE_EXECUTE_TRANSITION
                self._dave_ready_evt.set()

    async def _handle_voice_binary(self, ws: aiohttp.ClientWebSocketResponse, data: bytes) -> None:
        if not self._dave_session or len(data) < 3:
            return
        _seq, op = struct.unpack(">HB", data[:3])
        body = data[3:]
        if op == 25:  # MLS_EXTERNAL_SENDER
            self._dave_session.set_external_sender(body)
        elif op == 27:  # MLS_PROPOSALS
            res = self._dave_session.process_proposals(davey.ProposalsOperationType.append if body[0] == 0 else davey.ProposalsOperationType.revoke, body[1:], self._recognized_users)
            if res and getattr(res, "commit", None):
                out = res.commit + (res.welcome or b"")
                await ws.send_bytes(struct.pack(">B", 28) + out)
        elif op == 29:  # MLS_ANNOUNCE_COMMIT_TRANSITION
            tid = struct.unpack(">H", body[:2])[0]
            self._dave_session.process_commit(body[2:])
            await ws.send_json({"op": 23, "d": {"transition_id": tid}})
            self._dave_ready_evt.set()
        elif op == 30:  # MLS_WELCOME
            tid = struct.unpack(">H", body[:2])[0]
            self._dave_session.process_welcome(body[2:], self._recognized_users)
            await ws.send_json({"op": 23, "d": {"transition_id": tid}})
            self._dave_ready_evt.set()

    async def _heartbeat_loop(self, ws: aiohttp.ClientWebSocketResponse, interval_s: float) -> None:
        while not ws.closed:
            try:
                await ws.send_json({"op": 3, "d": {"t": int(time.time() * 1000), "seq_ack": 0}})
                await asyncio.sleep(interval_s)
            except asyncio.CancelledError:
                break
            except Exception:
                break

    async def _udp_discover(self, ip: str, port: int, ssrc: int) -> tuple[str, int]:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(5.0)
        try:
            pkt = bytearray(74)
            struct.pack_into(">HHI", pkt, 0, 1, 70, ssrc)
            sock.sendto(pkt, (ip, port))
            resp, _ = await asyncio.to_thread(sock.recvfrom, 74)
            ext_ip = resp[8:72].split(b"\x00", 1)[0].decode("ascii")
            ext_port = struct.unpack_from(">H", resp, 72)[0]
            return ext_ip, ext_port
        finally:
            sock.close()

    async def play_track(self, track: Dict[str, Any], position_ms: int = 0) -> None:
        await self.stop_playback(reason="replaced" if self.playing else None)
        self.current_track = track
        self.position_ms = max(0, int(position_ms))
        self.paused = False
        self._stream_gen += 1
        gen = self._stream_gen

        if not self.connected:
            try:
                await asyncio.wait_for(self._voice_ready_evt.wait(), timeout=10.0)
            except asyncio.TimeoutError:
                pass

        if self._dave_version > 0 and DAVEY_AVAILABLE:
            try:
                await asyncio.wait_for(self._dave_ready_evt.wait(), timeout=2.5)
            except asyncio.TimeoutError:
                pass

        try:
            stream_info = await resolve_playable_stream(track["info"])
        except Exception as e:
            self.playing = False
            await self._emit({
                "op": "event",
                "type": "TrackExceptionEvent",
                "guildId": self.guild_id,
                "track": track,
                "exception": {"message": str(e), "severity": "common", "cause": type(e).__name__},
            })
            return

        if self._voice_ws and not self._voice_ws.closed:
            await self._voice_ws.send_json({"op": 5, "d": {"speaking": 1, "delay": 0, "ssrc": self._ssrc}})

        self.playing = True
        self._stop_flag.clear()
        await self._emit({"op": "event", "type": "TrackStartEvent", "guildId": self.guild_id, "track": track})

        self._play_thread = threading.Thread(
            target=self._audio_worker,
            args=(track, stream_info, self.position_ms, gen),
            daemon=True,
        )
        self._play_thread.start()

    def _build_ffmpeg_cmd(self, stream_info: Dict[str, Any], start_ms: int) -> list[str]:
        ffmpeg_bin = find_ffmpeg()
        is_hls = ".m3u8" in (stream_info.get("stream_url") or "").lower()
        if is_hls:
            cmd = [ffmpeg_bin, "-nostdin", "-loglevel", "error"]
        else:
            cmd = [ffmpeg_bin, "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5"]
        if stream_info.get("proxy"):
            cmd += ["-http_proxy", stream_info["proxy"]]
        ua = (stream_info.get("headers") or {}).get("User-Agent")
        if ua:
            cmd += ["-user_agent", ua]
        if start_ms > 0:
            cmd += ["-ss", f"{start_ms / 1000.0:.3f}"]
        cmd += ["-i", stream_info["stream_url"], "-vn"]

        af_parts = []
        ts = self.filters.get("timescale") or {}
        spd = float(ts.get("speed") or 1.0)
        pitch = float(ts.get("pitch") or 1.0)
        if abs(spd - 1.0) > 0.01 or abs(pitch - 1.0) > 0.01:
            sr = int(48000 * pitch)
            atempo = max(0.5, min(2.0, spd / pitch))
            af_parts.append(f"asetrate={sr},aresample=48000,atempo={atempo:.3f}")

        eq_bands = self.filters.get("equalizer") or []
        _eq_freqs = [25, 40, 63, 100, 160, 250, 400, 630, 1000, 1600, 2500, 4000, 6300, 10000, 16000]
        for b in eq_bands:
            if isinstance(b, dict):
                idx = int(b.get("band", -1))
                gain_db = max(-0.25, min(1.0, float(b.get("gain", 0.0)))) * 12.0
                if 0 <= idx < len(_eq_freqs) and abs(gain_db) > 0.05:
                    af_parts.append(f"equalizer=f={_eq_freqs[idx]}:t=q:w=1.4:g={gain_db:.2f}")

        if self.filters.get("karaoke"):
            af_parts.append("pan=stereo|c0=c0-c1|c1=c1-c0")

        trem = self.filters.get("tremolo") or {}
        if trem:
            freq = max(0.1, min(20.0, float(trem.get("frequency") or 2.0)))
            depth = max(0.0, min(1.0, float(trem.get("depth") or 0.5)))
            af_parts.append(f"tremolo=f={freq:.2f}:d={depth:.2f}")

        vib = self.filters.get("vibrato") or {}
        if vib:
            freq = max(0.1, min(14.0, float(vib.get("frequency") or 2.0)))
            depth = max(0.0, min(1.0, float(vib.get("depth") or 0.5)))
            af_parts.append(f"vibrato=f={freq:.2f}:d={depth:.2f}")

        rot = self.filters.get("rotation") or {}
        if rot:
            hz = max(0.05, min(10.0, float(rot.get("rotationHz") or 0.2)))
            af_parts.append(f"apulsator=hz={hz:.2f}")

        lp = self.filters.get("lowPass") or {}
        if lp:
            smooth = max(1.0, float(lp.get("smoothing") or 20.0))
            cutoff = max(200, int(20000 / smooth))
            af_parts.append(f"lowpass=f={cutoff}")

        if self.volume != 100:
            af_parts.append(f"volume={max(0.0, min(2.0, self.volume / 100.0)):.2f}")
        if af_parts:
            cmd += ["-af", ",".join(af_parts)]

        cmd += ["-f", "s16le", "-ar", "48000", "-ac", "2", "-loglevel", "error", "pipe:1"]
        return cmd

    def _audio_worker(self, track: Dict[str, Any], stream_info: Dict[str, Any], start_ms: int, gen: int) -> None:
        global discord_opus
        if discord_opus is None:
            try:
                from discord import opus as _d_opus
                discord_opus = _d_opus
            except Exception:
                discord_opus = None
        if discord_opus is None:
            log.error("[KlyraLink Voice] discord.opus not available for Opus encoding.")
            return
        encoder = discord_opus.Encoder()
        proc = subprocess.Popen(
            self._build_ffmpeg_cmd(stream_info, start_ms),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self._ffmpeg_proc = proc
        reason = "finished"
        next_tick = time.perf_counter()

        try:
            while not self._stop_flag.is_set() and gen == self._stream_gen:
                if self.paused:
                    time.sleep(0.05)
                    next_tick = time.perf_counter()
                    continue

                pcm = proc.stdout.read(3840) if proc.stdout else b""
                if not pcm:
                    break
                if len(pcm) < 3840:
                    pcm = pcm.ljust(3840, b"\x00")

                opus_pkt = encoder.encode(pcm, 960)
                if self._dave_session and self._dave_version > 0 and getattr(self._dave_session, "ready", False):
                    opus_pkt = self._dave_session.encrypt_opus(opus_pkt)

                self._send_rtp_packet(opus_pkt)
                self.position_ms += 20

                next_tick += 0.020
                delay = next_tick - time.perf_counter()
                if delay > 0:
                    time.sleep(delay)
                elif delay < -0.2:
                    next_tick = time.perf_counter()
        except Exception as e:
            reason = "loadFailed"
            log.warning(f"[KlyraLink AudioWorker] Guild {self.guild_id} error: {e}")
        finally:
            try:
                proc.kill()
            except Exception:
                pass
            if self._ffmpeg_proc is proc:
                self._ffmpeg_proc = None

            if gen == self._stream_gen and not self._stop_flag.is_set():
                self.playing = False
                asyncio.run_coroutine_threadsafe(
                    self._emit({"op": "event", "type": "TrackEndEvent", "guildId": self.guild_id, "track": track, "reason": reason}),
                    self.loop,
                )

    def _send_rtp_packet(self, opus_payload: bytes) -> None:
        if not self._udp_sock or not self._udp_addr or not self._aead:
            return
        self._seq = (self._seq + 1) & 0xFFFF
        self._timestamp = (self._timestamp + 960) & 0xFFFFFFFF
        self._nonce_counter = (self._nonce_counter + 1) & 0xFFFFFFFF

        header = struct.pack(">BBHII", 0x80, 0x78, self._seq, self._timestamp, self._ssrc)
        nonce = bytearray(24)
        struct.pack_into(">I", nonce, 0, self._nonce_counter)
        encrypted = self._aead.encrypt(opus_payload, bytes(header), bytes(nonce)).ciphertext
        packet = header + encrypted + bytes(nonce[:4])
        try:
            self._udp_sock.sendto(packet, self._udp_addr)
        except Exception:
            pass

    async def stop_playback(self, reason: Optional[str] = "stopped") -> None:
        prev_track = self.current_track
        was_playing = self.playing
        self._stream_gen += 1
        self._stop_flag.set()
        if self._ffmpeg_proc:
            try:
                self._ffmpeg_proc.kill()
            except Exception:
                pass
            self._ffmpeg_proc = None
        self.playing = False
        self.current_track = None
        if was_playing and prev_track and reason:
            await self._emit({
                "op": "event",
                "type": "TrackEndEvent",
                "guildId": self.guild_id,
                "track": prev_track,
                "reason": reason,
            })

    async def destroy(self) -> None:
        await self.stop_playback(reason="cleanup")
        await self._close_voice_ws()
