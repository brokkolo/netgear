"""Services of the Netgear WAX integration."""

import re

import aiohttp
import voluptuous as vol
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv, device_registry as dr

from .client_names import normalize_mac
from .const import DOMAIN

SERVICE_SET_CLIENT_ACCESS = "set_client_access"
SET_CLIENT_ACCESS_SCHEMA = vol.Schema({
    vol.Required("device_id"): vol.All(cv.ensure_list, [cv.string]),
    vol.Required("mac_address"): cv.string,
    vol.Required("blocked"): cv.boolean,
    vol.Optional("network", default="main"): vol.In(["main", "guest"]),
})

SERVICE_SET_GUEST_WIFI = "set_guest_wifi"
SET_GUEST_WIFI_SCHEMA = vol.All(
    vol.Schema({
        vol.Required("device_id"): vol.All(cv.ensure_list, [cv.string]),
        vol.Required("band"): vol.In(["2.4GHz", "5GHz"]),
        vol.Optional("name"): cv.string,
        vol.Optional("password"): cv.string,
    }),
    cv.has_at_least_one_key("name", "password"),
)


def _coordinators(hass, device_ids, attribute, message):
    registry = dr.async_get(hass)
    coordinators = []
    for device_id in device_ids:
        device = registry.async_get(device_id)
        found = None
        for entry_id in (device.config_entries if device else ()):
            candidate = hass.data.get(DOMAIN, {}).get(entry_id)
            if getattr(getattr(candidate, "client", None), attribute, False) is True:
                found = candidate
        if found is None:
            raise ServiceValidationError(message)
        coordinators.append(found)
    return coordinators


async def async_set_guest_wifi(hass: HomeAssistant, call: ServiceCall) -> None:
    """Change the guest network name and/or passphrase of one band. Neither value is ever logged."""
    coordinators = _coordinators(hass, call.data["device_id"], "supports_guest_control", "This device cannot change guest Wi-Fi")
    for coordinator in coordinators:
        try:
            async with coordinator._update_lock:
                await coordinator.client.async_set_guest_wifi(call.data["band"], call.data.get("name"), call.data.get("password"))
        except (aiohttp.ClientError, ValueError, TimeoutError) as error:
            raise HomeAssistantError(f"The guest Wi-Fi could not be changed: {error}") from error
        await coordinator.async_request_refresh()


async def async_set_client_access(hass: HomeAssistant, call: ServiceCall) -> None:
    """Block or allow one client on the selected extenders."""
    mac = normalize_mac(call.data["mac_address"])
    if not re.fullmatch(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", mac):
        raise ServiceValidationError("That is not a valid MAC address")
    registry = dr.async_get(hass)
    coordinators = []
    for device_id in call.data["device_id"]:
        device = registry.async_get(device_id)
        found = None
        for entry_id in (device.config_entries if device else ()):
            candidate = hass.data.get(DOMAIN, {}).get(entry_id)
            if getattr(getattr(candidate, "client", None), "supports_client_access", False) is True:
                found = candidate
        if found is None:
            raise ServiceValidationError("This device cannot block clients")
        coordinators.append(found)
    for coordinator in coordinators:
        try:
            async with coordinator._update_lock:
                await coordinator.client.async_set_client_blocked(mac, call.data["blocked"], call.data["network"])
        except (aiohttp.ClientError, ValueError, TimeoutError) as error:
            raise HomeAssistantError(f"The client could not be {'blocked' if call.data['blocked'] else 'allowed'}: {error}") from error
        await coordinator.async_request_refresh()


def async_register_services(hass: HomeAssistant) -> None:
    async def handle(call: ServiceCall) -> None:
        await async_set_client_access(hass, call)

    async def handle_guest(call: ServiceCall) -> None:
        await async_set_guest_wifi(hass, call)

    hass.services.async_register(DOMAIN, SERVICE_SET_CLIENT_ACCESS, handle, schema=SET_CLIENT_ACCESS_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_SET_GUEST_WIFI, handle_guest, schema=SET_GUEST_WIFI_SCHEMA)
