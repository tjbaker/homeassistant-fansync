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

"""A login refused during a background reconnect starts reauthentication."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry
from websockets.exceptions import ConnectionClosedError
from websockets.protocol import State

from custom_components.fansync.client import FanSyncClient
from tests.fakes import FakeFanSyncClient

CONNECT = "custom_components.fansync.client.websockets.connect"


def _closed_socket() -> MagicMock:
    ws = MagicMock()
    ws.state = State.CLOSED
    ws.close = AsyncMock()
    ws.recv = AsyncMock(side_effect=ConnectionClosedError(None, None))
    return ws


def _http_answering(status_code: int) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, json={})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def _run_recv_loop_briefly(client: FanSyncClient) -> None:
    client._running = True
    task = asyncio.create_task(client._recv_loop())
    await asyncio.sleep(0.05)
    client._running = False
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


def _client_needing_login(hass: HomeAssistant, http: httpx.AsyncClient) -> FanSyncClient:
    """A client whose socket has closed and whose token is gone."""
    client = FanSyncClient(hass, "e", "p", ws_timeout_s=1)
    client._ws = _closed_socket()
    client._token = None
    client._http = http
    return client


@pytest.mark.parametrize("status_code", [401, 403])
async def test_refused_login_in_background_reconnect_is_reported(
    hass: HomeAssistant, status_code: int
) -> None:
    http = _http_answering(status_code)
    client = _client_needing_login(hass, http)
    reported: list[bool] = []
    client.set_auth_failed_callback(lambda: reported.append(True))

    with patch(CONNECT, new_callable=AsyncMock) as connect:
        await _run_recv_loop_briefly(client)

    assert reported
    connect.assert_not_called()
    await http.aclose()


async def test_server_error_in_background_reconnect_is_not_reported(
    hass: HomeAssistant,
) -> None:
    http = _http_answering(503)
    client = _client_needing_login(hass, http)
    reported: list[bool] = []
    client.set_auth_failed_callback(lambda: reported.append(True))

    with patch(CONNECT, new_callable=AsyncMock):
        await _run_recv_loop_briefly(client)

    assert reported == []
    await http.aclose()


async def test_network_error_in_background_reconnect_is_not_reported(
    hass: HomeAssistant,
) -> None:
    client = FanSyncClient(hass, "e", "p", ws_timeout_s=1)
    client._ws = _closed_socket()
    client._token = "t"
    reported: list[bool] = []
    client.set_auth_failed_callback(lambda: reported.append(True))

    with patch(CONNECT, new_callable=AsyncMock, side_effect=OSError("down")):
        await _run_recv_loop_briefly(client)

    assert reported == []


async def test_refused_login_without_a_callback_does_not_raise(hass: HomeAssistant) -> None:
    http = _http_answering(401)
    client = _client_needing_login(hass, http)

    with patch(CONNECT, new_callable=AsyncMock):
        await _run_recv_loop_briefly(client)

    await http.aclose()


async def test_setup_starts_reauth_when_the_client_reports_a_refused_login(
    hass: HomeAssistant, patch_client: FakeFanSyncClient
) -> None:
    entry = MockConfigEntry(
        domain="fansync",
        title="FanSync",
        data={"email": "u@e.com", "password": "p", "verify_ssl": True},
        # Polling off: nothing but the background reconnect can notice.
        options={"fallback_poll_seconds": 0},
        unique_id="background-reauth",
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    callback: Callable[[], None] | None = patch_client._auth_failed_callback
    assert callback is not None
    assert not hass.config_entries.flow.async_progress_by_handler("fansync")

    callback()
    callback()
    await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress_by_handler("fansync")
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == entry.entry_id
