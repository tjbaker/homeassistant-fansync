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

"""What a diagnostics download gives away, and how readable its numbers are."""

import json
from typing import Any

from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry

from custom_components.fansync.diagnostics import async_get_config_entry_diagnostics
from custom_components.fansync.metrics import ConnectionMetrics
from tests.fakes import FakeFanSyncClient

FIRST = "DC06AAAAAAAAAAAAAAAAAAAA"
SECOND = "DC06BBBBBBBBBBBBBBBBBBBB"


async def _diagnostics(
    hass: HomeAssistant, client: FakeFanSyncClient, entry: MockConfigEntry
) -> dict[str, Any]:
    client.device_ids = [FIRST, SECOND]
    client.device_id = FIRST
    client.metadata = {
        FIRST: {"device": FIRST, "owner": "someone@example.com", "role": "owner"},
        SECOND: {"device": SECOND, "owner": "someone@example.com", "role": "owner"},
    }
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, options={"lightless_devices": [SECOND]})
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await client.async_set({"H00": 1}, device_id=SECOND)
    return await async_get_config_entry_diagnostics(hass, entry)


async def test_device_ids_are_replaced_by_stable_aliases(
    hass: HomeAssistant, patch_client: FakeFanSyncClient, mock_config_entry: MockConfigEntry
) -> None:
    """Diagnostics get pasted into public issues; a cloud device id must not be in them."""
    diag = await _diagnostics(hass, patch_client, mock_config_entry)

    text = json.dumps(diag)
    assert FIRST not in text
    assert SECOND not in text
    # One device reads as one device everywhere: as a list item, as a key, as a value.
    assert diag["device_ids"] == ["device_1", "device_2"]
    assert set(diag["coordinator"]["status_snapshot"]) == {"device_1", "device_2"}
    assert diag["device_metadata"]["device_2"]["device"] == "device_2"
    assert diag["config_entry"]["options"]["lightless_devices"] == ["device_2"]
    # The account is still redacted the way it was.
    assert diag["device_metadata"]["device_1"]["owner"] == "**REDACTED**"


def test_metric_latencies_are_rounded() -> None:
    """A microsecond-precise latency is only noise in a download people read."""
    metrics = ConnectionMetrics()
    metrics.record_command(success=True, latency_ms=327.10395799999503)

    assert metrics.to_dict()["recent_latencies"] == [327.1]
