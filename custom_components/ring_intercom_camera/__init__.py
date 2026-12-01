"""Ring Intercom Video Camera integration.

Adds a WebRTC live-stream camera entity for Ring Intercom Video
(intercom_handset_video) devices. The official Ring integration only creates
lock/ding entities for intercoms; this component adds the missing camera.

Optional HomeKit/RTSP relay (relay.py): a private go2rtc instance holds the one
Ring session that is not a browser peer, so HomeKit Bridge (ffmpeg), snapshots
and, opt-in, listen-only viewers can share it. The browser path below is
untouched and stays the default for anything that sends microphone audio.

Architecture:
- Hooks into the existing Ring integration's data/auth
- Monkey-patches RingOther to add WebRTC stream methods (same as RingDoorBell)
- Exposes a native HA WebRTC camera entity (browser does the WebRTC, no aiortc needed)
- When user opens the camera in Lovelace, the browser establishes WebRTC directly
- Exposes a binary_sensor reporting whether a live view is open, because the
  device's single analog capture path allows only one consumer at a time
"""

from __future__ import annotations

import asyncio
import logging

import voluptuous as vol

from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv, discovery

from .const import (
    CONF_HOMEKIT_RELAY,
    CONF_SHARE_VIEWERS,
    DATA_OPTIONS,
    DATA_RELAY,
    DOMAIN,
)
from .relay import RingRelay
from .session import get_session_tracker

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.CAMERA, Platform.BINARY_SENSOR]

# `ring_intercom_camera:` with no body keeps working (value is None).
CONFIG_SCHEMA = vol.Schema(
    {
        DOMAIN: vol.Any(
            None,
            vol.Schema(
                {
                    vol.Optional(CONF_HOMEKIT_RELAY, default=True): cv.boolean,
                    vol.Optional(CONF_SHARE_VIEWERS, default=False): cv.boolean,
                }
            ),
        )
    },
    extra=vol.ALLOW_EXTRA,
)


def _patch_ring_other() -> None:
    """Add WebRTC stream methods to RingOther (intercom) class.

    RingOther doesn't inherit from RingDoorBell so it lacks WebRTC methods,
    even though the intercom_handset_video hardware supports WebRTC live view
    via the exact same signaling protocol.
    """
    from ring_doorbell.other import RingOther
    from ring_doorbell.webrtcstream import RingWebRtcStream

    if hasattr(RingOther, "generate_async_webrtc_stream"):
        return  # Already patched

    def _get_streams(self):
        """Lazy-init _webrtc_streams for already-instantiated objects."""
        if not hasattr(self, "_webrtc_streams"):
            self._webrtc_streams = {}
        return self._webrtc_streams

    async def generate_async_webrtc_stream(self, sdp_offer, session_id,
                                            on_message_callback, *,
                                            keep_alive_timeout=60 * 5):
        streams = _get_streams(self)

        async def _close_callback():
            # Invoked by RingWebRtcStream._close() from inside its own reader
            # task when Ring ends the session. The stream is already closing
            # itself, so only forget it here: calling stream.close() again
            # would make _close() await the reader task from within itself
            # (RuntimeError: Task cannot await on itself) and the close
            # reason would never reach the frontend (#6).
            _get_streams(self).pop(session_id, None)
            # ring-doorbell's _close() then awaits read_task — which is the
            # current task here — and raises the same RuntimeError even
            # without re-entry. Detach it: the reader exits on its own once
            # the websocket is closed.
            if stream.read_task is asyncio.current_task():
                stream.read_task = None

        stream = RingWebRtcStream(
            self._ring,
            self.device_api_id,
            on_message_callback=on_message_callback,
            keep_alive_timeout=keep_alive_timeout,
            on_close_callback=_close_callback,
        )
        streams[session_id] = stream
        await stream.generate(sdp_offer)

    async def on_webrtc_candidate(self, session_id, candidate, multi_line_index):
        streams = _get_streams(self)
        if stream := streams.get(session_id):
            await stream.on_ice_candidate(candidate, multi_line_index)

    async def close_webrtc_stream(self, session_id):
        streams = _get_streams(self)
        stream = streams.pop(session_id, None)
        if stream:
            await stream.close()

    def sync_close_webrtc_stream(self, session_id):
        streams = _get_streams(self)
        stream = streams.pop(session_id, None)
        if stream:
            stream.sync_close()
    RingOther.generate_async_webrtc_stream = generate_async_webrtc_stream
    RingOther.on_webrtc_candidate = on_webrtc_candidate
    RingOther.close_webrtc_stream = close_webrtc_stream
    RingOther.sync_close_webrtc_stream = sync_close_webrtc_stream

    _LOGGER.info("Patched RingOther with WebRTC stream methods")


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Set up the Ring Intercom Camera component from configuration.yaml."""
    hass.data.setdefault(DOMAIN, {})

    _patch_ring_other()

    options = {CONF_HOMEKIT_RELAY: True, CONF_SHARE_VIEWERS: False}
    options.update(config.get(DOMAIN) or {})
    hass.data[DOMAIN][DATA_OPTIONS] = options
    if options[CONF_HOMEKIT_RELAY]:
        relay = RingRelay(hass, lambda device_id: get_session_tracker(hass, device_id))
        if await relay.async_setup():
            hass.data[DOMAIN][DATA_RELAY] = relay
            hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, relay.async_stop)

    # Both platforms look up their per-device LiveSessionTracker from
    # hass.data, so they can be loaded in any order.
    for platform in PLATFORMS:
        hass.async_create_task(
            discovery.async_load_platform(hass, platform, DOMAIN, {}, config)
        )
    return True
