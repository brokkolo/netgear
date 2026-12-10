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

    hass.services.async_register(DOMAIN, SERVICE_SET_CLIENT_ACCESS, handle, schema=SET_CLIENT_ACCESS_SCHEMA)
