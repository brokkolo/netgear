"""NetgearBaseEntity class"""
from functools import partial

import aiohttp
from custom_components.netgear_wax import NetgearDataUpdateCoordinator
from homeassistant.const import EntityCategory
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from .const import DOMAIN


class NetgearBaseEntity(CoordinatorEntity):
    """
    NetgearBaseEntity is the base entity for all Netgear entities
    """

    def __init__(self, coordinator: NetgearDataUpdateCoordinator, config_entry):
        super().__init__(coordinator)
        self.config_entry = config_entry
        self._coordinator = coordinator

    # https://developers.home-assistant.io/docs/entity_registry_index
    @property
    def unique_id(self):
        """Return a unique ID to use for this entity."""
        return self._coordinator.get_mac()

    # https://developers.home-assistant.io/docs/device_registry_index
    @property
    def device_info(self):
        return {
            "identifiers": {(DOMAIN, self._coordinator.get_mac())},
            "name": self._coordinator.get_device_name(),
            "model": self._coordinator.get_model(),
            "manufacturer": "Netgear",
            "configuration_url": self._coordinator.get_configuration_url(),
            "sw_version": self._coordinator.get_firmware_version(),
            "serial_number": self._coordinator.get_serial_number() or None,
        }
    # See extra_state_attributes for extra data. CoordinatorEntity keeps
    # should_poll disabled and writes new state after coordinator refreshes.


class StagedSettingEntity:
    """What every entity has in common that only STAGES a change on an original WAX214.

    Nothing goes live until the pending changes are applied (see the Repairs issue). These entities are
    configuration entities and disabled by default: the access point is only asked for what they show
    (``_tracks``, the names of the client's ``track_*`` methods) while one of them is enabled.
    Put it before the platform's entity class.
    """

    _attr_entity_category = EntityCategory.CONFIG
    _attr_entity_registry_enabled_default = False
    _tracks = ("ssids", "pending")  # "pending": the Repairs issue that applies staged changes needs the list
    _stage_error = "The change could not be staged; check the access point and its pending changes before retrying"

    @property
    def extra_state_attributes(self):
        """The profile's current network name. The entity's own name uses the profile number, which never changes."""
        slot = (getattr(self._coordinator.client, "ssid_config", None) or {}).get(getattr(self, "_number", None))
        return {"ssid_name": slot.name} if slot else {}

    def _tracking(self):
        """What to read while enabled: ``(name, *arguments)`` for the client's ``track_<name>`` methods."""
        return [(name,) for name in self._tracks]

    async def async_added_to_hass(self) -> None:
        """Start reading what this entity shows while it is enabled."""
        await super().async_added_to_hass()
        client = self._coordinator.client
        for name, *arguments in self._tracking():
            getattr(client, f"track_{name}")(*arguments)
            untrack = getattr(client, f"untrack_{name}")
            self.async_on_remove(partial(untrack, *arguments) if arguments else untrack)
        await self._coordinator.async_request_refresh()

    async def _stage(self, stage, *args):
        """Stage the change, serialized with refreshes; the client checks the access point's own list."""
        try:
            async with self._coordinator._update_lock:
                await stage(*args)
        except (aiohttp.ClientError, ValueError, TimeoutError) as error:
            raise HomeAssistantError(self._stage_error) from error
        self.async_write_ha_state()
        await self._coordinator.async_request_refresh()
