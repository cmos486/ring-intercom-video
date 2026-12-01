"""Relay logic: SDP helpers, session ownership, idle release, supervision."""

from __future__ import annotations

import asyncio
import io
import json
import types
from typing import Any

import pytest
from PIL import Image

from custom_components.ring_intercom_camera import relay as relay_mod
from custom_components.ring_intercom_camera.relay import (
    RelayError,
    RingRelay,
    go2rtc_config,
    merge_candidates,
    mean_brightness,
    offer_sends_audio,
    stream_name,
)
from custom_components.ring_intercom_camera.session import LiveSessionTracker

from .conftest import FakeRingMessage

pytestmark = pytest.mark.anyio

OFFER_RECVONLY = "v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=recvonly\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\na=recvonly\r\n"
OFFER_SENDRECV = "v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=recvonly\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\na=sendrecv\r\n"
ANSWER = "v=0\r\nm=video 9 X 96\r\na=mid:0\r\nm=audio 9 X 111\r\na=mid:1\r\n"


class FakeStream:
    """Plays the role of RingWebRtcStream, driven by the test."""

    def __init__(self, on_message: Any, on_close: Any, behaviour: str = "answer") -> None:
        self.on_message = on_message
        self.on_close = on_close
        self.behaviour = behaviour
        self.read_task: Any = "reader"
        self.closed = 0
        self.offer: str | None = None

    async def generate(self, offer: str) -> None:
        self.offer = offer
        if self.behaviour == "answer":
            self.on_message(FakeRingMessage(candidate="candidate:late 1 udp 1 1.2.3.4 5 typ host", sdp_m_line_index=0))
            self.on_message(FakeRingMessage(answer=ANSWER))
        elif self.behaviour == "error":
            self.on_message(FakeRingMessage(error_code="3", error_message="busy"))
        elif self.behaviour == "raise":
            raise RuntimeError("signaling down")
        # "silent": never answers

    async def close(self) -> None:
        self.closed += 1


class Harness:
    def __init__(self, behaviours: list[str] | None = None) -> None:
        self.trackers: dict[int, LiveSessionTracker] = {}
        self.streams: list[FakeStream] = []
        self.behaviours = list(behaviours or [])
        self.consumers: dict[int, int | None] = {}
        self.requests: list[tuple[str, str, dict]] = []
        hass = types.SimpleNamespace()

        async def executor(fn: Any, *args: Any) -> Any:
            return fn(*args)

        hass.async_add_executor_job = executor
        self.relay = RingRelay(hass, lambda i: self.trackers.setdefault(i, LiveSessionTracker()))  # type: ignore[arg-type]
        self.relay._create_stream = self._create_stream  # type: ignore[method-assign]
        self.relay._api_request = self._api_request  # type: ignore[method-assign]
        self.relay._ports = {"rtsp": 18564, "api": 11985, "webrtc": 18565}
        self.api_response: tuple[int, Any] | None = None

    def _create_stream(self, device: Any, on_message: Any, on_close: Any) -> FakeStream:
        behaviour = self.behaviours.pop(0) if self.behaviours else "answer"
        stream = FakeStream(on_message, on_close, behaviour)
        self.streams.append(stream)
        return stream

    async def _api_request(self, method: str, path: str, params: dict, *, timeout: float = 5) -> tuple[int, Any]:
        self.requests.append((method, path, params))
        if self.api_response is not None:
            return self.api_response
        if path == "/api/streams" and method == "GET":
            device_id = int(params["src"].removeprefix("intercom_"))
            count = self.consumers.get(device_id, 1)
            if count is None:
                raise RelayError("unreachable")
            return 200, {"producers": [{}], "consumers": [{}] * count or None}
        return 200, {}

    async def add_device(self, device_id: int = 7) -> None:
        await self.relay.async_register_device(types.SimpleNamespace(device_api_id=device_id))


@pytest.fixture(autouse=True)
def fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(relay_mod, "LATE_CANDIDATE_WINDOW", 0)
    monkeypatch.setattr(relay_mod, "ANSWER_TIMEOUT", 0.2)


def test_config_is_loopback_only_and_authenticated() -> None:
    cfg = json.loads(go2rtc_config(rtsp_port=1, api_port=2, webrtc_port=3, api_password="pw"))
    assert cfg["api"]["listen"] == "127.0.0.1:2"
    assert cfg["rtsp"]["listen"] == "127.0.0.1:1"
    assert cfg["webrtc"]["listen"] == "127.0.0.1:3"
    assert cfg["api"]["password"] == "pw" and cfg["api"]["local_auth"] is True
    assert "hass" not in cfg["app"]["modules"] and "ring" not in cfg["app"]["modules"]


