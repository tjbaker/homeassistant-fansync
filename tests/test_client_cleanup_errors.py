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

"""Test cleanup error handling during disconnect.

Note on generator pattern for mock side_effect:
When a generator yields an exception instance (e.g., TimeoutError("msg")),
unittest.mock's AsyncMock automatically RAISES that exception instead of
returning it. This is the correct pattern - do NOT change yield to raise
in the generator, as that would exhaust the generator prematurely.
See: https://docs.python.org/3/library/unittest.mock.html#unittest.mock.Mock.side_effect
"""

from __future__ import annotations

from collections.abc import Generator
from typing import Any
import httpx
from unittest.mock import MagicMock
import asyncio
import json
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.core import HomeAssistant

from tests.helpers import mock_http_client
from custom_components.fansync.client import FanSyncClient


def _login_ok() -> str:
    return json.dumps({"status": "ok", "response": "login", "id": 1})


def _lst_device_ok(device_id: str = "id") -> str:
    return json.dumps(
        {"status": "ok", "response": "lst_device", "data": [{"device": device_id}], "id": 2}
    )


@pytest.mark.asyncio
async def test_disconnect_ws_close_exception(
    hass: HomeAssistant, mock_websocket: MagicMock
) -> None:
    """Test that WebSocket close exceptions are handled gracefully during disconnect."""
    client = FanSyncClient(hass, "e", "p")

    with (
        patch(
            "custom_components.fansync.client.get_async_client",
            return_value=mock_http_client(),
        ) as http_cls,
        patch(
            "custom_components.fansync.client.websockets.connect", new_callable=AsyncMock
        ) as ws_connect,
    ):
        http_inst = http_cls.return_value
        http_inst.post.return_value = type(
            "R", (), {"raise_for_status": lambda self: None, "json": lambda self: {"token": "t"}}
        )()

        def recv_generator() -> Generator[Any]:
            yield TimeoutError()  # no server greeting
            yield _login_ok()
            yield _lst_device_ok("id")
            while True:
                yield TimeoutError("timeout")
                yield TimeoutError("timeout")
                yield json.dumps({"status": "ok", "response": "evt", "data": {}})

        mock_websocket.recv.side_effect = recv_generator()
        # Make close() raise an exception
        mock_websocket.close.side_effect = RuntimeError("Close failed")
        ws_connect.return_value = mock_websocket

        await client.async_connect()
        await asyncio.sleep(0.1)  # Let recv loop start

        # Disconnect should handle close exception gracefully
        await client.async_disconnect()

        # Verify client is disconnected despite exception
        assert client._ws is None
        assert client._recv_task is None


@pytest.mark.asyncio
async def test_disconnect_releases_shared_http_client(
    hass: HomeAssistant, mock_websocket: MagicMock
) -> None:
    """Disconnect drops Home Assistant's shared HTTP client without closing it."""
    client = FanSyncClient(hass, "e", "p")

    with (
        patch(
            "custom_components.fansync.client.get_async_client",
            return_value=mock_http_client(),
        ) as http_cls,
        patch(
            "custom_components.fansync.client.websockets.connect", new_callable=AsyncMock
        ) as ws_connect,
    ):
        http_inst = http_cls.return_value
        http_inst.post.return_value = type(
            "R", (), {"raise_for_status": lambda self: None, "json": lambda self: {"token": "t"}}
        )()

        def recv_generator() -> Generator[Any]:
            yield TimeoutError()  # no server greeting
            yield _login_ok()
            yield _lst_device_ok("id")
            while True:
                yield TimeoutError("timeout")
                yield TimeoutError("timeout")
                yield json.dumps({"status": "ok", "response": "evt", "data": {}})

        mock_websocket.recv.side_effect = recv_generator()
        ws_connect.return_value = mock_websocket

        await client.async_connect()

        await client.async_disconnect()

        http_inst.aclose.assert_not_called()
        assert client._http is None
        assert client._ws is None


@pytest.mark.asyncio
async def test_disconnect_both_close_exceptions(
    hass: HomeAssistant, mock_websocket: MagicMock
) -> None:
    """A WebSocket close error does not stop the rest of disconnect."""
    client = FanSyncClient(hass, "e", "p")

    with (
        patch(
            "custom_components.fansync.client.get_async_client",
            return_value=mock_http_client(),
        ) as http_cls,
        patch(
            "custom_components.fansync.client.websockets.connect", new_callable=AsyncMock
        ) as ws_connect,
    ):
        http_inst = http_cls.return_value
        http_inst.post.return_value = type(
            "R", (), {"raise_for_status": lambda self: None, "json": lambda self: {"token": "t"}}
        )()

        def recv_generator() -> Generator[Any]:
            yield TimeoutError()  # no server greeting
            yield _login_ok()
            yield _lst_device_ok("id")
            while True:
                yield TimeoutError("timeout")
                yield TimeoutError("timeout")
                yield json.dumps({"status": "ok", "response": "evt", "data": {}})

        mock_websocket.recv.side_effect = recv_generator()
        mock_websocket.close.side_effect = RuntimeError("WS close failed")
        ws_connect.return_value = mock_websocket

        await client.async_connect()
        await asyncio.sleep(0.1)  # Let recv loop start

        # Disconnect should handle the close exception gracefully
        await client.async_disconnect()

        # Verify client is fully disconnected despite exceptions
        assert client._http is None
        assert client._ws is None
        assert client._recv_task is None


@pytest.mark.asyncio
async def test_disconnect_recv_task_cancel(hass: HomeAssistant, mock_websocket: MagicMock) -> None:
    """Test that recv task is properly cancelled during disconnect."""
    client = FanSyncClient(hass, "e", "p")

    with (
        patch(
            "custom_components.fansync.client.get_async_client",
            return_value=mock_http_client(),
        ) as http_cls,
        patch(
            "custom_components.fansync.client.websockets.connect", new_callable=AsyncMock
        ) as ws_connect,
    ):
        http_inst = http_cls.return_value
        http_inst.post.return_value = type(
            "R", (), {"raise_for_status": lambda self: None, "json": lambda self: {"token": "t"}}
        )()

        def recv_generator() -> Generator[Any]:
            yield TimeoutError()  # no server greeting
            yield _login_ok()
            yield _lst_device_ok("id")
            while True:
                yield TimeoutError("timeout")
                yield TimeoutError("timeout")
                yield json.dumps({"status": "ok", "response": "evt", "data": {}})

        mock_websocket.recv.side_effect = recv_generator()
        ws_connect.return_value = mock_websocket

        await client.async_connect()
        await asyncio.sleep(0.1)  # Let recv loop start

        # Verify task is running
        assert client._recv_task is not None
        assert not client._recv_task.done()

        # Disconnect should cancel the task
        await client.async_disconnect()

        # Verify task was cancelled
        assert client._recv_task is None
