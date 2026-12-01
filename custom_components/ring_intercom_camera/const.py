"""Constants for the Ring Intercom Camera integration."""

from __future__ import annotations

DOMAIN = "ring_intercom_camera"

# hass.data[DOMAIN] key holding one LiveSessionTracker per device_api_id.
DATA_SESSION_TRACKERS = "session_trackers"

# hass.data[DOMAIN] keys for the optional HomeKit/RTSP relay (see relay.py).
DATA_RELAY = "relay"
DATA_OPTIONS = "options"

CONF_HOMEKIT_RELAY = "homekit_relay"
CONF_SHARE_VIEWERS = "share_viewers"
