"""Camera platform for Ring Intercom.

Two modes of operation:
1. LIVE STREAM (browser WebRTC) — user opens camera card in Lovelace,
   browser establishes WebRTC peer connection directly to Ring.
   This entity acts as signaling bridge only.

2. SNAPSHOT (server-side WebRTC) — camera.snapshot service or
   async_camera_image() triggers a server-side WebRTC connection
   using aiortc, captures a stabilized video frame, returns JPEG.
   Works from automations without needing a browser open.

Two device kinds are supported:
- intercom_handset_video: both modes.
- intercom_handset_audio: live stream only (two-way audio). The device has
  no camera, so mode 2 is disabled — see _audio_only below. The entity is
  still a camera because HA's WebRTC signaling relay is a camera-platform
  feature; there is no audio-only entity type to carry it.
"""

from __future__ import annotations

import asyncio
import logging
import time
from io import BytesIO
from typing import Any

from ring_doorbell.webrtcstream import RingWebRtcMessage
from webrtc_models import RTCIceCandidateInit

from homeassistant.components.camera import (
    Camera,
    CameraEntityFeature,
    WebRTCAnswer,
    WebRTCCandidate,
    WebRTCError,
    WebRTCSendMessage,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType

try:
    # Home Assistant's native two-way audio ("Start talking" in the camera
    # dialog) reads this capability. It only exists in recent Core versions;
    # older ones neither know nor need it, so the import is optional.
    from homeassistant.components.camera import CameraEntityCapabilities
except ImportError:  # pragma: no cover - exercised only on older Home Assistant
    CameraEntityCapabilities = None  # type: ignore[assignment,misc]

_LOGGER = logging.getLogger(__name__)

# Server-side snapshot capture settings
SNAPSHOT_MAX_FRAMES = 75         # Max frames to examine (~3s at 25fps)
SNAPSHOT_BRIGHTNESS_THRESHOLD = 25  # Min brightness to consider "real" video
SNAPSHOT_STABILIZE_FRAMES = 5    # Consecutive bright frames before capture
SNAPSHOT_CACHE_SECONDS = 10      # Don't re-capture within this window

# Ring intercom kinds that expose WebRTC live view. Both speak the exact same
# signaling protocol; the audio kind simply has no video track.
KIND_VIDEO = "intercom_handset_video"
KIND_AUDIO = "intercom_handset_audio"
SUPPORTED_KINDS = (KIND_VIDEO, KIND_AUDIO)


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Set up Ring Intercom camera entities."""
    ring_entries = hass.config_entries.async_entries("ring")
    if not ring_entries:
        _LOGGER.warning("Ring integration not configured")
        return

    entities = []
    for entry in ring_entries:
        ring_data = getattr(entry, "runtime_data", None)
        if ring_data is None:
            continue

        try:
            devices = ring_data.devices
            for device in devices.other:
                if device.kind in SUPPORTED_KINDS:
                    _LOGGER.info(
                        "Found Ring Intercom (%s): %s (id: %s)",
                        device.kind, device.name, device.device_api_id,
                    )
                    entities.append(RingIntercomCamera(device))
        except Exception:
            _LOGGER.exception("Error discovering Ring Intercom devices")

    if entities:
        async_add_entities(entities)
        _LOGGER.info("Added %d Ring Intercom camera(s)", len(entities))
    else:
        _LOGGER.info("No Ring Intercom devices found")


class RingIntercomCamera(Camera):
    """WebRTC live-stream camera + server-side snapshot for Ring Intercom."""

    def __init__(self, device) -> None:
        """Initialize the camera."""
        super().__init__()
        self._device = device
        self._audio_only = device.kind == KIND_AUDIO
        self._device_id = device.device_api_id
        self._attr_name = f"{device.name} Camera"
        self._attr_unique_id = f"ring_intercom_camera_{device.device_api_id}"
        self._attr_brand = "Ring"
        self._attr_model = "Intercom Audio" if self._audio_only else "Intercom Video"
        self._attr_supported_features = CameraEntityFeature.STREAM
        if CameraEntityCapabilities is not None:
            # Ring live view sessions are full duplex: the intercom plays the
            # audio track the client puts in its WebRTC offer. This entity only
            # relays the SDP/ICE exchange, so declaring the capability is all
            # Home Assistant needs to offer "Start talking".
            self._attr_camera_entity_capabilities = CameraEntityCapabilities(
                two_way_audio=True
            )

        # Snapshot cache
        self._last_image: bytes | None = None
        self._last_image_time: float = 0
        self._capturing: bool = False

    def _live_device(self):
        """Return the current RingOther instance even after ring config entry reloads."""
        hass = self.hass
        if hass is not None:
            for entry in hass.config_entries.async_entries("ring"):
                ring_data = getattr(entry, "runtime_data", None)
                if ring_data is None:
                    continue
                for dev in getattr(getattr(ring_data, "devices", None), "other", ()):
                    if dev.device_api_id == self._device_id:
                        self._device = dev
                        return dev
        return self._device

    @property
    def is_recording(self) -> bool:
        return False

    @property
    def motion_detection_enabled(self) -> bool:
        return False

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "device_id": self._device.device_api_id,
            "device_kind": self._device.kind,
            "stream_method": "webrtc_native",
            # The companion card reads this to drop the video element and
            # render an audio-only intercom UI.
            "audio_only": self._audio_only,
            "last_snapshot": self._last_image_time or None,
        }

    # ---- Snapshot (server-side WebRTC capture) ----

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """Capture a snapshot via server-side WebRTC.

        Returns cached image if recent, otherwise starts a new
        WebRTC session with aiortc to grab a stabilized frame.
        """
        # Audio-only intercoms have no camera. Bail out before touching Ring:
        # HA calls this on every entity-picture refresh, and each call would
        # otherwise open a live session and block for the full frame timeout
        # (SNAPSHOT_MAX_FRAMES / the 10s track.recv timeout) waiting for a
        # video track that never arrives.
        if self._audio_only:
            return None

        # Return cache if fresh
        if (
            self._last_image
            and (time.time() - self._last_image_time) < SNAPSHOT_CACHE_SECONDS
        ):
            return self._last_image

        # Avoid concurrent captures
        if self._capturing:
            return self._last_image

        self._capturing = True
        try:
            image = await self._capture_snapshot()
            if image and len(image) > 500:
                self._last_image = image
                self._last_image_time = time.time()
                _LOGGER.debug(
                    "Snapshot captured for %s (%d bytes)",
                    self._device.name, len(image),
                )
        except Exception:
            _LOGGER.exception("Snapshot capture failed for %s", self._device.name)
        finally:
            self._capturing = False

        return self._last_image

    async def _capture_snapshot(self) -> bytes | None:
        """Server-side WebRTC snapshot using aiortc.

        aiortc is deliberately NOT a manifest requirement: aiortc 1.15.0 pins
        PyAV < 18 while HA 2026.10 pins av==19.0.0, and an unresolvable
        requirement makes HA refuse to load the whole integration — live view
        included. Restore it in the manifest once aiortc ships a release that
        accepts av 19 (aiortc PR #1447). Until then snapshots are skipped when
        aiortc isn't importable; it is never auto-installed at runtime.
        """
        try:
            from aiortc import RTCPeerConnection, RTCSessionDescription
        except ImportError:
            _LOGGER.error(
                "aiortc not available — server-side snapshot capture is "
                "disabled (native WebRTC live streaming works without it). "
                "aiortc 1.15.0 is incompatible with the PyAV shipped by Home "
                "Assistant 2026.10+; snapshots will return once aiortc "
                "supports av 19."
            )
            return None

        from ring_doorbell.const import (
            APP_API_URI,
            RTC_STREAMING_TICKET_ENDPOINT,
            RTC_STREAMING_WEB_SOCKET_ENDPOINT,
        )

        import json
        import uuid

        from homeassistant.util.ssl import client_context

        from websockets.asyncio.client import connect as ws_connect

        # 1. Get signaling ticket
        device = self._live_device()
        try:
            resp = await device._ring.async_query(
                RTC_STREAMING_TICKET_ENDPOINT,
                method="POST",
                base_uri=APP_API_URI,
            )
            ticket = resp.json()["ticket"]
        except Exception:
            _LOGGER.debug("Failed to get WebRTC ticket", exc_info=True)
            return None

        # 2. Setup peer connection
        pc = RTCPeerConnection()
        snapshot_data: dict[str, bytes | None] = {"image": None}
        capture_done = asyncio.Event()

        @pc.on("track")
        async def on_track(track):
            if track.kind != "video":
                return

            frame_count = 0
            best_frame = None
            best_brightness = 0.0
            bright_streak = 0
            prev_brightness = 0.0

            try:
                while frame_count < SNAPSHOT_MAX_FRAMES:
                    frame = await asyncio.wait_for(track.recv(), timeout=10)
                    frame_count += 1

                    img = frame.to_image()
                    w, h = img.size
                    # Sample 9 points for brightness
                    points = [
                        (w // 4, h // 4), (w // 2, h // 4), (3 * w // 4, h // 4),
                        (w // 4, h // 2), (w // 2, h // 2), (3 * w // 4, h // 2),
                        (w // 4, 3 * h // 4), (w // 2, 3 * h // 4), (3 * w // 4, 3 * h // 4),
                    ]
                    total = sum(sum(img.getpixel(p)) / 3 for p in points)
                    brightness = total / len(points)

                    if brightness > best_brightness:
                        best_brightness = brightness
                        best_frame = img

                    # Wait for stabilized frame
                    if brightness > SNAPSHOT_BRIGHTNESS_THRESHOLD:
                        bright_streak += 1
                        if (
                            bright_streak >= SNAPSHOT_STABILIZE_FRAMES
                            and prev_brightness > 0
                            and abs(brightness - prev_brightness)
                            < brightness * 0.15
                        ):
                            best_frame = img
                            break
                    else:
                        bright_streak = 0

                    prev_brightness = brightness

            except asyncio.TimeoutError:
                _LOGGER.debug("Frame timeout after %d frames", frame_count)
            except Exception as exc:
                _LOGGER.debug("Frame capture error: %s", exc)

            if best_frame:
                buf = BytesIO()
                best_frame.save(buf, "JPEG", quality=85)
                snapshot_data["image"] = buf.getvalue()

            capture_done.set()

        pc.addTransceiver("video", direction="recvonly")
        pc.addTransceiver("audio", direction="recvonly")
        offer = await pc.createOffer()
        await pc.setLocalDescription(offer)

        # 3. WebSocket signaling
        ws_uri = RTC_STREAMING_WEB_SOCKET_ENDPOINT.format(uuid.uuid4(), ticket)
        dialog_id = str(uuid.uuid4())
        session_id = None

        # HA's cached client context (certifi CA, hostname check on); building one here blocked the event loop.
        ssl_ctx = client_context()

        try:
            async with ws_connect(
                ws_uri,
                user_agent_header="android:com.ringapp",
                ssl=ssl_ctx,
            ) as ws:
                await ws.send(json.dumps({
                    "method": "live_view",
                    "dialog_id": dialog_id,
                    "body": {
                        "doorbot_id": self._device.device_api_id,
                        "stream_options": {
                            "audio_enabled": False,
                            "video_enabled": True,
                        },
                        "sdp": pc.localDescription.sdp,
                        "type": "offer",
                    },
                }))

                start = time.time()
                while time.time() - start < 20 and not capture_done.is_set():
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=3)
                        msg = json.loads(raw)
                        method = msg.get("method", "")
                        body = msg.get("body", {})

                        if method == "sdp":
                            sdp = body.get("sdp", "")
                            if sdp:
                                await pc.setRemoteDescription(
                                    RTCSessionDescription(
                                        sdp=sdp, type="answer"
                                    )
                                )
                        elif method == "session_created":
                            session_id = body.get("session_id")
                        elif (
                            method == "notification"
                            and body.get("text") == "camera_connected"
                        ):
                            if session_id:
                                await ws.send(json.dumps({
                                    "method": "activate_session",
                                    "dialog_id": dialog_id,
                                    "body": {
                                        "doorbot_id": self._device.device_api_id,
                                        "session_id": session_id,
                                    },
                                }))
                        elif method == "close":
                            break
                    except asyncio.TimeoutError:
                        if capture_done.is_set():
                            break

                # Clean close
                try:
                    await ws.send(json.dumps({
                        "method": "close",
                        "dialog_id": dialog_id,
                        "body": {
                            "session_id": session_id or "",
                            "reason": {"code": 0, "text": ""},
                        },
                    }))
                except Exception:
                    pass

        except Exception:
            _LOGGER.debug("WebRTC signaling error", exc_info=True)
        finally:
            await pc.close()

        return snapshot_data["image"]

    # ---- Live stream (browser WebRTC signaling bridge) ----

    async def async_handle_async_webrtc_offer(
        self, offer_sdp: str, session_id: str, send_message: WebRTCSendMessage
    ) -> None:
        """Handle WebRTC offer from the HA frontend."""
        # Timing instrumentation: measure where the connection-setup
        # seconds go (Ring answer round-trip vs. ICE exchange). Enable
        # with: logger -> custom_components.ring_intercom_camera: debug
        t_start = time.monotonic()
        timing = {"answer": False, "candidate": False}

        def _ms() -> int:
            return int((time.monotonic() - t_start) * 1000)

        def _message_wrapper(ring_msg: RingWebRtcMessage) -> None:
            if ring_msg.error_code:
                msg = ring_msg.error_message or ""
                _LOGGER.debug(
                    "WebRTC %s: error after %dms: %s",
                    session_id, _ms(), msg,
                )
                send_message(WebRTCError(ring_msg.error_code, msg))
            elif ring_msg.answer:
                if not timing["answer"]:
                    timing["answer"] = True
                    _LOGGER.debug(
                        "WebRTC %s: Ring answer received after %dms",
                        session_id, _ms(),
                    )
                send_message(WebRTCAnswer(ring_msg.answer))
            elif ring_msg.candidate:
                if not timing["candidate"]:
                    timing["candidate"] = True
                    _LOGGER.debug(
                        "WebRTC %s: first Ring ICE candidate after %dms",
                        session_id, _ms(),
                    )
                send_message(
                    WebRTCCandidate(
                        RTCIceCandidateInit(
                            ring_msg.candidate,
                            sdp_m_line_index=ring_msg.sdp_m_line_index or 0,
                        )
                    )
                )

        _LOGGER.debug("WebRTC %s: offer received, contacting Ring", session_id)
        await self._live_device().generate_async_webrtc_stream(
            offer_sdp, session_id, _message_wrapper, keep_alive_timeout=None
        )
        _LOGGER.debug(
            "WebRTC %s: generate_async_webrtc_stream returned after %dms",
            session_id, _ms(),
        )

    async def async_on_webrtc_candidate(
        self, session_id: str, candidate: RTCIceCandidateInit
    ) -> None:
        """Forward an ICE candidate from the browser to Ring."""
        if candidate.sdp_m_line_index is None:
            _LOGGER.warning("ICE candidate without sdp_m_line_index, ignoring")
            return
        await self._live_device().on_webrtc_candidate(
            session_id, candidate.candidate, candidate.sdp_m_line_index
        )

    @callback
    def close_webrtc_session(self, session_id: str) -> None:
        """Close a WebRTC session."""
        self._live_device().sync_close_webrtc_stream(session_id)
