"""Test harness that runs without a Home Assistant install.

The integration only touches a thin slice of Home Assistant, so the modules it
imports are replaced by minimal fakes (see ``_install_fakes``). Nothing here
exercises real Home Assistant, aiohttp, go2rtc or a Ring device: those are
covered by the manual procedure in docs/homekit-relay.md.
"""

from __future__ import annotations

import sys
import types
from dataclasses import dataclass
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def _module(name: str, **attrs: object) -> types.ModuleType:
    module = types.ModuleType(name)
    module.__dict__.update(attrs)
    sys.modules[name] = module
    return module


class FakeCamera:
    """Stand-in for homeassistant.components.camera.Camera."""

    hass = None

    def __init__(self) -> None:
        pass

    async def async_added_to_hass(self) -> None:
        self.base_added = True

    async def async_will_remove_from_hass(self) -> None:
        self.base_removed = True


@dataclass
class FakeRingMessage:
    answer: str | None = None
    candidate: str | None = None
    sdp_m_line_index: int | None = None
    error_code: str | None = None
    error_message: str | None = None


def _install_fakes() -> None:
    ha = _module("homeassistant")
    ha.__path__ = []  # type: ignore[attr-defined]
    _module("homeassistant.components").__path__ = []  # type: ignore[attr-defined]
    _module(
        "homeassistant.components.camera",
        Camera=FakeCamera,
        CameraEntityFeature=types.SimpleNamespace(STREAM=1),
        WebRTCAnswer=lambda answer: ("answer", answer),
        WebRTCCandidate=lambda c: ("candidate", c),
        WebRTCError=lambda code, msg: ("error", code, msg),
        WebRTCSendMessage=object,
    )
    _module("homeassistant.core", HomeAssistant=object, callback=lambda f: f)
    _module("homeassistant.const", Platform=types.SimpleNamespace(
        CAMERA="camera", BINARY_SENSOR="binary_sensor"), EVENT_HOMEASSISTANT_STOP="stop")
    helpers = _module("homeassistant.helpers")
    helpers.__path__ = []  # type: ignore[attr-defined]
    _module("homeassistant.helpers.entity_platform", AddEntitiesCallback=object)
    _module("homeassistant.helpers.typing", ConfigType=dict, DiscoveryInfoType=dict)
    _module("homeassistant.helpers.config_validation", boolean=bool)
    helpers.discovery = _module(
        "homeassistant.helpers.discovery", async_load_platform=lambda *a, **k: None
    )
    helpers.config_validation = sys.modules["homeassistant.helpers.config_validation"]
    _module("webrtc_models", RTCIceCandidateInit=lambda c, sdp_m_line_index=0: (c, sdp_m_line_index))
    rd = _module("ring_doorbell")
    rd.__path__ = []  # type: ignore[attr-defined]
    _module("ring_doorbell.webrtcstream", RingWebRtcMessage=FakeRingMessage, RingWebRtcStream=object)
    _module(
        "voluptuous",
        Schema=lambda x, **k: x,
        Any=lambda *a: a,
        Optional=lambda k, default=None: k,
        ALLOW_EXTRA=1,
    )


_install_fakes()


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"