@pytest.mark.parametrize(
    ("sdp", "expected"),
    [
        pytest.param(OFFER_RECVONLY, False, id="listen-only"),
        pytest.param(OFFER_SENDRECV, True, id="microphone"),
        pytest.param("v=0\r\nm=audio 9 X 111\r\na=sendonly\r\n", True, id="sendonly"),
        pytest.param("v=0\r\nm=audio 9 X 111\r\n", True, id="no-direction-defaults-sendrecv"),
        pytest.param("v=0\r\nm=video 9 X 96\r\na=recvonly\r\n", False, id="no-audio"),
    ],
)
def test_offer_sends_audio(sdp: str, expected: bool) -> None:
    assert offer_sends_audio(sdp) is expected


def test_merge_candidates() -> None:
    merged = merge_candidates(ANSWER, [(0, "candidate:a 1 udp 1 1.1.1.1 1 typ host"), (9, "candidate:z")])
    assert "a=candidate:a 1 udp 1 1.1.1.1 1 typ host\r\na=mid:0" in merged
    assert "candidate:z" not in merged
    assert merge_candidates(merged, [(0, "candidate:a 1 udp 1 1.1.1.1 1 typ host")]) == merged


@pytest.mark.parametrize(("color", "dark"), [(0, True), (255, False)])
def test_mean_brightness(color: int, dark: bool) -> None:
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), (color,) * 3).save(buf, "JPEG")
    assert (mean_brightness(buf.getvalue()) < relay_mod.SNAPSHOT_MIN_BRIGHTNESS) is dark


async def test_offer_returns_answer_with_late_candidates_and_tracks_session() -> None:
    h = Harness()
    await h.add_device()
    session_id, answer = await h.relay.async_handle_offer(7, OFFER_RECVONLY)
    tracker = h.trackers[7]
    assert "a=candidate:late 1 udp 1 1.2.3.4 5 typ host\r\na=mid:0" in answer
    assert h.streams[0].offer == OFFER_RECVONLY
    assert tracker.relay_active and not tracker.direct_active
    assert tracker.session_ids == [f"relay:{session_id}"]


async def test_unknown_device_is_rejected() -> None:
    h = Harness()
    with pytest.raises(RelayError):
        await h.relay.async_handle_offer(99, OFFER_RECVONLY)


@pytest.mark.parametrize("behaviour", ["error", "raise", "silent"])
async def test_failed_start_releases_everything(behaviour: str) -> None:
    h = Harness([behaviour])
    await h.add_device()
    with pytest.raises((RelayError, RuntimeError, TimeoutError)):
        await h.relay.async_handle_offer(7, OFFER_RECVONLY)
    assert h.trackers[7].count == 0
    assert h.streams[0].closed == 1
    assert 7 not in h.relay._sessions


async def test_new_offer_replaces_previous_session() -> None:
    h = Harness()
    await h.add_device()
    await h.relay.async_handle_offer(7, OFFER_RECVONLY)
    await h.relay.async_handle_offer(7, OFFER_RECVONLY)
    assert h.streams[0].closed == 1 and h.streams[1].closed == 0
    assert h.trackers[7].count == 1


async def test_concurrent_offers_for_different_devices_are_independent() -> None:
    h = Harness()
    await h.add_device(1)
    await h.add_device(2)
    await asyncio.gather(
        h.relay.async_handle_offer(1, OFFER_RECVONLY),
        h.relay.async_handle_offer(2, OFFER_RECVONLY),
    )
    assert h.trackers[1].count == h.trackers[2].count == 1
    await h.relay.async_close_device(1)
    assert h.trackers[1].count == 0 and h.trackers[2].count == 1


async def test_ring_ending_the_session_cleans_up_and_detaches_reader() -> None:
    h = Harness()
    await h.add_device()
    await h.relay.async_handle_offer(7, OFFER_RECVONLY)
    stream = h.streams[0]
    stream.read_task = asyncio.current_task()
    await stream.on_close()
    assert stream.read_task is None
    assert h.trackers[7].count == 0 and 7 not in h.relay._sessions


async def test_delete_only_closes_matching_session() -> None:
    h = Harness()
    await h.add_device()
    session_id, _ = await h.relay.async_handle_offer(7, OFFER_RECVONLY)
    await h.relay.async_close_session(7, "someone-else")
    assert h.trackers[7].count == 1
    await h.relay.async_close_session(7, session_id)
    assert h.trackers[7].count == 0


