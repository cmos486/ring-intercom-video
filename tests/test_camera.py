"""Camera entity: stream source, snapshots and viewer routing."""

from __future__ import annotations

import types
from typing import Any

import pytest

from custom_components.ring_intercom_camera import camera as camera_mod
from custom_components.ring_intercom_camera.camera import RingIntercomCamera
from custom_components.ring_intercom_camera.const import (
    CONF_SHARE_VIEWERS,
    DATA_OPTIONS,
    DATA_RELAY,
    DOMAIN,
)

from .test_relay import OFFER_RECVONLY, OFFER_SENDRECV

pytestmark = pytest.mark.anyio

GOOD = b"\xff\xd8" + b"g" * 600
BLACK = b"\xff\xd8" + b"b" * 600


class FakeRelay:
    def __init__(self, ready: bool = True, jpeg: bytes | None = GOOD) -> None:
        self.ready = ready
        self.jpeg = jpeg
        self.registered: list[int] = []
        self.unregistered: list[int] = []
        self.released: list[int] = []
        self.jpeg_calls = 0

    def rtsp_url(self, device_id: int) -> str:
        return f"rtsp://127.0.0.1:1/intercom_{device_id}"

    async def async_register_device(self, device: Any) -> None:
        self.registered.append(device.device_api_id)

    async def async_unregister_device(self, device_id: int) -> None:
        self.unregistered.append(device_id)

    async def async_release_if_idle(self, device_id: int) -> bool:
        self.released.append(device_id)
        return True

    async def async_get_jpeg(self, device_id: int) -> bytes | None:
        self.jpeg_calls += 1
        return self.jpeg


class FakeProvider:
    domain = "go2rtc"

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[tuple] = []

    async def async_handle_async_webrtc_offer(self, camera: Any, sdp: str, sid: str, send: Any) -> None:
        if self.fail:
            raise RuntimeError("go2rtc down")
        self.calls.append(("offer", sid))

    async def async_on_webrtc_candidate(self, sid: str, candidate: Any) -> None:
        self.calls.append(("candidate", sid))

    def async_close_session(self, sid: str) -> None:
        self.calls.append(("close", sid))


class FakeDevice:
    device_api_id = 7
    name = "Entrada"
    kind = "intercom_handset_video"

    def __init__(self) -> None:
        self.native_offers: list[str] = []
        self.closed: list[str] = []

    async def generate_async_webrtc_stream(self, sdp: str, sid: str, cb: Any, keep_alive_timeout: Any = None) -> None:
        self.native_offers.append(sid)

    def sync_close_webrtc_stream(self, sid: str) -> None:
        self.closed.append(sid)


def make(relay: FakeRelay | None = None, share: bool = False) -> tuple[RingIntercomCamera, FakeDevice]:
    device = FakeDevice()
    hass = types.SimpleNamespace(data={DOMAIN: {DATA_OPTIONS: {CONF_SHARE_VIEWERS: share}}})
    if relay is not None:
        hass.data[DOMAIN][DATA_RELAY] = relay

    async def executor(fn: Any, *args: Any) -> Any:
        return fn(*args)

    hass.async_add_executor_job = executor
    cam = RingIntercomCamera(hass, device)  # type: ignore[arg-type]
    cam.hass = hass  # type: ignore[assignment]
    return cam, device


