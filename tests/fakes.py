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

"""Test doubles shared by test modules."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from custom_components.fansync.const import DEFAULT_WS_TIMEOUT_SECS
from custom_components.fansync.metrics import ConnectionMetrics


class FakeFanSyncClient:
    """A stand-in for FanSyncClient with the whole surface the integration uses.

    The integration calls these members without checking that they exist, as
    it does on the real client. A test that needs different behavior
    subclasses this and overrides what it cares about; a double written from
    scratch has to provide every member below.

    By default it is one device that applies and reports every write.
    """

    def __init__(self) -> None:
        self.status: dict[str, Any] = {
            "H00": 1,
            "H02": 41,
            "H06": 0,
            "H01": 0,
            "H0B": 0,
            "H0C": 0,
        }
        # The real client has no id before it connects; a fake always has one.
        self.device_id: str = "test-device"
        self._device_ids: list[str] | None = None
        self.profile: dict[str, Any] = {}
        self.metadata: dict[str, dict[str, Any]] = {}
        # The device's own answer to the last write, per device. Empty means
        # no answer has arrived, which is what the real client reports until
        # the second acknowledgement comes in.
        self.device_acks: dict[str, str] = {}
        self.last_push_monotonic: float | None = None
        # What the physical fan is doing, for doubles of a fan that applies a
        # write without reporting it. Nothing in the integration reads this.
        self.fan_is_on = True
        self.metrics = ConnectionMetrics()
        self._status_callback: Callable[[str, dict[str, Any]], None] | None = None
        self._auth_failed_callback: Callable[[], None] | None = None

    @property
    def device_ids(self) -> list[str]:
        """The listed devices, or the single ``device_id`` when none were listed."""
        if self._device_ids:
            return list(self._device_ids)
        return [d for d in [self.device_id] if d]

    @device_ids.setter
    def device_ids(self, value: list[str]) -> None:
        self._device_ids = list(value)

    async def async_connect(self) -> None:
        return None

    async def async_disconnect(self) -> None:
        return None

    async def async_get_status(self, device_id: str | None = None) -> dict[str, Any]:
        if device_id is None or device_id == self.device_id:
            return self.status
        return {}

    async def async_set(self, data: dict[str, int], *, device_id: str | None = None) -> None:
        self.status.update(data)

    def last_device_ack(self, device_id: str) -> str | None:
        return self.device_acks.get(device_id)

    def device_profile(self, device_id: str) -> dict[str, Any]:
        return self.profile

    def device_metadata(self, device_id: str) -> dict[str, Any]:
        return dict(self.metadata.get(device_id, {}))

    def set_status_callback(self, callback: Callable[[str, dict[str, Any]], None]) -> None:
        self._status_callback = callback

    def push_status(self, device_id: str, status: dict[str, Any]) -> None:
        """Deliver a push the way the real client's receive loop does."""
        assert self._status_callback is not None, "the integration has not registered yet"
        self._status_callback(device_id, status)

    def set_auth_failed_callback(self, callback: Callable[[], None]) -> None:
        self._auth_failed_callback = callback

    def ws_timeout_seconds(self) -> int:
        return int(DEFAULT_WS_TIMEOUT_SECS)

    def apply_timeouts(
        self,
        http_timeout_s: int | float | None = None,
        ws_timeout_s: int | float | None = None,
    ) -> None:
        return None

    def get_diagnostics_data(self) -> dict[str, Any]:
        return {}
