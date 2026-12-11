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

import asyncio
import logging
import time
from collections.abc import Mapping
from datetime import timedelta
from functools import partial
from typing import Any, TypedDict

import httpx2
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.typing import ConfigType

from .client import FanSyncClient, is_auth_refusal
from .const import (
    CONF_EMAIL,
    CONF_HTTP_TIMEOUT,
    CONF_PASSWORD,
    CONF_VERIFY_SSL,
    CONF_WS_TIMEOUT,
    DEFAULT_FALLBACK_POLL_SECS,
    DEFAULT_HTTP_TIMEOUT_SECS,
    DEFAULT_WS_TIMEOUT_SECS,
    DOMAIN,
    OPTION_FALLBACK_POLL_SECS,
    PLATFORMS,
    entity_unique_id,
    lightless_signal,
    resolve_lightless_devices,
)
from .coordinator import FanSyncCoordinator, assumed_store
from .device_utils import cloud_lightless_devices

_LOGGER = logging.getLogger(__name__)


class FanSyncRuntimeData(TypedDict):
    """Runtime data stored in ConfigEntry.runtime_data."""

    client: FanSyncClient
    coordinator: FanSyncCoordinator
    platforms: list[str]


# Modern type alias for config entry with runtime data
type FanSyncConfigEntry = ConfigEntry[FanSyncRuntimeData]


# Integration is config-entry only (no YAML config)
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


def _remove_lightless_light_entities(hass: HomeAssistant, lightless: set[str]) -> None:
    """Remove registered light entities for devices the user marked lightless.

    Otherwise the previously-created light entity lingers in the registry and HA
    shows a "no longer provided by the integration" orphan warning.
    """
    if not lightless:
        return
    ent_reg = er.async_get(hass)
    for device_id in lightless:
        for suffix in ("light", "up_light"):
            entity_id = ent_reg.async_get_entity_id(
                "light", DOMAIN, entity_unique_id(device_id, suffix)
            )
            if not entity_id:
                continue
            ent_reg.async_remove(entity_id)
            if _LOGGER.isEnabledFor(logging.DEBUG):
                _LOGGER.debug("removed hidden light entity %s (device marked lightless)", entity_id)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    return True


def _poll_interval(options: Mapping[str, Any]) -> timedelta | None:
    """The fallback polling interval the options ask for; None turns polling off."""
    secs = int(options.get(OPTION_FALLBACK_POLL_SECS, DEFAULT_FALLBACK_POLL_SECS))
    return timedelta(seconds=secs) if secs else None


def _timeouts(entry: ConfigEntry) -> tuple[float, float]:
    """The HTTP and WebSocket timeouts in force: options, then setup data, then defaults."""
    http = entry.options.get(CONF_HTTP_TIMEOUT, entry.data.get(CONF_HTTP_TIMEOUT))
    ws = entry.options.get(CONF_WS_TIMEOUT, entry.data.get(CONF_WS_TIMEOUT))
    return (
        DEFAULT_HTTP_TIMEOUT_SECS if http is None else http,
        DEFAULT_WS_TIMEOUT_SECS if ws is None else ws,
    )


async def _async_connect(client: FanSyncClient) -> None:
    """Connect for setup, turning each failure into what Home Assistant acts on."""
    try:
        await client.async_connect()
    except httpx2.HTTPStatusError as err:
        if is_auth_refusal(err):
            raise ConfigEntryAuthFailed(
                "Authentication failed. Please re-enter your FanSync credentials."
            ) from err
        _LOGGER.warning("FanSync setup HTTP error (%s); retrying", err.response.status_code)
        raise ConfigEntryNotReady from err
    except (
        httpx2.ConnectError,
        httpx2.TimeoutException,
        TimeoutError,
        OSError,
        RuntimeError,
    ) as err:
        _LOGGER.warning("FanSync setup connect failed (%s); retrying", type(err).__name__)
        if _LOGGER.isEnabledFor(logging.DEBUG):
            _LOGGER.debug("FanSync setup connect failed details: %s", err)
        raise ConfigEntryNotReady from err


async def _async_first_refresh(client: FanSyncClient, coordinator: FanSyncCoordinator) -> None:
    """Read every device once, without letting a slow or failed read stop setup."""
    timeout_s = client.ws_timeout_seconds()
    started = time.monotonic()
    try:
        await asyncio.wait_for(coordinator.async_config_entry_first_refresh(), timeout_s)
    except Exception as exc:  # pragma: no cover
        # Whatever the first read ran into, the entities are created anyway and
        # fill in from the next push or poll (see "Entities follow what a
        # device reports" in AGENTS.md).
        _LOGGER.info(
            "Initial refresh deferred (%s); entities will update via push or next poll",
            type(exc).__name__,
        )
        return
    if _LOGGER.isEnabledFor(logging.DEBUG):
        _LOGGER.debug(
            "initial refresh complete ms=%.0f devices=%d",
            (time.monotonic() - started) * 1000,
            len(coordinator.data or {}),
        )