@pytest.fixture(autouse=True)
def brightness(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(camera_mod, "mean_brightness", lambda jpeg: 0.0 if jpeg == BLACK else 100.0)


async def test_stream_source_is_none_without_relay_or_before_ready() -> None:
    assert await make(None)[0].stream_source() is None
    assert await make(FakeRelay(ready=False))[0].stream_source() is None


async def test_stream_source_is_local_rtsp_when_relay_ready() -> None:
    cam, _ = make(FakeRelay())
    assert await cam.stream_source() == "rtsp://127.0.0.1:1/intercom_7"


async def test_lifecycle_registers_with_relay_and_calls_super() -> None:
    relay = FakeRelay()
    cam, _ = make(relay)
    await cam.async_added_to_hass()
    await cam.async_will_remove_from_hass()
    assert relay.registered == [7] and relay.unregistered == [7]
    assert cam.base_added and cam.base_removed  # type: ignore[attr-defined]


async def test_snapshot_uses_relay_and_caches() -> None:
    relay = FakeRelay()
    cam, _ = make(relay)
    assert await cam.async_camera_image() == GOOD
    assert await cam.async_camera_image() == GOOD
    assert relay.jpeg_calls == 1  # second call served from the 10 s cache


async def test_black_relay_frame_never_replaces_good_cache() -> None:
    relay = FakeRelay()
    cam, _ = make(relay)
    await cam.async_camera_image()
    cam._last_image_time = 0  # expire the cache
    relay.jpeg = BLACK
    assert await cam.async_camera_image() == GOOD


async def test_black_frame_is_returned_when_there_is_nothing_better() -> None:
    cam, _ = make(FakeRelay(jpeg=BLACK))
    assert await cam.async_camera_image() == BLACK


async def test_snapshot_with_browser_session_serves_cache_and_does_not_touch_relay() -> None:
    relay = FakeRelay()
    cam, _ = make(relay)
    cam._last_image = GOOD
    cam._sessions.add("browser-1")
    assert await cam.async_camera_image() == GOOD
    assert relay.jpeg_calls == 0


async def test_relay_session_does_not_block_snapshots() -> None:
    relay = FakeRelay()
    cam, _ = make(relay)
    cam._sessions.add("relay:abc")
    assert await cam.async_camera_image() == GOOD
    assert relay.jpeg_calls == 1


async def test_snapshot_falls_back_to_aiortc_when_relay_has_no_frame(monkeypatch: pytest.MonkeyPatch) -> None:
    cam, _ = make(FakeRelay(jpeg=None))

    async def aiortc() -> bytes:
        return GOOD

    monkeypatch.setattr(cam, "_capture_snapshot", aiortc)
    assert await cam.async_camera_image() == GOOD


async def test_snapshot_without_relay_keeps_previous_behaviour(monkeypatch: pytest.MonkeyPatch) -> None:
    cam, _ = make(None)

    async def aiortc() -> None:
        return None

    monkeypatch.setattr(cam, "_capture_snapshot", aiortc)
    assert await cam.async_camera_image() is None


async def test_default_offer_is_native_and_frees_an_idle_relay() -> None:
    relay = FakeRelay()
    cam, device = make(relay, share=True)
    await cam.async_handle_async_webrtc_offer(OFFER_SENDRECV, "s1", lambda m: None)
    assert device.native_offers == ["s1"] and relay.released == [7]
    assert cam._sessions.direct_active


async def test_native_offer_works_without_relay() -> None:
    cam, device = make(None)
    await cam.async_handle_async_webrtc_offer(OFFER_RECVONLY, "s1", lambda m: None)
    assert device.native_offers == ["s1"]


@pytest.mark.parametrize(
    ("share", "offer", "shared"),
    [
        pytest.param(False, OFFER_RECVONLY, False, id="option-off"),
        pytest.param(True, OFFER_SENDRECV, False, id="microphone-stays-direct"),
        pytest.param(True, OFFER_RECVONLY, True, id="listen-only-is-shared"),
    ],
)
async def test_viewer_routing(monkeypatch: pytest.MonkeyPatch, share: bool, offer: str, shared: bool) -> None:
    provider = FakeProvider()
    monkeypatch.setattr(camera_mod, "_find_go2rtc_provider", lambda hass: provider)
    cam, device = make(FakeRelay(), share=share)
    await cam.async_handle_async_webrtc_offer(offer, "s1", lambda m: None)
    assert bool(provider.calls) is shared
    assert bool(device.native_offers) is not shared
    assert cam._sessions.direct_active is (not shared)


async def test_shared_session_candidates_and_close_go_to_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = FakeProvider()
    monkeypatch.setattr(camera_mod, "_find_go2rtc_provider", lambda hass: provider)
    cam, device = make(FakeRelay(), share=True)
    await cam.async_handle_async_webrtc_offer(OFFER_RECVONLY, "s1", lambda m: None)
    await cam.async_on_webrtc_candidate("s1", types.SimpleNamespace(sdp_m_line_index=0, candidate="c"))
    cam.close_webrtc_session("s1")
    assert provider.calls == [("offer", "s1"), ("candidate", "s1"), ("close", "s1")]
    assert device.closed == []


async def test_provider_failure_falls_back_to_direct_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(camera_mod, "_find_go2rtc_provider", lambda hass: FakeProvider(fail=True))
    cam, device = make(FakeRelay(), share=True)
    await cam.async_handle_async_webrtc_offer(OFFER_RECVONLY, "s1", lambda m: None)
    assert device.native_offers == ["s1"] and "s1" not in cam._shared_sessions


async def test_no_go2rtc_provider_means_direct_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(camera_mod, "_find_go2rtc_provider", lambda hass: None)
    cam, device = make(FakeRelay(), share=True)
    await cam.async_handle_async_webrtc_offer(OFFER_RECVONLY, "s1", lambda m: None)
    assert device.native_offers == ["s1"]


async def test_native_close_still_releases_ring_session() -> None:
    cam, device = make(FakeRelay())
    await cam.async_handle_async_webrtc_offer(OFFER_SENDRECV, "s1", lambda m: None)
    cam.close_webrtc_session("s1")
    assert device.closed == ["s1"] and not cam._sessions.active
