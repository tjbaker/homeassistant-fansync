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

"""Two connection cases the client got wrong.

A quiet socket: receive timeouts on an open connection were counted as
reconnects, so diagnostics called an idle connection unstable.

A socket that closes during a send: websockets.ConnectionClosed is not an
OSError, so the send was not retried and the raw exception reached the caller.
"""

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.core import HomeAssistant
from websockets.exceptions import ConnectionClosedError
from websockets.protocol import State

from custom_components.fansync.client import FanSyncClient

CONNECT = "custom_components.fansync.client.websockets.connect"


def _socket(state: State = State.OPEN) -> MagicMock:
    ws = MagicMock()
    ws.state = state
    ws.send = AsyncMock()
    ws.close = AsyncMock()
    ws.recv = AsyncMock()
    return ws


async def _run_recv_loop(client: FanSyncClient, seconds: float) -> None:
    client._running = True
    task = asyncio.create_task(client._recv_loop())
    await asyncio.sleep(seconds)
    client._running = False
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_idle_open_socket_is_not_counted_as_reconnecting(hass: HomeAssistant) -> None:
    client = FanSyncClient(hass, "e", "p", ws_timeout_s=0.01)
    ws = _socket()

    async def _quiet() -> str:
        await asyncio.sleep(3600)
        return ""

    ws.recv = _quiet
    client._ws = ws

    with patch(CONNECT, new_callable=AsyncMock) as connect:
        # Long enough for several rounds of three consecutive timeouts.
        await _run_recv_loop(client, 0.6)

    assert connect.call_count == 0
    assert client.metrics.websocket_reconnects == 0
    assert client._last_reconnect_utc is None
    assert client._ws is ws


async def test_a_real_reconnect_is_still_counted(hass: HomeAssistant) -> None:
    client = FanSyncClient(hass, "e", "p", ws_timeout_s=1)
    client._token = "t"
    old = _socket()

    async def _closed() -> str:
        old.state = State.CLOSED
        raise ConnectionClosedError(None, None)

    old.recv = _closed
    client._ws = old

    new = _socket()
    replies: list[Any] = [TimeoutError(), json.dumps({"status": "ok", "response": "login"})]

    async def _recv() -> str:
        if replies:
            reply = replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply
        await asyncio.sleep(3600)
        return ""

    new.recv = _recv

    with patch(CONNECT, new_callable=AsyncMock, return_value=new) as connect:
        await _run_recv_loop(client, 0.3)

    assert connect.call_count == 1
    assert client.metrics.websocket_reconnects == 1
    assert client._last_reconnect_utc is not None
    assert client._ws is new


def _answer_requests(client: FanSyncClient, ws: MagicMock) -> list[dict[str, Any]]:
    """Make ``ws`` answer every routed request, standing in for the receive loop."""
    sent: list[dict[str, Any]] = []

    async def _send(raw: str) -> None:
        message = json.loads(raw)
        sent.append(message)
        pending = client._pending_requests.get(message["id"])
        if pending is not None:
            pending.set_result({"id": message["id"], "status": "ok", "response": "set"})

    ws.send = AsyncMock(side_effect=_send)
    return sent


async def test_send_on_a_socket_that_just_closed_is_retried(hass: HomeAssistant) -> None:
    client = FanSyncClient(hass, "e", "p", ws_timeout_s=1)
    client._token = "t"
    client._device_id = "dev"
    old = _socket()
    old.send = AsyncMock(side_effect=ConnectionClosedError(None, None))
    client._ws = old

    new = _socket()
    new.recv = AsyncMock(
        side_effect=[TimeoutError(), json.dumps({"status": "ok", "response": "login"})]
    )
    sent = _answer_requests(client, new)

    with patch(CONNECT, new_callable=AsyncMock, return_value=new):
        await client.async_set({"H00": 0}, device_id="dev")

    assert old.send.call_count == 1
    assert [m["request"] for m in sent] == ["login", "set"]
    assert sent[1]["data"] == {"H00": 0}
    assert client._ws is new


async def test_send_that_keeps_closing_fails_as_runtime_error(hass: HomeAssistant) -> None:
    client = FanSyncClient(hass, "e", "p", ws_timeout_s=1)
    client._token = "t"
    client._device_id = "dev"
    old = _socket()
    old.send = AsyncMock(side_effect=ConnectionClosedError(None, None))
    client._ws = old

    new = _socket()
    new.recv = AsyncMock(
        side_effect=[TimeoutError(), json.dumps({"status": "ok", "response": "login"})]
    )

    async def _send(raw: str) -> None:
        if json.loads(raw)["request"] == "set":
            raise ConnectionClosedError(None, None)

    new.send = AsyncMock(side_effect=_send)

    with (
        patch(CONNECT, new_callable=AsyncMock, return_value=new),
        pytest.raises(RuntimeError, match="closed while sending") as raised,
    ):
        await client.async_set({"H00": 0}, device_id="dev")

    assert isinstance(raised.value.__cause__, ConnectionClosedError)
    assert client._pending_requests == {}


async def test_idle_open_socket_is_not_reported_as_a_receive_error(hass: HomeAssistant) -> None:
    client = FanSyncClient(hass, "e", "p", ws_timeout_s=0.01)
    ws = _socket()

    async def _quiet() -> str:
        await asyncio.sleep(3600)
        return ""

    ws.recv = _quiet
    client._ws = ws

    with patch(CONNECT, new_callable=AsyncMock):
        await _run_recv_loop(client, 0.2)

    state = client.get_diagnostics_data()["connection_state"]
    assert state["last_recv_error"] is None
    assert state["last_recv_error_utc"] is None
    assert state["last_recv_idle_utc"] is not None
    assert client.metrics.websocket_errors == 0


async def test_a_closed_socket_is_still_reported_as_a_receive_error(hass: HomeAssistant) -> None:
    client = FanSyncClient(hass, "e", "p", ws_timeout_s=1)
    ws = _socket()

    async def _closed() -> str:
        ws.state = State.CLOSED
        raise ConnectionClosedError(None, None)

    ws.recv = _closed
    client._ws = ws

    # The reconnect that follows fails, so the loop backs off and stays closed.
    with patch(CONNECT, new_callable=AsyncMock, side_effect=OSError("down")):
        await _run_recv_loop(client, 0.05)

    state = client.get_diagnostics_data()["connection_state"]
    assert state["last_recv_error"] == "ConnectionClosedError"
    assert state["last_recv_error_utc"] is not None
    assert state["last_recv_idle_utc"] is None


async def test_receive_errors_on_an_open_socket_do_not_spin(hass: HomeAssistant) -> None:
    """A receive that keeps failing while the socket reports open must yield.

    Before the pause was added this loop never awaited anything that suspends,
    so it starved the event loop: the test hung instead of failing.
    """
    client = FanSyncClient(hass, "e", "p", ws_timeout_s=1)
    ws = _socket()
    calls = 0

    async def _broken() -> str:
        nonlocal calls
        calls += 1
        raise RuntimeError("receive failed")

    ws.recv = _broken
    client._ws = ws

    with patch(CONNECT, new_callable=AsyncMock) as connect:
        await asyncio.wait_for(_run_recv_loop(client, 0.3), timeout=5)

    assert connect.call_count == 0
    assert 1 <= calls <= 10
    assert client.get_diagnostics_data()["connection_state"]["last_recv_error"] == "RuntimeError"