class _OptionsApplier:
    """Applies an options change to a running entry, without reloading it."""

    def __init__(
        self,
        client: FanSyncClient,
        coordinator: FanSyncCoordinator,
        entry: ConfigEntry,
        cloud_lightless: set[str],
    ) -> None:
        self._client = client
        self._coordinator = coordinator
        # Devices the cloud itself marks lightless (properties.hideLightDimmer,
        # see issue #199), joined with the user's per-device option.
        self._cloud_lightless = cloud_lightless
        self.lightless = self._resolve_lightless(entry)
        # What the client was last given, so an unrelated options change does
        # not hand it the same timeouts again.
        self._applied_timeouts = _timeouts(entry)

    def _resolve_lightless(self, entry: ConfigEntry) -> set[str]:
        known = self._client.device_ids
        return resolve_lightless_devices(entry.options, known) | self._cloud_lightless

    async def async_apply(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        # Changing which devices are lightless adds/removes Light entities in
        # place (light.py listens) and refreshes the per-fan switches.
        lightless = self._resolve_lightless(entry)
        if lightless != self.lightless:
            self.lightless = lightless
            async_dispatcher_send(hass, lightless_signal(entry.entry_id), lightless)

        interval = _poll_interval(entry.options)
        if interval != self._coordinator.update_interval:
            if _LOGGER.isEnabledFor(logging.DEBUG):
                _LOGGER.debug(
                    "interval changed old=%s new=%s", self._coordinator.update_interval, interval
                )
            self._coordinator.update_interval = interval

        timeouts = _timeouts(entry)
        if timeouts != self._applied_timeouts:
            self._client.apply_timeouts(*timeouts)
            self._applied_timeouts = timeouts


async def async_setup_entry(hass: HomeAssistant, entry: FanSyncConfigEntry) -> bool:
    # Build and store a shared client+coordinator for platforms to reuse. A
    # timeout that was never set is passed as None, for the client to default.
    client = FanSyncClient(
        hass,
        entry.data[CONF_EMAIL],
        entry.data[CONF_PASSWORD],
        entry.data.get(CONF_VERIFY_SSL, True),
        http_timeout_s=entry.options.get(CONF_HTTP_TIMEOUT, entry.data.get(CONF_HTTP_TIMEOUT)),
        ws_timeout_s=entry.options.get(CONF_WS_TIMEOUT, entry.data.get(CONF_WS_TIMEOUT)),
    )
    setup_complete = False
    try:
        await _async_connect(client)
        coordinator = FanSyncCoordinator(hass, client, entry)
        await coordinator.async_load_assumed()
        coordinator.update_interval = _poll_interval(entry.options)
        if coordinator.update_interval is not None:
            _LOGGER.info(
                "FanSync fallback polling enabled interval=%ss",
                int(coordinator.update_interval.total_seconds()),
            )

        client.set_status_callback(coordinator.async_handle_push)
        # A password changed while Home Assistant is running is first seen by
        # the background reconnect. Starting the flow twice is harmless: Home
        # Assistant keeps one reauthentication flow per entry.
        client.set_auth_failed_callback(partial(entry.async_start_reauth, hass))
        await _async_first_refresh(client, coordinator)

        # Users can hide a phantom light on lightless fans that still report a
        # light channel; this is per-device (see resolve_lightless_devices).
        device_ids = client.device_ids
        options = _OptionsApplier(
            client, coordinator, entry, cloud_lightless_devices(client, device_ids)
        )
        # Remove any previously-registered light entities for now-lightless
        # devices so HA doesn't leave an orphaned "no longer provided" entity.
        _remove_lightless_light_entities(hass, options.lightless)

        # All platforms always load. The light platform creates entities only
        # for lit devices and adds/removes them in place when the lightless set
        # changes, so toggling "Light installed" never reloads the entry.
        platforms = list(PLATFORMS)
        entry.runtime_data = FanSyncRuntimeData(
            client=client,
            coordinator=coordinator,
            platforms=platforms,
        )
        # Removed again on unload, and by Home Assistant if setup fails from
        # here on: the entry object outlives a reload, so a listener left on it
        # would keep acting for a client that has been disconnected.
        entry.async_on_unload(entry.add_update_listener(options.async_apply))

        await hass.config_entries.async_forward_entry_setups(entry, platforms)

        # Update device registry now that entities (and their device entries) exist
        # This ensures device metadata (model, firmware, MAC) is visible in UI
        coordinator.update_device_registry(device_ids)

        _LOGGER.info("FanSync connected: %d device(s)", len(device_ids))
        if _LOGGER.isEnabledFor(logging.DEBUG):
            _LOGGER.debug("connected device_ids=%s", device_ids)
        setup_complete = True
        return True
    finally:
        if not setup_complete:
            try:
                delattr(entry, "runtime_data")
            except AttributeError:
                pass
            try:
                await client.async_disconnect()
            except Exception as exc:
                # Cleanup must not replace the error that failed the setup.
                if _LOGGER.isEnabledFor(logging.DEBUG):
                    _LOGGER.debug("setup cleanup failed: %s", exc)


async def async_unload_entry(hass: HomeAssistant, entry: FanSyncConfigEntry) -> bool:
    """Unload a config entry."""
    runtime_data: FanSyncRuntimeData = entry.runtime_data
    platforms = runtime_data["platforms"]
    unloaded = await hass.config_entries.async_unload_platforms(entry, platforms)
    if unloaded:
        await runtime_data["coordinator"].async_flush_assumed()
        await runtime_data["client"].async_disconnect()
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: FanSyncConfigEntry) -> None:
    """Delete what the integration stored for an entry that is being removed."""
    await assumed_store(hass, entry.entry_id).async_remove()


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: FanSyncConfigEntry, device_entry: dr.DeviceEntry
) -> bool:
    """Allow deleting a device the account no longer lists.

    Implementing this is what makes Home Assistant show "Delete device" on the
    device page. A fan removed from the Fanimation account (sold, or left at a
    previous house) otherwise lingers in the registry with no entities and no
    way to remove it short of deleting the whole integration entry. Devices the
    account still lists are refused; they would be recreated on the next setup.
    """
    runtime = getattr(entry, "runtime_data", None)
    if not runtime:
        return False
    known = set(runtime["client"].device_ids)
    ours = {ident for domain, ident in device_entry.identifiers if domain == DOMAIN}
    return not (ours & known)
