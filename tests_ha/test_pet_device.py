"""Pet device metadata shared by all pet entities."""

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from pypopur.reads import Pet

from .conftest import PET_ID, FakePopur


@pytest.mark.parametrize("custom_name", [None, "Kitchen cat"])
async def test_pet_rename_preserves_device_and_user_name(
    hass: HomeAssistant, popur: FakePopur, setup_entry, custom_name
) -> None:
    registry = dr.async_get(hass)
    device = registry.async_get_device_by_identifier(
        ("popur_s7", f"pet_{PET_ID}"), setup_entry.entry_id
    )
    assert device.name == "Minou"
    if custom_name:
        registry.async_update_device(device.id, name_by_user=custom_name)

    coordinator = setup_entry.runtime_data.coordinator
    popur.pets = [Pet.from_json({"id": PET_ID, "name": "Mochi"})]
    coordinator._next_cloud_refresh = 0
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    updated = registry.async_get(device.id)
    assert updated.name == "Mochi"
    assert updated.name_by_user == custom_name
