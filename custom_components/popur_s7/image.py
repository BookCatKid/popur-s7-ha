"""Image entities for Popur pets."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import override
from urllib.parse import urlsplit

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
        self._avatar_key: str | None = None
        self._image_lock = asyncio.Lock()
        self._sync_avatar()

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Update the avatar when the pet profile changes."""
        self._sync_avatar()
        super()._handle_coordinator_update()

    @property
    @override
    def available(self) -> bool:
        """Return whether the pet still exists."""
        return super().available and (
            self.coordinator.data is not None
            and self.pet_id in self.coordinator.data.pets
        )

    @override
    async def async_image(self) -> bytes | None:
        """Fetch the current avatar, even when its profile changes mid-request."""
        async with self._image_lock:
            while True:
                key = self._avatar_key
                url = self.image_url
                try:
                    image = await super().async_image()
                except Exception:
                    if key == self._avatar_key and url == self.image_url:
                        raise
                    # The failed request is obsolete. Try the current profile.
                    continue
                if key == self._avatar_key:
                    if image is not None or url == self.image_url:
                        return image
                else:
                    self._cached_image = None

    def _sync_avatar(self) -> None:
        """Refresh the signed URL but invalidate only when the photo changes."""
        pet = self.coordinator.data.pets.get(self.pet_id) if self.coordinator.data else None
        url = pet.avatar_display if pet else None
        key = None
        if url:
            try:
                parsed = urlsplit(url)
            except ValueError:
                url = None
            else:
                if parsed.scheme in ("http", "https") and parsed.netloc:
                    # The app uploads each new photo under a unique storage path.
                    key = pet.avatar or parsed._replace(query="", fragment="").geturl()
                else:
                    url = None

        self._attr_image_url = url
        if key == self._avatar_key:
            return

        self._avatar_key = key
        self._cached_image = None
        if key is None:
            self._attr_image_last_updated = None
            return

        timestamp = (
            datetime.fromtimestamp(pet.gmt_modified / 1000, UTC)
            if pet.gmt_modified
            else dt_util.utcnow()
        )
        self._attr_image_last_updated = (
            dt_util.utcnow() if timestamp == self._attr_image_last_updated else timestamp
        )
