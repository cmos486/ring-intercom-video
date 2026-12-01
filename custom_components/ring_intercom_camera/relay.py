"""Single-consumer relay that makes the intercom usable by HomeKit.

HomeKit Bridge does not speak WebRTC: it runs ``ffmpeg -i <stream_source>``
and re-streams the result to Apple Home. The intercom only offers WebRTC, and
only one WebRTC session at a time carries picture (see session.py), so a
second, independent consumer is not an option. Everything that is not a
browser peer therefore has to share ONE Ring session.

Topology (all loopback, nothing is exposed to the LAN)::

    Ring <--WebRTC-- go2rtc (own process) --RTSP--> HomeKit ffmpeg
                        |  ^                   \\--JPEG--> snapshots
         WHEP POST      v  |  SDP answer
                    WhepServer --> RingWebRtcStream (python-ring-doorbell)

go2rtc is the binary Home Assistant already ships (``shutil.which`` finds it,
exactly like the core ``go2rtc`` integration). It is started as a private
second instance so the integration never touches the core-managed one. go2rtc
pulls Ring through its ``webrtc:`` (WHEP) source: it POSTs an SDP offer to
our local endpoint, we forward it to Ring over the signaling code this
integration already uses, and answer with Ring's SDP. go2rtc multiplexes any
number of RTSP/JPEG consumers onto that one producer.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import logging
import re
import secrets
import shutil
import socket
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from io import BytesIO
from typing import TYPE_CHECKING, Any

from .session import LiveSessionTracker

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

RELAY_HOST = "127.0.0.1"
SESSION_PREFIX = "relay:"
STREAM_PREFIX = "intercom_"

ANSWER_TIMEOUT = 15.0  # Ring wake-up + cloud round trip
LATE_CANDIDATE_WINDOW = 0.4  # trailing ICE candidates after the answer
START_TIMEOUT = 15.0  # go2rtc API must answer within this
IDLE_GRACE = 10.0  # no consumer for this long -> release Ring
IDLE_POLL = 3.0
RESTART_BACKOFF = (2.0, 5.0, 15.0, 60.0)
STABLE_RUN_SECONDS = 60.0
TERMINATE_TIMEOUT = 5.0

SNAPSHOT_MIN_BRIGHTNESS = 12.0  # mean luma (0-255) below this is "no picture"


class RelayError(Exception):
    """The relay could not serve a request."""


def stream_name(device_api_id: int) -> str:
    """Return the go2rtc stream name for a device."""
    return f"{STREAM_PREFIX}{device_api_id}"


def go2rtc_config(
    *, rtsp_port: int, api_port: int, webrtc_port: int, api_password: str
) -> str:
    """Return the JSON config for the private go2rtc instance.

    Only the modules that are needed are enabled, every listener is bound to
    loopback, and the API requires credentials even from localhost.
    """
    return json.dumps(
        {
            "app": {"modules": ["api", "exec", "ffmpeg", "mjpeg", "rtsp", "webrtc"]},
            "log": {"format": "text", "level": "info"},
            "api": {
                "listen": f"{RELAY_HOST}:{api_port}",
                "username": "ring",
                "password": api_password,
                "local_auth": True,
                "allow_paths": ["/api", "/api/frame.jpeg", "/api/streams"],
            },
            "exec": {"allow_paths": ["ffmpeg"]},
            "rtsp": {"listen": f"{RELAY_HOST}:{rtsp_port}"},
            "webrtc": {"listen": f"{RELAY_HOST}:{webrtc_port}"},
        }
    )


def offer_sends_audio(offer_sdp: str) -> bool:
    """Return True if the browser offer wants to SEND audio (microphone).

    Two-way audio needs the browser to be Ring's direct peer, so those
    sessions can never be served from the shared relay. A missing direction
    attribute means sendrecv per RFC 3264.
    """
    sections = re.split(r"(?m)^(?=m=)", offer_sdp)
    for section in sections:
        if not section.startswith("m=audio"):
            continue
        direction = re.search(
            r"(?m)^a=(sendrecv|sendonly|recvonly|inactive)\s*$", section
        )
        return direction is None or direction.group(1) in ("sendrecv", "sendonly")
    return False


def merge_candidates(answer: str, candidates: list[tuple[int, str]]) -> str:
    """Add ICE candidates that arrived after the answer into the SDP.

    WHEP has no trickle channel here: go2rtc needs every candidate inside the
    answer. Ring normally already includes them; this only adds stragglers.
    """
    for mline_index, candidate in candidates:
        line = candidate if candidate.startswith("a=") else f"a={candidate}"
        if line in answer:
            continue
        marker = f"a=mid:{mline_index}"
        if marker in answer:
            answer = answer.replace(marker, f"{line}\r\n{marker}", 1)
    return answer


def mean_brightness(jpeg: bytes) -> float:
    """Return the mean luma of a JPEG on a 0-255 scale (blocking)."""
    from PIL import Image  # noqa: PLC0415

    with Image.open(BytesIO(jpeg)) as image:
        average = image.convert("L").resize((1, 1), Image.Resampling.BOX)
        pixel = average.getpixel((0, 0))
    return float(pixel) if isinstance(pixel, (int, float)) else 0.0


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((RELAY_HOST, 0))
        return sock.getsockname()[1]


@dataclass
class _RelaySession:
    """One Ring session owned by the relay (go2rtc is the peer)."""

    session_id: str
    stream: Any

    @property
    def tracker_id(self) -> str:
        return SESSION_PREFIX + self.session_id


class RingRelay:
    """Owns the private go2rtc process, the WHEP endpoint and Ring sessions."""

    def __init__(
        self,
        hass: HomeAssistant,
        get_tracker: Callable[[int], LiveSessionTracker],
    ) -> None:
        """Initialize the relay (nothing is started yet)."""
        self._hass = hass
        self._get_tracker = get_tracker
        self._devices: dict[int, Any] = {}
        self._sessions: dict[int, _RelaySession] = {}
        self._idle_since: dict[int, float] = {}
        self._token = secrets.token_urlsafe(24)
        self._api_password = secrets.token_urlsafe(24)
        self._ports: dict[str, int] = {}
        self._binary: str | None = None
        self._proc: asyncio.subprocess.Process | None = None
        self._tasks: list[asyncio.Task] = []
        self._runner: Any = None
        self._whep_port = 0
        self._stopping = False
        self._ready = False

    @property
    def ready(self) -> bool:
        """Return True when go2rtc is up and streams are registered."""
        return self._ready

    def rtsp_url(self, device_api_id: int) -> str:
        """Return the local RTSP URL HomeKit's ffmpeg can read."""
        return f"rtsp://{RELAY_HOST}:{self._ports['rtsp']}/{stream_name(device_api_id)}"

    async def async_setup(self) -> bool:
        """Start the WHEP endpoint and the go2rtc supervisor.

        Returns False (relay disabled, integration unchanged) when the go2rtc
        binary is not available.
        """
        self._binary = await self._hass.async_add_executor_job(
            shutil.which, "go2rtc"
        )
        if not self._binary:
            _LOGGER.warning(
                "go2rtc binary not found: HomeKit/RTSP relay disabled. "
                "Live view in Home Assistant is unaffected"
            )
            return False
        self._ports = {
            "rtsp": _free_port(),
            "api": _free_port(),
            "webrtc": _free_port(),
        }
        await self._async_start_whep_server()
        self._tasks.append(
            self._hass.async_create_background_task(
                self._supervise(), "ring_intercom_camera.go2rtc"
            )
        )
        self._tasks.append(
            self._hass.async_create_background_task(
                self._watch_idle(), "ring_intercom_camera.relay_idle"
            )
        )
        return True

    async def async_stop(self, *_: Any) -> None:
        """Stop everything; safe to call more than once."""
        self._stopping = True
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._tasks.clear()
        await self.async_close_all_sessions()
        await self._async_terminate()
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
        self._ready = False

    async def async_register_device(self, device: Any) -> None:
        """Make a device available as a go2rtc stream."""
        self._devices[device.device_api_id] = device
        if self._ready:
            await self._async_put_stream(device.device_api_id)

    async def async_unregister_device(self, device_api_id: int) -> None:
        """Forget a device and release its Ring session."""
        self._devices.pop(device_api_id, None)
        await self.async_close_device(device_api_id)

    async def async_get_jpeg(self, device_api_id: int) -> bytes | None:
        """Grab one frame from the shared stream (opens the relay if idle)."""
        try:
            status, body = await self._api_request(
                "GET",
                "/api/frame.jpeg",
                {"src": stream_name(device_api_id)},
                timeout=20,
            )
        except (OSError, TimeoutError, RelayError) as err:
            _LOGGER.debug("Relay snapshot failed: %s", err)
            return None
        return body if status == 200 and isinstance(body, bytes) and body else None

    async def async_handle_offer(
        self, device_api_id: int, offer_sdp: str
    ) -> tuple[str, str]:
        """Forward a go2rtc WHEP offer to Ring. Returns (session_id, answer)."""
        device = self._devices.get(device_api_id)
        if device is None:
            raise RelayError(f"Unknown device {device_api_id}")

        # go2rtc only re-offers after dropping its previous producer.
        await self.async_close_device(device_api_id)

        tracker = self._get_tracker(device_api_id)
        if tracker.direct_active:
            _LOGGER.warning(
                "Relay session starting while %d live view session(s) hold the "
                "intercom's single capture path: the relayed picture will be "
                "black until they close",
                tracker.direct_count,
            )

        loop = asyncio.get_running_loop()
        answer_future: asyncio.Future[str] = loop.create_future()
        late: list[tuple[int, str]] = []
        session_id = uuid.uuid4().hex

        def on_message(message: Any) -> None:
            if message.error_code:
                if not answer_future.done():
                    answer_future.set_exception(
                        RelayError(f"Ring closed: {message.error_message}")
                    )
            elif message.answer:
                if not answer_future.done():
                    answer_future.set_result(message.answer)
            elif message.candidate:
                late.append((message.sdp_m_line_index or 0, message.candidate))

        async def on_close() -> None:
            # Called from inside the stream's reader task; see __init__.py
            # (#6) for why read_task must be detached before returning.
            if stream.read_task is asyncio.current_task():
                stream.read_task = None
            self._forget(device_api_id, session_id)

        stream = self._create_stream(device, on_message, on_close)
        session = _RelaySession(session_id, stream)
        self._sessions[device_api_id] = session
        tracker.add(session.tracker_id)
        try:
            await stream.generate(offer_sdp)
            answer = await asyncio.wait_for(answer_future, ANSWER_TIMEOUT)
            await asyncio.sleep(LATE_CANDIDATE_WINDOW)
        except BaseException:
            await self._close_session(device_api_id, session)
            raise
        return session_id, merge_candidates(answer, late)

    async def async_close_session(self, device_api_id: int, session_id: str) -> None:
        """Close a specific relay session (WHEP DELETE)."""
        session = self._sessions.get(device_api_id)
        if session and session.session_id == session_id:
            await self._close_session(device_api_id, session)

    async def async_close_device(self, device_api_id: int) -> None:
        """Close whatever relay session a device has."""
        if session := self._sessions.get(device_api_id):
            await self._close_session(device_api_id, session)

    async def async_close_all_sessions(self) -> None:
        """Close every relay session."""
        for device_api_id in list(self._sessions):
            await self.async_close_device(device_api_id)

    async def async_release_if_idle(self, device_api_id: int) -> bool:
        """Free the capture path for a browser if no relay consumer needs it.

        Returns True when the path is free for a direct session.
        """
        if device_api_id not in self._sessions:
            return True
        if await self._consumer_count(device_api_id) == 0:
            await self.async_close_device(device_api_id)
            return True
        _LOGGER.warning(
            "A relay consumer (HomeKit, snapshot or shared viewer) is using the "
            "intercom: this live view will show no picture until it stops"
        )
        return False

    def _create_stream(
        self,
        device: Any,
        on_message: Callable[[Any], None],
        on_close: Callable[[], Any],
    ) -> Any:
        from ring_doorbell.webrtcstream import RingWebRtcStream  # noqa: PLC0415

        return RingWebRtcStream(
            device._ring,  # noqa: SLF001
            device.device_api_id,
            on_message_callback=on_message,
            keep_alive_timeout=None,
            on_close_callback=on_close,
        )

    def _forget(self, device_api_id: int, session_id: str) -> None:
        session = self._sessions.get(device_api_id)
        if session and session.session_id == session_id:
            del self._sessions[device_api_id]
            self._idle_since.pop(device_api_id, None)
            self._get_tracker(device_api_id).discard(session.tracker_id)

    async def _close_session(self, device_api_id: int, session: _RelaySession) -> None:
        self._forget(device_api_id, session.session_id)
        with contextlib.suppress(Exception):
            await session.stream.close()

    async def _consumer_count(self, device_api_id: int) -> int | None:
        try:
            status, body = await self._api_request(
                "GET", "/api/streams", {"src": stream_name(device_api_id)}
            )
        except (OSError, TimeoutError, RelayError):
            return None
        if status != 200 or not isinstance(body, dict):
            return None
        return len(body.get("consumers") or [])

    async def _watch_idle(self) -> None:
        """Release Ring when go2rtc has no consumers left.

        go2rtc drops its producer on its own, but Ring keeps the session (and
        the single capture path) until told otherwise.
        """
        while True:
            await asyncio.sleep(IDLE_POLL)
            for device_api_id in list(self._sessions):
                count = await self._consumer_count(device_api_id)
                if count is None:
                    continue
                if count > 0:
                    self._idle_since.pop(device_api_id, None)
                    continue
                since = self._idle_since.setdefault(device_api_id, time.monotonic())
                if time.monotonic() - since >= IDLE_GRACE:
                    _LOGGER.debug("Relay idle, releasing Ring session")
                    await self.async_close_device(device_api_id)

    async def _supervise(self) -> None:
        attempt = 0
        while not self._stopping:
            started = time.monotonic()
            try:
                await self._run_once()
            except OSError:
                _LOGGER.exception("Could not start go2rtc")
            if self._stopping:
                return
            if time.monotonic() - started > STABLE_RUN_SECONDS:
                attempt = 0
            delay = RESTART_BACKOFF[min(attempt, len(RESTART_BACKOFF) - 1)]
            attempt += 1
            _LOGGER.warning("go2rtc relay stopped; restarting in %.0fs", delay)
            await asyncio.sleep(delay)

    async def _run_once(self) -> None:
        assert self._binary  # noqa: S101
        config = go2rtc_config(
            rtsp_port=self._ports["rtsp"],
            api_port=self._ports["api"],
            webrtc_port=self._ports["webrtc"],
            api_password=self._api_password,
        )
        proc = await asyncio.create_subprocess_exec(
            self._binary,
            "-c",
            config,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        self._proc = proc
        log_task = asyncio.create_task(self._pump_logs(proc))
        try:
            if await self._wait_api(proc):
                for device_api_id in list(self._devices):
                    await self._async_put_stream(device_api_id)
                self._ready = True
                _LOGGER.info("go2rtc relay ready (rtsp %s)", self._ports["rtsp"])
            await proc.wait()
        finally:
            self._ready = False
            await self.async_close_all_sessions()
            await self._async_terminate()
            log_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await log_task

    async def _wait_api(self, proc: asyncio.subprocess.Process) -> bool:
        deadline = time.monotonic() + START_TIMEOUT
        while proc.returncode is None and time.monotonic() < deadline:
            try:
                _, writer = await asyncio.open_connection(
                    RELAY_HOST, self._ports["api"]
                )
            except OSError:
                await asyncio.sleep(0.25)
                continue
            writer.close()
            return True
        return False

    async def _pump_logs(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stdout  # noqa: S101
        async for line in proc.stdout:
            _LOGGER.debug("go2rtc: %s", line.decode(errors="replace").rstrip())

    async def _async_terminate(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None or proc.returncode is not None:
            return
        proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), TERMINATE_TIMEOUT)
        except TimeoutError:
            proc.kill()
            await proc.wait()

    async def _async_put_stream(self, device_api_id: int) -> None:
        source = (
            f"webrtc:http://{RELAY_HOST}:{self._whep_port}"
            f"/whep/{self._token}/{device_api_id}"
        )
        try:
            status, _ = await self._api_request(
                "PUT",
                "/api/streams",
                {"name": stream_name(device_api_id), "src": source},
            )
        except (OSError, TimeoutError, RelayError):
            _LOGGER.exception("Could not register stream in go2rtc")
            return
        if status != 200:
            _LOGGER.error("go2rtc refused the stream registration (HTTP %s)", status)

    async def _api_request(
        self,
        method: str,
        path: str,
        params: dict[str, str],
        *,
        timeout: float = 5,
    ) -> tuple[int, Any]:
        import aiohttp  # noqa: PLC0415
        from homeassistant.helpers.aiohttp_client import (  # noqa: PLC0415
            async_get_clientsession,
        )

        session = async_get_clientsession(self._hass)
        url = f"http://{RELAY_HOST}:{self._ports['api']}{path}"
        try:
            async with session.request(
                method,
                url,
                params=params,
                auth=aiohttp.BasicAuth("ring", self._api_password),
                timeout=aiohttp.ClientTimeout(total=timeout),
            ) as resp:
                if resp.content_type == "application/json":
                    return resp.status, await resp.json()
                return resp.status, await resp.read()
        except aiohttp.ClientError as err:
            raise RelayError(str(err)) from err

    async def _async_start_whep_server(self) -> None:
        """Serve the WHEP endpoint go2rtc pulls from, on loopback only."""
        from aiohttp import web  # noqa: PLC0415

        async def post(request: web.Request) -> web.Response:
            device_api_id = self._authorize(request)
            if device_api_id is None:
                return web.Response(status=404)
            try:
                session_id, answer = await self.async_handle_offer(
                    device_api_id, await request.text()
                )
            except (RelayError, TimeoutError) as err:
                _LOGGER.warning("Relay offer failed: %s", err)
                return web.Response(status=503, text=str(err))
            except Exception:
                _LOGGER.exception("Relay offer failed")
                return web.Response(status=500)
            return web.Response(
                status=201,
                text=answer,
                content_type="application/sdp",
                headers={
                    "Location": f"/whep/{self._token}/{device_api_id}/{session_id}"
                },
            )

        async def delete(request: web.Request) -> web.Response:
            device_api_id = self._authorize(request)
            if device_api_id is None:
                return web.Response(status=404)
            await self.async_close_session(
                device_api_id, request.match_info["session"]
            )
            return web.Response(status=200)

        app = web.Application()
        app.router.add_post("/whep/{token}/{device}", post)
        app.router.add_delete("/whep/{token}/{device}/{session}", delete)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        site = web.TCPSite(self._runner, RELAY_HOST, 0)
        await site.start()
        self._whep_port = self._runner.addresses[0][1]

    def _authorize(self, request: Any) -> int | None:
        token = request.match_info["token"]
        if not hmac.compare_digest(token.encode(), self._token.encode()):
            return None
        try:
            device_api_id = int(request.match_info["device"])
        except ValueError:
            return None
        return device_api_id if device_api_id in self._devices else None
