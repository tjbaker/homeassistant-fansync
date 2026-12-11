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

"""Fan writes carry the speed register and nothing that need not change.

Probed live on a Kute60-FD6R1L5:

* {"H02": 100} alone, {"H02": 100, "H00": 1} and {"H02": 100, "H01": 0} each
  produce a device_change push with H02=100, while the former three-register
  {"H00": 1, "H02": 100, "H01": 0} is applied but never reported. So power and
  preset are written only when they differ from what the device reports.
* The fan only reports after a write that contains H02 at all, so power-on,
  direction and preset writes carry the current speed.
* Off is the exception and is always written alone. On a SpitfireV2-FD6R2L5
  (fw 3.6.7) a speed write turns the fan on, so {"H00": 0, "H02": 65} switched
  it off and straight back on (issue #249). The Kute60 applies a bare off but
  does not report it, which is the lesser problem.
"""

from __future__ import annotations

from collections.abc import Generator
from typing import Any
from tests.fakes import FakeFanSyncClient
from unittest.mock import patch

import pytest
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

DOMAIN = "fansync"


@pytest.fixture
def fast_confirm() -> Generator[Any]:
    with (
        patch("custom_components.fansync.entity.CONFIRM_INITIAL_DELAY_SEC", 0),
        patch("custom_components.fansync.entity.CONFIRM_RETRY_DELAY_SEC", 0),
    ):
        yield


async def _setup(hass: HomeAssistant, mock_client: FakeFanSyncClient, unique_id: str) -> list[dict]:
    """Set up the entry and return a list that captures every set payload."""
    writes: list[dict] = []
    original = mock_client.async_set

    async def _capture(data: dict[str, int], *, device_id: str | None = None) -> None:
        writes.append(dict(data))
        await original(data, device_id=device_id)

    mock_client.async_set = _capture
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="FanSync",
        data={"email": "u@e.com", "password": "p", "verify_ssl": False},
        unique_id=unique_id,
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return writes


async def _svc(hass: HomeAssistant, service: str, **data: Any) -> None:
    await hass.services.async_call(
        "fan", service, {"entity_id": "fan.fansync_fan", **data}, blocking=True
    )
    await hass.async_block_till_done()


async def test_speed_change_on_running_normal_fan_writes_speed_only(
    hass: HomeAssistant,
    mock_client: FakeFanSyncClient,
    patch_client: FakeFanSyncClient,
    fast_confirm: None,
) -> None:
    mock_client.status = {"H00": 1, "H02": 50, "H06": 0, "H01": 0, "H0B": 0, "H0C": 0}
    writes = await _setup(hass, mock_client, "min-speed-only")

    await _svc(hass, "set_percentage", percentage=100)

    assert writes == [{"H02": 100}]
    assert mock_client.status["H02"] == 100
    assert hass.states.get("fan.fansync_fan").attributes["percentage"] == 100


async def test_speed_change_on_off_fan_also_writes_power(
    hass: HomeAssistant,
    mock_client: FakeFanSyncClient,
    patch_client: FakeFanSyncClient,
    fast_confirm: None,
) -> None:
    mock_client.status = {"H00": 0, "H02": 50, "H06": 0, "H01": 0, "H0B": 0, "H0C": 0}
    writes = await _setup(hass, mock_client, "min-speed-power")

    await _svc(hass, "set_percentage", percentage=80)

    assert writes == [{"H02": 80, "H00": 1}]
    assert hass.states.get("fan.fansync_fan").state == "on"


async def test_speed_change_in_fresh_air_also_clears_preset(
    hass: HomeAssistant,
    mock_client: FakeFanSyncClient,
    patch_client: FakeFanSyncClient,
    fast_confirm: None,
) -> None:
    mock_client.status = {"H00": 1, "H02": 50, "H06": 0, "H01": 1, "H0B": 0, "H0C": 0}
    writes = await _setup(hass, mock_client, "min-speed-preset")

    await _svc(hass, "set_percentage", percentage=80)

    assert writes == [{"H02": 80, "H01": 0}]
    assert hass.states.get("fan.fansync_fan").attributes["preset_mode"] == "normal"


async def test_turn_on_writes_power_only_when_needed(
    hass: HomeAssistant,
    mock_client: FakeFanSyncClient,
    patch_client: FakeFanSyncClient,
    fast_confirm: None,
) -> None:
    mock_client.status = {"H00": 1, "H02": 50, "H06": 0, "H01": 0, "H0B": 0, "H0C": 0}
    writes = await _setup(hass, mock_client, "min-turn-on")

    # already on: a bare turn_on still writes power, with the current speed so
    # the fan reports
    await _svc(hass, "turn_on")
    assert writes[-1] == {"H00": 1, "H02": 50}

    # already on with a percentage: speed only
    await _svc(hass, "turn_on", percentage=100)
    assert writes[-1] == {"H02": 100}

    # off with a percentage: speed and power
    mock_client.status["H00"] = 0
    mock_client.push_status("test-device", {"H00": 0})
    await hass.async_block_till_done()
    await _svc(hass, "turn_on", percentage=65)
    assert writes[-1] == {"H02": 65, "H00": 1}


