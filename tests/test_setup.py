"""Integration setup: options and graceful degradation."""

from __future__ import annotations

import types
from typing import Any

import pytest

from custom_components.ring_intercom_camera import async_setup
from custom_components.ring_intercom_camera import relay as relay_mod
from custom_components.ring_intercom_camera.const import (
    CONF_HOMEKIT_RELAY,
    CONF_SHARE_VIEWERS,
    DATA_OPTIONS,
    DATA_RELAY,
    DOMAIN,
)
from custom_components.ring_intercom_camera.session import LiveSessionTracker

pytestmark = pytest.mark.anyio


def fake_hass() -> Any:
    hass = types.SimpleNamespace(data={}, listeners=[])

    def create_task(coro: Any) -> None:
        if coro is not None:
            coro.close()

    hass.async_create_task = create_task
    hass.bus = types.SimpleNamespace(async_listen_once=lambda *a: hass.listeners.append(a))
    return hass


@pytest.fixture(autouse=True)
def no_patch(monkeypatch: pytest.MonkeyPatch) -> None:
    import custom_components.ring_intercom_camera as pkg

    monkeypatch.setattr(pkg, "_patch_ring_other", lambda: None)


@pytest.mark.parametrize(
    ("config", "relay_on", "share"),
    [
        pytest.param({}, True, False, id="no-section"),
        pytest.param({DOMAIN: None}, True, False, id="bare-key"),
        pytest.param({DOMAIN: {CONF_HOMEKIT_RELAY: False}}, False, False, id="relay-off"),
        pytest.param({DOMAIN: {CONF_SHARE_VIEWERS: True}}, True, True, id="share-on"),
    ],
)
async def test_options_and_relay_wiring(monkeypatch: pytest.MonkeyPatch, config: dict, relay_on: bool, share: bool) -> None:
    created: list[Any] = []

    class StubRelay:
        def __init__(self, hass: Any, get_tracker: Any) -> None:
            created.append(self)

        async def async_setup(self) -> bool:
            return True

        async def async_stop(self, *_: Any) -> None:
            pass

    import custom_components.ring_intercom_camera as pkg

    monkeypatch.setattr(pkg, "RingRelay", StubRelay)
    hass = fake_hass()
    assert await async_setup(hass, config) is True
    assert hass.data[DOMAIN][DATA_OPTIONS][CONF_SHARE_VIEWERS] is share
    assert (DATA_RELAY in hass.data[DOMAIN]) is relay_on
    assert bool(hass.listeners) is relay_on


async def test_missing_go2rtc_leaves_integration_working(monkeypatch: pytest.MonkeyPatch) -> None:
    class NoBinary:
        def __init__(self, hass: Any, get_tracker: Any) -> None:
            pass

        async def async_setup(self) -> bool:
            return False

    import custom_components.ring_intercom_camera as pkg

    monkeypatch.setattr(pkg, "RingRelay", NoBinary)
    hass = fake_hass()
    assert await async_setup(hass, {}) is True
    assert DATA_RELAY not in hass.data[DOMAIN]


def test_tracker_separates_browser_and_relay_sessions() -> None:
    t = LiveSessionTracker()
    t.add("relay:x")
    assert t.active and t.relay_active and not t.direct_active and t.direct_count == 0
    t.add("browser")
    assert t.direct_active and t.count == 2 and t.direct_count == 1
    t.discard("relay:x")
    assert not t.relay_active and t.direct_active
