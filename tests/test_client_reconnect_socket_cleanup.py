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

"""A reconnect whose login fails must close the socket it opened.

The new socket is only stored once login succeeds. A rejected login or a
timeout used to drop it without closing it, one more open connection per
failed attempt, and the receive loop retries for as long as the cloud is down.
"""

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.core import HomeAssistant
from websockets.protocol import State

from custom_components.fansync.client import FanSyncClient

CONNECT = "custom_components.fansync.client.websockets.connect"
NO_GREETING = TimeoutError()


def _client(hass: HomeAssistant) -> FanSyncClient:
    client = FanSyncClient(hass, "e", "p", ws_timeout_s=0.05)
    client._token = "t"
    return client


def _new_socket(*replies: object) -> MagicMock:
    ws = MagicMock()
    ws.state = State.OPEN
    ws.send = AsyncMock()
    ws.close = AsyncMock()
    ws.recv = AsyncMock(side_effect=list(replies))
    return ws


async def test_rejected_login_closes_the_new_socket(hass: HomeAssistant) -> None:
    client = _client(hass)
    ws = _new_socket(NO_GREETING, json.dumps({"status": "error", "response": "login"}))

    with (
        patch(CONNECT, new_callable=AsyncMock, return_value=ws),
        pytest.raises(RuntimeError, match="login failed"),
    ):
        await client._ensure_ws_connected()

    ws.close.assert_awaited_once()
    assert client._ws is None
    assert client._token is None


async def test_login_that_times_out_closes_the_new_socket(hass: HomeAssistant) -> None:
    client = _client(hass)
    ws = _new_socket()
    calls = 0

    async def _recv() -> str:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise NO_GREETING
        await asyncio.sleep(3600)  # the login answer never comes
        return ""

    ws.recv = _recv

    with patch(CONNECT, new_callable=AsyncMock, return_value=ws), pytest.raises(TimeoutError):
        await client._ensure_ws_connected()

    ws.close.assert_awaited_once()
    assert client._ws is None


async def test_send_failure_during_login_closes_the_new_socket(hass: HomeAssistant) -> None:
    client = _client(hass)
    ws = _new_socket(NO_GREETING)
    ws.send = AsyncMock(side_effect=OSError("reset"))

    with patch(CONNECT, new_callable=AsyncMock, return_value=ws), pytest.raises(OSError):
        await client._ensure_ws_connected()

    ws.close.assert_awaited_once()


async def test_close_error_does_not_hide_the_login_error(hass: HomeAssistant) -> None:
    client = _client(hass)
    ws = _new_socket(NO_GREETING, json.dumps({"status": "error"}))
    ws.close = AsyncMock(side_effect=OSError("already gone"))

    with (
        patch(CONNECT, new_callable=AsyncMock, return_value=ws),
        pytest.raises(RuntimeError, match="login failed"),
    ):
        await client._ensure_ws_connected()

    ws.close.assert_awaited_once()


async def test_successful_reconnect_keeps_the_socket_open(hass: HomeAssistant) -> None:
    client = _client(hass)
    ws = _new_socket(NO_GREETING, json.dumps({"status": "ok", "response": "login"}))

    with patch(CONNECT, new_callable=AsyncMock, return_value=ws):
        await client._ensure_ws_connected()

    ws.close.assert_not_awaited()
    assert client._ws is ws
