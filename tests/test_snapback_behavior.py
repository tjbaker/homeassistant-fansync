# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2025 Trevor Baker, all rights reserved.
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#   http://www.apache.org/licenses/LICENSE-2.0
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from tests.fakes import FakeFanSyncClient
import time
from unittest.mock import patch

from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry

from custom_components.fansync.const import OPTIMISTIC_GUARD_SEC, pct_to_ha_brightness


class SnapbackClient(FakeFanSyncClient):
    def __init__(self) -> None:
        super().__init__()
        # Provide both fan and light keys in status for initial entity creation
        self.status = {"H00": 1, "H02": 20, "H06": 0, "H01": 0, "H0B": 1, "H0C": 20}
        self.device_ids = ["dev"]
        self.device_id = "dev"
        self._cb: Callable[[str, dict[str, Any]], None] | None = None

    async def async_connect(self) -> None:
        return None

    async def async_disconnect(self) -> None:
        return None

    async def async_get_status(self, device_id: str | None = None) -> dict[str, Any]:
        return dict(self.status)

    async def async_set(self, data: dict[str, int], *, device_id: str | None = None) -> None:
        # Do not call callback here to simulate slow/absent confirm from backend
        # Status remains whatever the coordinator applied optimistically
        self.status.update(data)

    def set_status_callback(self, cb: Callable[[str, dict[str, Any]], None]) -> None:
        self._cb = cb


async def setup(hass: HomeAssistant, client: SnapbackClient) -> None:
    entry = MockConfigEntry(
        domain="fansync",
        title="FanSync",
        data={"email": "u@e.com", "password": "p", "verify_ssl": True},
        unique_id="snapback",
    )
    entry.add_to_hass(hass)
    with patch("custom_components.fansync.FanSyncClient", return_value=client):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()


class _FakeMonotonic:
    """A clock the test moves by assigning ``t``."""

    def __init__(self, base: float) -> None:
        self.t = base

    def __call__(self) -> float:
        return self.t


def make_fake_monotonic(base: float) -> _FakeMonotonic:
    return _FakeMonotonic(base)


async def test_fan_snapback_after_guard_expiry(hass: HomeAssistant) -> None:
    client = SnapbackClient()
    await setup(hass, client)

    base = time.monotonic()
    fake_monotonic = make_fake_monotonic(base)

    # Initiate optimistic change to 55%
    with (
        patch("custom_components.fansync.entity.CONFIRM_INITIAL_DELAY_SEC", 0),
        patch(
            "custom_components.fansync.entity.time.monotonic", side_effect=lambda: fake_monotonic()
        ),
    ):
        await hass.services.async_call(
            "fan",
            "set_percentage",
            {"entity_id": "fan.fansync_fan", "percentage": 55},
            blocking=True,
        )
        # During guard, optimistic state should be shown
        state = hass.states.get("fan.fansync_fan")
        assert state.attributes.get("percentage") == 55

        # Advance time beyond guard window, then push old backend state (20%)
        fake_monotonic.t = base + OPTIMISTIC_GUARD_SEC + 1.0
        if client._cb:
            client._cb(client.device_id, {"H00": 1, "H02": 20, "H06": 0, "H01": 0})
        await hass.async_block_till_done()

        # After guard expiry and a non-confirming update, UI should reflect backend (snap-back)
        state = hass.states.get("fan.fansync_fan")
        assert state.attributes.get("percentage") == 20


async def test_light_snapback_after_guard_expiry(hass: HomeAssistant) -> None:
    client = SnapbackClient()
    await setup(hass, client)

    base = time.monotonic()
    fake_monotonic = make_fake_monotonic(base)

    # Initiate optimistic light on with brightness ~50%
    with (
        patch("custom_components.fansync.entity.CONFIRM_INITIAL_DELAY_SEC", 0),
        patch(
            "custom_components.fansync.entity.time.monotonic", side_effect=lambda: fake_monotonic()
        ),
    ):
        await hass.services.async_call(
            "light",
            "turn_on",
            {"entity_id": "light.fansync_light", "brightness": 128},
            blocking=True,
        )
        state = hass.states.get("light.fansync_light")
        assert state.attributes.get("brightness") is not None

        # Advance beyond guard window and push old brightness (20%)
        fake_monotonic.t = base + OPTIMISTIC_GUARD_SEC + 1.0
        if client._cb:
            client._cb(client.device_id, {"H0B": 1, "H0C": 20})
        await hass.async_block_till_done()

        state = hass.states.get("light.fansync_light")
        assert state.attributes.get("brightness") == pct_to_ha_brightness(20)
