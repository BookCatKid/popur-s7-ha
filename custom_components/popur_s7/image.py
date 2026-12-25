"""Image entities for Popur pets."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import override

from homeassistant.components.image import ImageEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from pypopur.mobile import AccountDevice

from . import PopurConfigEntry
from .const import DOMAIN
from .coordinator import PopurCoordinator
from .entity import PopurPetEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PopurConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up pet avatar entities."""
    data = entry.runtime_data
    coordinator = data.coordinator
    pet_device = next(
        (device for device in data.account_devices if device.device_id in data.clients),
        None,
    )
    if pet_device is None:
        return

    known_pets: set[int] = set()

    @callback
    def _add_new_pets() -> None:
        """Add one image per pet, including pets discovered after setup."""
        if coordinator.data is None:
            return
        new_pets = [pet_id for pet_id in coordinator.data.pets if pet_id not in known_pets]
        if not new_pets:
            return
        known_pets.update(new_pets)
        parent = dr.async_get(hass).async_get_device_by_identifier(
            (DOMAIN, pet_device.device_id), entry.entry_id
        )
        via_device_id = parent.id if parent is not None else None
        async_add_entities(
            PopurPetAvatarImage(coordinator, pet_device, pet_id, via_device_id)
            for pet_id in new_pets
        )

    _add_new_pets()
    entry.async_on_unload(coordinator.async_add_listener(_add_new_pets))


class PopurPetAvatarImage(PopurPetEntity, ImageEntity):
    """The profile photo of a pet."""

    _attr_translation_key = "pet_avatar"

    def __init__(
        self,
        coordinator: PopurCoordinator,
        device: AccountDevice,
        pet_id: int,
        via_device_id: str | None = None,
    ) -> None:
        """Initialize the avatar entity."""
        super().__init__(coordinator, device, pet_id, via_device_id)
        ImageEntity.__init__(self, coordinator.hass, verify_ssl=True)
        self._attr_unique_id = f"pet_{pet_id}_avatar"
        self._sync_avatar()

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Update the avatar when the pet profile changes."""
        self._sync_avatar()
        super()._handle_coordinator_update()

    def _sync_avatar(self) -> None:
        """Update the signed image URL and invalidate the cache when it changes."""
        pet = self.coordinator.data.pets.get(self.pet_id) if self.coordinator.data else None
        if pet is not None:
            self._attr_device_info["name"] = pet.name

        display = pet.avatar_display if pet is not None else None
        url = display if display and display.startswith(("http://", "https://")) else None
        if url == self._attr_image_url:
            return

        self._cached_image = None
        self._attr_image_url = url
        if url is None:
            self._attr_image_last_updated = None
        elif pet is not None and pet.gmt_modified:
            self._attr_image_last_updated = datetime.fromtimestamp(pet.gmt_modified / 1000, UTC)
        else:
            self._attr_image_last_updated = dt_util.utcnow()