async def test_direction_and_preset_write_power_only_when_off(
    hass: HomeAssistant,
    mock_client: FakeFanSyncClient,
    patch_client: FakeFanSyncClient,
    fast_confirm: None,
) -> None:
    mock_client.status = {"H00": 1, "H02": 50, "H06": 0, "H01": 0, "H0B": 0, "H0C": 0}
    writes = await _setup(hass, mock_client, "min-dir-preset")

    await _svc(hass, "set_direction", direction="reverse")
    assert writes[-1] == {"H06": 1, "H02": 50}
    await _svc(hass, "set_preset_mode", preset_mode="fresh_air")
    assert writes[-1] == {"H01": 1, "H02": 50}

    mock_client.status["H00"] = 0
    mock_client.push_status("test-device", {"H00": 0})
    await hass.async_block_till_done()
    await _svc(hass, "set_direction", direction="forward")
    assert writes[-1] == {"H06": 0, "H00": 1, "H02": 50}


async def test_turn_off_writes_power_alone(
    hass: HomeAssistant,
    mock_client: FakeFanSyncClient,
    patch_client: FakeFanSyncClient,
    fast_confirm: None,
) -> None:
    mock_client.status = {"H00": 1, "H02": 65, "H06": 0, "H01": 0, "H0B": 0, "H0C": 0}
    writes = await _setup(hass, mock_client, "min-turn-off")

    await _svc(hass, "turn_off")

    assert writes[-1] == {"H00": 0}
    assert hass.states.get("fan.fansync_fan").state == "off"
    # speed is retained for the next turn_on
    assert mock_client.status["H02"] == 65


async def test_turn_off_stays_off_on_a_fan_that_starts_on_any_speed_write(
    hass: HomeAssistant,
    mock_client: FakeFanSyncClient,
    patch_client: FakeFanSyncClient,
    fast_confirm: None,
) -> None:
    """Issue #249: on a SpitfireV2 a speed write turns the fan on, so an off
    bundled with the current speed switched it off and straight back on."""
    mock_client.status = {"H00": 1, "H02": 65, "H06": 0, "H01": 0, "H0B": 0, "H0C": 0}

    async def _spitfire_set(data: dict[str, int], *, device_id: str | None = None) -> None:
        mock_client.status.update(data)
        if "H02" in data:
            mock_client.status["H00"] = 1  # any speed write starts this fan

    mock_client.async_set = _spitfire_set
    writes = await _setup(hass, mock_client, "min-turn-off-spitfire")

    await _svc(hass, "turn_off")

    assert writes[-1] == {"H00": 0}
    assert mock_client.status["H00"] == 0
    assert hass.states.get("fan.fansync_fan").state == "off"

    # and the usual on path still works on such a fan
    await _svc(hass, "turn_on")
    assert writes[-1] == {"H00": 1, "H02": 65}
    assert hass.states.get("fan.fansync_fan").state == "on"


async def _light(hass: HomeAssistant, service: str, **data: Any) -> None:
    await hass.services.async_call(
        "light", service, {"entity_id": "light.fansync_light", **data}, blocking=True
    )
    await hass.async_block_till_done()


async def test_light_writes_power_only_when_needed(
    hass: HomeAssistant,
    mock_client: FakeFanSyncClient,
    patch_client: FakeFanSyncClient,
    fast_confirm: None,
) -> None:
    # tunable light (H04 on a known preset) so color temperature is writable
    mock_client.status = {"H00": 1, "H02": 50, "H06": 0, "H01": 0, "H0B": 1, "H0C": 50, "H04": 4000}
    writes = await _setup(hass, mock_client, "min-light")

    # already on: brightness only
    await _light(hass, "turn_on", brightness=255)
    assert writes[-1] == {"H0C": 100}

    # already on: color temperature only
    await _light(hass, "turn_on", color_temp_kelvin=3000)
    assert writes[-1] == {"H04": 3000}

    # already on: a bare turn_on still writes power
    await _light(hass, "turn_on")
    assert writes[-1] == {"H0B": 1}

    # off: brightness plus power
    mock_client.status["H0B"] = 0
    mock_client.push_status("test-device", {"H0B": 0})
    await hass.async_block_till_done()
    await _light(hass, "turn_on", brightness=128)
    assert writes[-1] == {"H0C": 50, "H0B": 1}
