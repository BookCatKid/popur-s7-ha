"""Image entities for Popur pets."""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.image import ImageEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from . import PopurConfigEntry
from .const import DOMAIN
from .entity import PopurPetEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PopurConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    data = entry.runtime_data
    coordinator = data.coordinator

    pet_device = None
    for dev_id in data.clients:
        device = next(
            d for d in data.account_devices if d.device_id == dev_id
        )
        pet_device = pet_device or device

    if pet_device is None:
        return

    # One avatar entity per pet (pets are household-wide, not per
    # device). Pets can show up after setup (added in the app, or the
    # cloud pet fetch failed at the first refresh): add their entity
    # when they appear.
    known_pets: set[int] = set()

    @callback
    def _add_new_pets() -> None:
        if coordinator.data is None:
            return
        new_pets = [p for p in coordinator.data.pets if p not in known_pets]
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
    """The profile photo of one pet, as uploaded in the Popur app.

    The cloud ``m.ha.pet.group.list`` response carries the photo as the
    pet's ``avatarDisplay`` — a pre-signed HTTPS URL the mobile app
    renders — which pypopur exposes as ``Pet.avatar_display``. HA fetches
    it through the image proxy when the entity state is viewed.
    """

    _attr_translation_key = "pet_avatar"

    def __init__(self, coordinator, device, pet_id, via_device_id=None) -> None:
        super().__init__(coordinator, device, pet_id, via_device_id)
        ImageEntity.__init__(self, coordinator.hass)
        self._attr_unique_id = f"pet_{pet_id}_avatar"
        self._sync_avatar()

    @callback
    def _handle_coordinator_update(self) -> None:
        self._sync_avatar()
        super()._handle_coordinator_update()

    def _sync_avatar(self) -> None:
        """Mirror the pet's current avatar URL into the entity state."""
        pet = None
        if self.coordinator.data is not None:
            pet = self.coordinator.data.pets.get(self.pet_id)
            if pet is not None:
                self._attr_device_info["name"] = pet.name
        # Only the typed ``avatar_display`` field is read: this integration
        # requires a pypopur release that parses ``avatarDisplay`` (the
        # re-signed display URL). The relative ``avatar`` path has no host
        # and is never fetchable. The pre-signed URL (X-Amz-Expires=3600)
        # is safe as the image URL because the coordinator refreshes pets
        # every ~10 minutes, well inside the hour of signature validity,
        # and HA re-fetches whenever the URL string changes.
        display = pet.avatar_display if pet is not None else None
        url = (
            display
            if display and display.startswith(("http://", "https://"))
            else None
        )
        if url != self._attr_image_url:
            # HA caches the fetched bytes; a changed URL must drop them.
            self._cached_image = None
        if url is None:
            # No photo: the entity has neither an image nor a state stamp.
            self._attr_image_last_updated = None
        elif url != self._attr_image_url or self._attr_image_last_updated is None:
            # The state is the time the photo changed: the cloud profile
            # timestamp when available, else when the URL was first seen.
            self._attr_image_last_updated = (
                datetime.fromtimestamp(pet.gmt_modified / 1000)
                if pet is not None and pet.gmt_modified
                else dt_util.now()
            )
        self._attr_image_url = url