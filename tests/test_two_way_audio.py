"""Tests for the native two-way audio capability declaration.

Home Assistant itself is not installed in the test environment, so the few
Core classes the camera module touches are replaced with light stand-ins. What
is under test is this integration's own decision: declare ``two_way_audio`` when
Core knows the capability, and stay silent on older Core versions.
"""

from __future__ import annotations

import dataclasses
import importlib
import sys
import types
from enum import IntFlag
from pathlib import Path
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parents[1]


class _Feature(IntFlag):
    STREAM = 2


class _Camera:
    _attr_camera_entity_capabilities = None

    def __init__(self) -> None:
        pass


@dataclasses.dataclass(frozen=True, kw_only=True)
class _Capabilities:
    two_way_audio: bool = False


def _install_stubs(with_capabilities: bool) -> None:
    """Install stand-in Home Assistant modules, then drop cached imports."""
    camera_mod = types.ModuleType("homeassistant.components.camera")
    camera_mod.Camera = _Camera
    camera_mod.CameraEntityFeature = _Feature
    for name in ("WebRTCAnswer", "WebRTCCandidate", "WebRTCError", "WebRTCSendMessage"):
        setattr(camera_mod, name, MagicMock(name=name))
    if with_capabilities:
        camera_mod.CameraEntityCapabilities = _Capabilities

    stubs = {
        "homeassistant": types.ModuleType("homeassistant"),
        "homeassistant.components": types.ModuleType("homeassistant.components"),
        "homeassistant.components.camera": camera_mod,
        "homeassistant.const": MagicMock(),
        "homeassistant.core": MagicMock(callback=lambda f: f),
        "homeassistant.helpers": types.ModuleType("homeassistant.helpers"),
        "homeassistant.helpers.discovery": MagicMock(),
        "homeassistant.helpers.entity_platform": MagicMock(),
        "homeassistant.helpers.typing": MagicMock(),
        "ring_doorbell": types.ModuleType("ring_doorbell"),
        "ring_doorbell.webrtcstream": MagicMock(),
        "webrtc_models": MagicMock(),
    }
    sys.modules.update(stubs)
    for name in [m for m in sys.modules if m.startswith("custom_components")]:
        del sys.modules[name]


def _load_camera_module(with_capabilities: bool):
    _install_stubs(with_capabilities)
    sys.path.insert(0, str(ROOT))
    try:
        return importlib.import_module("custom_components.ring_intercom_camera.camera")
    finally:
        sys.path.remove(str(ROOT))


def _device() -> MagicMock:
    device = MagicMock()
    device.name = "Front entrance"
    device.device_api_id = 42
    device.kind = "intercom_handset_video"
    return device


def test_declares_two_way_audio_when_core_supports_it() -> None:
    camera = _load_camera_module(with_capabilities=True)
    entity = camera.RingIntercomCamera(MagicMock(), _device())
    assert entity._attr_camera_entity_capabilities == _Capabilities(two_way_audio=True)


def test_stays_compatible_with_core_without_capabilities() -> None:
    camera = _load_camera_module(with_capabilities=False)
    assert camera.CameraEntityCapabilities is None
    entity = camera.RingIntercomCamera(MagicMock(), _device())
    # Falls back to the base class default: no capability is declared.
    assert entity._attr_camera_entity_capabilities is None


def test_live_stream_feature_is_kept() -> None:
    camera = _load_camera_module(with_capabilities=True)
    entity = camera.RingIntercomCamera(MagicMock(), _device())
    assert entity._attr_supported_features & _Feature.STREAM
