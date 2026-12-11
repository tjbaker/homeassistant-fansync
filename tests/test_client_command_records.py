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

"""What the client records about each get and set, for diagnostics and metrics."""

import logging
from itertools import chain, repeat
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
import websockets.version
from homeassistant.core import HomeAssistant

from custom_components.fansync.client import FanSyncClient
from custom_components.fansync.const import SLOW_RESPONSE_WARNING_MS

DEVICE = "dev-1"
GET_OK = {"status": "ok", "data": {"status": {"H00": 1}}}
SET_OK = {"status": "ok"}


def _client(hass: HomeAssistant) -> FanSyncClient:
    client = FanSyncClient(hass, "user@example.com", "p")
    client._device_id = DEVICE
    client._device_ids = [DEVICE]
    return client


def _stable(record: dict[str, Any]) -> dict[str, Any]:
    """Drop the two fields that differ on every run, after checking their form."""
    assert isinstance(record["timestamp"], str)
    assert isinstance(record["latency_ms"], float)
    return {k: v for k, v in record.items() if k not in ("timestamp", "latency_ms")}


def _counts(client: FanSyncClient) -> tuple[int, int, int]:
    m = client.metrics
    return m.total_commands, m.failed_commands, m.timed_out_commands


async def test_successful_get_is_recorded(hass: HomeAssistant) -> None:
    client = _client(hass)
    with patch.object(client, "_send_request", AsyncMock(return_value=(GET_OK, 7))):
        assert await client.async_get_status() == {"H00": 1}

    assert [_stable(r) for r in client._command_history] == [
        {"command": "get", "device_id": DEVICE, "keys": [], "success": True, "request_id": 7}
    ]
    assert list(client._last_get_by_device[DEVICE]) == [
        "timestamp",
        "request_id",
        "success",
        "latency_ms",
    ]
    assert _stable(client._last_get_by_device[DEVICE]) == {"request_id": 7, "success": True}
    assert client._last_set_by_device == {}
    assert _counts(client) == (1, 0, 0)


async def test_successful_set_is_recorded(hass: HomeAssistant) -> None:
    client = _client(hass)
    with patch.object(client, "_send_request", AsyncMock(return_value=(SET_OK, 9))):
        await client.async_set({"H02": 50, "H00": 1})

    assert [_stable(r) for r in client._command_history] == [
        {
            "command": "set",
            "device_id": DEVICE,
            "keys": ["H00", "H02"],
            "success": True,
            "request_id": 9,
        }
    ]
    assert list(client._last_set_by_device[DEVICE]) == [
        "timestamp",
        "keys",
        "request_id",
        "success",
        "latency_ms",
    ]
    assert _stable(client._last_set_by_device[DEVICE]) == {
        "keys": ["H00", "H02"],
        "request_id": 9,
        "success": True,
    }
    assert client._last_get_by_device == {}
    assert _counts(client) == (1, 0, 0)


@pytest.mark.parametrize(
    ("failure", "error_type", "counts"),
    [
        pytest.param(TimeoutError("late"), "TimeoutError", (1, 1, 1), id="timeout"),
        pytest.param(RuntimeError("closed"), "RuntimeError", (1, 1, 0), id="error"),
    ],
)
@pytest.mark.parametrize("command", ["get", "set"])
async def test_failed_command_is_recorded_and_raised(
    hass: HomeAssistant,
    command: str,
    failure: Exception,
    error_type: str,
    counts: tuple[int, int, int],
) -> None:
    client = _client(hass)
    with (
        patch.object(client, "_send_request", AsyncMock(side_effect=failure)),
        pytest.raises(type(failure)),
    ):
        if command == "get":
            await client.async_get_status()
        else:
            await client.async_set({"H00": 0})

    keys = [] if command == "get" else ["H00"]
    assert [_stable(r) for r in client._command_history] == [
        {
            "command": command,
            "device_id": DEVICE,
            "keys": keys,
            "success": False,
            "request_id": None,
            "error_type": error_type,
        }
    ]
    last = client._last_get_by_device if command == "get" else client._last_set_by_device
    expected: dict[str, Any] = {"request_id": None, "success": False, "error_type": error_type}
    if command == "set":
        expected["keys"] = keys
    assert _stable(last[DEVICE]) == expected
    assert _counts(client) == counts


async def test_get_without_a_status_is_recorded_as_sent_then_failed(hass: HomeAssistant) -> None:
    """The cloud answered, so the round trip counts; the unusable answer counts too."""
    client = _client(hass)
    reply = {"status": "error", "data": {}}
    with (
        patch.object(client, "_send_request", AsyncMock(return_value=(reply, 3))),
        pytest.raises(RuntimeError, match="missing status payload"),
    ):
        await client.async_get_status()

    assert [(r["success"], r.get("error_type")) for r in client._command_history] == [
        (True, None),
        (False, "RuntimeError"),
    ]
    assert _stable(client._last_get_by_device[DEVICE]) == {
        "request_id": 3,
        "success": False,
        "error_type": "RuntimeError",
    }
    assert _counts(client) == (2, 1, 0)


@pytest.mark.parametrize("command", ["get", "set"])
async def test_slow_reply_is_warned_about_once(
    hass: HomeAssistant, command: str, caplog: pytest.LogCaptureFixture
) -> None:
    client = _client(hass)
    reply = GET_OK if command == "get" else SET_OK
    # The clock reads 100 when the command starts and a slow reply later on every
    # read after that, however many the event loop makes of its own.
    slow = (SLOW_RESPONSE_WARNING_MS + 1000) / 1000
    clock = chain([100.0], repeat(100.0 + slow))
    with (
        patch.object(client, "_send_request", AsyncMock(return_value=(reply, 1))),
        patch("custom_components.fansync.client.time.monotonic", lambda: next(clock)),
        caplog.at_level(logging.WARNING, logger="custom_components.fansync.client"),
    ):
        if command == "get":
            await client.async_get_status()
        else:
            await client.async_set({"H00": 1})

    warnings = [r for r in caplog.records if "Slow response from FanSync cloud" in r.message]
    assert len(warnings) == 1
    assert DEVICE in warnings[0].message


def test_diagnostics_data_reads_nothing_from_disk(hass: HomeAssistant) -> None:
    """Diagnostics are built inside the event loop, so they must not touch the disk.

    Looking the websockets version up in the package metadata scanned
    directories on every download, which Home Assistant reports as a blocking
    call.
    """
    client = _client(hass)
    # importlib.metadata caches its directory scans, so patching os.listdir
    # would not catch a lookup; refuse the lookup itself.
    with patch(
        "importlib.metadata.distribution",
        side_effect=AssertionError("package metadata read in the event loop"),
    ):
        environment = client.get_diagnostics_data()["environment"]

    assert environment["websockets_version"] == websockets.version.version