@pytest.mark.parametrize(
    ("consumers", "free", "closed"),
    [
        pytest.param(0, True, 1, id="idle-is-released"),
        pytest.param(2, False, 0, id="busy-is-kept"),
        pytest.param(None, False, 0, id="unknown-is-kept"),
    ],
)
async def test_release_if_idle(consumers: int | None, free: bool, closed: int) -> None:
    h = Harness()
    await h.add_device()
    await h.relay.async_handle_offer(7, OFFER_RECVONLY)
    h.consumers[7] = consumers
    assert await h.relay.async_release_if_idle(7) is free
    assert h.streams[0].closed == closed


async def test_release_if_idle_without_session_is_free() -> None:
    h = Harness()
    await h.add_device()
    assert await h.relay.async_release_if_idle(7) is True


async def test_idle_watcher_releases_ring_after_grace(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(relay_mod, "IDLE_POLL", 0.01)
    monkeypatch.setattr(relay_mod, "IDLE_GRACE", 0.03)
    h = Harness()
    await h.add_device()
    await h.relay.async_handle_offer(7, OFFER_RECVONLY)
    h.consumers[7] = 1
    task = asyncio.create_task(h.relay._watch_idle())
    await asyncio.sleep(0.08)
    assert h.trackers[7].count == 1  # a consumer is attached: kept
    h.consumers[7] = 0
    await asyncio.sleep(0.15)
    task.cancel()
    assert h.trackers[7].count == 0 and h.streams[0].closed == 1


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        pytest.param((200, b"\xff\xd8jpeg"), b"\xff\xd8jpeg", id="ok"),
        pytest.param((404, b""), None, id="not-found"),
        pytest.param((200, b""), None, id="empty"),
    ],
)
async def test_get_jpeg(response: tuple[int, Any], expected: bytes | None) -> None:
    h = Harness()
    h.api_response = response
    assert await h.relay.async_get_jpeg(7) == expected
    assert h.requests[0][2] == {"src": stream_name(7)}


async def test_get_jpeg_survives_unreachable_go2rtc() -> None:
    h = Harness()

    async def boom(*a: Any, **k: Any) -> Any:
        raise RelayError("down")

    h.relay._api_request = boom  # type: ignore[method-assign]
    assert await h.relay.async_get_jpeg(7) is None


async def test_setup_without_binary_disables_relay(monkeypatch: pytest.MonkeyPatch) -> None:
    h = Harness()
    monkeypatch.setattr(relay_mod.shutil, "which", lambda name: None)
    assert await h.relay.async_setup() is False
    assert h.relay.ready is False


async def test_run_once_registers_streams_then_cleans_up(monkeypatch: pytest.MonkeyPatch) -> None:
    h = Harness()
    await h.add_device(7)
    h.relay._binary = "/bin/go2rtc"
    exit_proc = asyncio.Event()

    class FakeProc:
        returncode: int | None = None
        stdout = None

        def __init__(self) -> None:
            self.stdout = _EmptyStdout()

        async def wait(self) -> int:
            await exit_proc.wait()
            self.returncode = 1
            return 1

        def terminate(self) -> None:
            exit_proc.set()

    launched: dict[str, Any] = {}

    async def fake_exec(*args: Any, **kwargs: Any) -> FakeProc:
        launched["args"] = args
        return FakeProc()

    async def api_ok(proc: Any) -> bool:
        return True

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    h.relay._wait_api = api_ok  # type: ignore[method-assign]
    task = asyncio.create_task(h.relay._run_once())
    await asyncio.sleep(0.05)
    assert h.relay.ready is True
    assert launched["args"][:2] == ("/bin/go2rtc", "-c")
    put = [r for r in h.requests if r[0] == "PUT"]
    assert put and put[0][2]["name"] == "intercom_7" and put[0][2]["src"].startswith("webrtc:http://127.0.0.1:")
    await h.relay.async_handle_offer(7, OFFER_RECVONLY)
    exit_proc.set()
    await task
    assert h.relay.ready is False and h.trackers[7].count == 0


class _EmptyStdout:
    def __aiter__(self) -> "_EmptyStdout":
        return self

    async def __anext__(self) -> bytes:
        raise StopAsyncIteration


def test_whep_authorization() -> None:
    h = Harness()
    h.relay._devices[7] = object()

    def req(token: str, device: str) -> Any:
        return types.SimpleNamespace(match_info={"token": token, "device": device})

    assert h.relay._authorize(req(h.relay._token, "7")) == 7
    assert h.relay._authorize(req("wrong", "7")) is None
    assert h.relay._authorize(req(h.relay._token, "8")) is None
    assert h.relay._authorize(req(h.relay._token, "x")) is None


def test_rtsp_url_points_to_loopback_stream() -> None:
    h = Harness()
    assert h.relay.rtsp_url(7) == "rtsp://127.0.0.1:18564/intercom_7"
