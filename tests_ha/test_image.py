"""Pet avatar image entities: one per pet, URL and timestamp follow the cloud profile.

The entity reads only the typed ``Pet.avatar_display`` field, so the suite
runs against a pypopur that parses ``avatarDisplay`` (the re-signed display
URL); rows below set it through ``Pet.from_json``.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
import respx
from homeassistant.components.image import async_get_image
from homeassistant.components.image.entity import Image
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from pypopur.mobile import AccountDevice
from pypopur.reads import Pet

from .conftest import BASE_TIME_MS, DEV_ID, PET_ID, FakePopur

# A profile with a photo carries it twice (verified against a live account):
# ``avatar`` is a relative storage path with no host, ``avatarDisplay`` the
# pre-signed HTTPS URL the app renders (X-Amz-Expires=3600), re-signed by the
# cloud on every pets() call. Only the display URL is ever fetched.
RELATIVE_AVATAR = "smart/user_res/az/pet/avatar_upload_abc123.jpg"
SIGNED_URL = (
    "https://popur-cdn.example.com/pet/avatar_upload_abc123.jpg"
    "?X-Amz-Expires=3600&X-Amz-Signature=aaa"
)
NEW_SIGNED_URL = (
    "https://popur-cdn.example.com/pet/avatar_upload_abc123.jpg"
    "?X-Amz-Expires=3600&X-Amz-Signature=bbb"
)
NEW_AVATAR = "smart/user_res/az/pet/avatar_upload_def456.jpg"
NEW_AVATAR_URL = (
    "https://popur-cdn.example.com/pet/avatar_upload_def456.jpg"
    "?X-Amz-Expires=3600&X-Amz-Signature=ccc"
)


def _image_entity_id(hass: HomeAssistant, pet_id: int = PET_ID) -> str | None:
    return er.async_get(hass).async_get_entity_id("image", "popur_s7", f"pet_{pet_id}_avatar")


def _image_entity(hass: HomeAssistant, pet_id: int = PET_ID):
    return hass.data["image"].get_entity(_image_entity_id(hass, pet_id))


async def _slow_refresh(hass: HomeAssistant, coordinator) -> None:
    coordinator._next_cloud_refresh = 0
    await coordinator.async_refresh()
    await hass.async_block_till_done()


def _set_profile(
    popur: FakePopur,
    *,
    avatar: str | None = None,
    avatar_display: str | None = None,
    gmt_modified: int | None = None,
) -> None:
    row: dict = {"id": PET_ID, "name": "Minou"}
    if avatar is not None:
        row["avatar"] = avatar
    if avatar_display is not None:
        row["avatarDisplay"] = avatar_display
    if gmt_modified is not None:
        row["gmtModified"] = gmt_modified
    popur.pets = [Pet.from_json(row)]


@pytest.fixture
def no_pets(popur: FakePopur) -> None:
    """No pets at setup: the cloud pet fetch is unavailable on the first
    refresh (the coordinator swallows its errors)."""
    popur.pets = []


@pytest.fixture
def two_boxes(popur: FakePopur) -> None:
    """A second litter box in the same household."""
    popur.account.home_devices = AsyncMock(
        return_value=[
            AccountDevice(device_id=DEV_ID, product_id="p", name="Litter", local_key="k"),
            AccountDevice(device_id="dev456", product_id="p", name="Litter 2", local_key="k"),
        ]
    )


async def test_avatar_entity_created_without_photo(
    hass: HomeAssistant, popur: FakePopur, setup_entry
) -> None:
    """The default pet has no photo: the entity exists but stays empty."""
    entity_id = _image_entity_id(hass)
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNKNOWN
    assert _image_entity(hass).image_url is None


async def test_signed_url_and_timestamp_follow_the_profile(
    hass: HomeAssistant, popur: FakePopur, setup_entry
) -> None:
    """The typed ``avatar_display`` resolves; the relative ``avatar`` path
    is never used."""
    coordinator = setup_entry.runtime_data.coordinator
    _set_profile(
        popur,
        avatar=RELATIVE_AVATAR,
        avatar_display=SIGNED_URL,
        gmt_modified=BASE_TIME_MS,
    )
    await _slow_refresh(hass, coordinator)

    entity = _image_entity(hass)
    assert entity is not None
    assert entity.image_url == SIGNED_URL
    state = hass.states.get(_image_entity_id(hass))
    assert state is not None
    assert state.state == datetime.fromtimestamp(BASE_TIME_MS / 1000, UTC).isoformat()


async def test_avatar_bytes_are_cached_and_refetched(
    hass: HomeAssistant, popur: FakePopur, setup_entry
) -> None:
    coordinator = setup_entry.runtime_data.coordinator
    _set_profile(popur, avatar_display=SIGNED_URL, gmt_modified=BASE_TIME_MS)
    await _slow_refresh(hass, coordinator)
    entity_id = _image_entity_id(hass)

    with respx.mock:
        first = respx.get(SIGNED_URL).respond(
            200, headers={"content-type": "image/jpeg"}, content=b"first"
        )
        updated = respx.get(NEW_AVATAR_URL).respond(
            200, headers={"content-type": "image/jpeg"}, content=b"updated"
        )
        assert (await async_get_image(hass, entity_id)).content == b"first"
        assert (await async_get_image(hass, entity_id)).content == b"first"
        assert first.call_count == 1

        _set_profile(popur, avatar_display=NEW_SIGNED_URL, gmt_modified=BASE_TIME_MS)
        await _slow_refresh(hass, coordinator)
        assert (await async_get_image(hass, entity_id)).content == b"first"

        _set_profile(popur, avatar_display=NEW_AVATAR_URL, gmt_modified=BASE_TIME_MS + 60_000)
        await _slow_refresh(hass, coordinator)
        assert (await async_get_image(hass, entity_id)).content == b"updated"
        assert updated.call_count == 1


async def test_changed_avatar_drops_the_cached_image(
    hass: HomeAssistant, popur: FakePopur, setup_entry
) -> None:
    coordinator = setup_entry.runtime_data.coordinator
    _set_profile(popur, avatar_display=SIGNED_URL, gmt_modified=BASE_TIME_MS)
    await _slow_refresh(hass, coordinator)

    entity = _image_entity(hass)
    # Stand in for HA's fetched-bytes cache.
    entity._cached_image = object()

    _set_profile(
        popur, avatar_display=NEW_AVATAR_URL, gmt_modified=BASE_TIME_MS + 60_000
    )
    await _slow_refresh(hass, coordinator)

    assert entity.image_url == NEW_AVATAR_URL
    assert entity._cached_image is None
    # A new photo moves the state stamp to its profile timestamp.
    assert hass.states.get(_image_entity_id(hass)).state == (
        datetime.fromtimestamp((BASE_TIME_MS + 60_000) / 1000, UTC).isoformat()
    )


async def test_rotating_signature_keeps_the_timestamp(
    hass: HomeAssistant, popur: FakePopur, setup_entry
) -> None:
    """A refreshed signature changes the download URL but not the image."""
    coordinator = setup_entry.runtime_data.coordinator
    _set_profile(popur, avatar_display=SIGNED_URL, gmt_modified=BASE_TIME_MS)
    await _slow_refresh(hass, coordinator)
    first = hass.states.get(_image_entity_id(hass)).state

    entity = _image_entity(hass)
    entity._cached_image = object()
    _set_profile(popur, avatar_display=NEW_SIGNED_URL, gmt_modified=BASE_TIME_MS)
    await _slow_refresh(hass, coordinator)

    assert entity.image_url == NEW_SIGNED_URL
    assert entity._cached_image is not None
    assert hass.states.get(_image_entity_id(hass)).state == first


async def test_unchanged_avatar_keeps_its_cache(
    hass: HomeAssistant, popur: FakePopur, setup_entry
) -> None:
    coordinator = setup_entry.runtime_data.coordinator
    _set_profile(popur, avatar_display=SIGNED_URL, gmt_modified=BASE_TIME_MS)
    await _slow_refresh(hass, coordinator)
    first = hass.states.get(_image_entity_id(hass)).state

    entity = _image_entity(hass)
    entity._cached_image = object()
    # A later refresh without a profile change must not move the state or
    # drop the fetched bytes.
    await _slow_refresh(hass, coordinator)
    assert hass.states.get(_image_entity_id(hass)).state == first
    assert entity._cached_image is not None


async def test_relative_avatar_only_is_ignored(
    hass: HomeAssistant, popur: FakePopur, setup_entry
) -> None:
    """Without ``avatarDisplay`` the relative ``avatar`` path cannot be
    fetched: the entity stays empty instead of failing every image fetch."""
    coordinator = setup_entry.runtime_data.coordinator
    _set_profile(popur, avatar=RELATIVE_AVATAR)
    await _slow_refresh(hass, coordinator)

    entity = _image_entity(hass)
    assert entity is not None
    assert entity.image_url is None
    assert hass.states.get(_image_entity_id(hass)).state == STATE_UNKNOWN


async def test_non_http_avatar_display_is_ignored(
    hass: HomeAssistant, popur: FakePopur, setup_entry
) -> None:
    """A ``avatarDisplay`` that is not a URL (e.g. a bare storage path) is
    rejected by the http(s) guard instead of failing every fetch."""
    coordinator = setup_entry.runtime_data.coordinator
    _set_profile(popur, avatar_display=RELATIVE_AVATAR)
    await _slow_refresh(hass, coordinator)

    entity = _image_entity(hass)
    assert entity is not None
    assert entity.image_url is None
    assert hass.states.get(_image_entity_id(hass)).state == STATE_UNKNOWN


async def test_removed_avatar_empties_the_entity(
    hass: HomeAssistant, popur: FakePopur, setup_entry
) -> None:
    coordinator = setup_entry.runtime_data.coordinator
    _set_profile(popur, avatar_display=SIGNED_URL, gmt_modified=BASE_TIME_MS)
    await _slow_refresh(hass, coordinator)

    _set_profile(popur, gmt_modified=BASE_TIME_MS)
    await _slow_refresh(hass, coordinator)

    entity = _image_entity(hass)
    assert entity.image_url is None
    assert hass.states.get(_image_entity_id(hass)).state == STATE_UNKNOWN


async def test_pet_arriving_after_setup_gets_an_avatar_entity(
    hass: HomeAssistant, popur: FakePopur, no_pets, setup_entry
) -> None:
    """The first refresh found no pets (cloud fetch failed); the entity is
    added by the coordinator listener on the refresh that does find them."""
    coordinator = setup_entry.runtime_data.coordinator
    assert _image_entity_id(hass) is None

    _set_profile(popur, avatar_display=SIGNED_URL, gmt_modified=BASE_TIME_MS)
    await _slow_refresh(hass, coordinator)

    entity_id = _image_entity_id(hass)
    assert entity_id is not None
    assert _image_entity(hass).image_url == SIGNED_URL
    assert hass.states.get(entity_id).state == (
        datetime.fromtimestamp(BASE_TIME_MS / 1000, UTC).isoformat()
    )
    # The pet device links to the litter box, like the visit entities.
    registry = er.async_get(hass)
    devices = dr.async_get(hass)
    parent = devices.async_get_device_by_identifier(
        ("popur_s7", DEV_ID), setup_entry.entry_id
    )
    assert parent is not None
    assert (
        devices.async_get(registry.async_get(entity_id).device_id).via_device_id
        == parent.id
    )


async def test_two_boxes_keep_one_entity_per_pet(
    hass: HomeAssistant, popur: FakePopur, two_boxes, setup_entry
) -> None:
    """Pets are household-wide: a second litter box must not duplicate the
    avatar entity (the unique_id would collide)."""
    entity_id = _image_entity_id(hass)
    assert entity_id is not None
    assert hass.states.async_entity_ids("image") == [entity_id]

async def test_rotating_signature_without_modified_timestamp(
    hass: HomeAssistant, popur: FakePopur, setup_entry
) -> None:
    coordinator = setup_entry.runtime_data.coordinator
    _set_profile(popur, avatar=RELATIVE_AVATAR, avatar_display=SIGNED_URL)
    await _slow_refresh(hass, coordinator)
    entity = _image_entity(hass)
    initial = entity.image_last_updated

    _set_profile(popur, avatar=RELATIVE_AVATAR, avatar_display=NEW_SIGNED_URL)
    await _slow_refresh(hass, coordinator)
    assert entity.image_last_updated == initial
    assert entity.image_url == NEW_SIGNED_URL


async def test_profile_edit_does_not_invalidate_the_image(
    hass: HomeAssistant, popur: FakePopur, setup_entry
) -> None:
    coordinator = setup_entry.runtime_data.coordinator
    _set_profile(popur, avatar=RELATIVE_AVATAR, avatar_display=SIGNED_URL, gmt_modified=BASE_TIME_MS)
    await _slow_refresh(hass, coordinator)
    entity = _image_entity(hass)
    initial = entity.image_last_updated
    entity._cached_image = Image("image/jpeg", b"avatar")

    _set_profile(
        popur, avatar=RELATIVE_AVATAR, avatar_display=NEW_SIGNED_URL,
        gmt_modified=BASE_TIME_MS + 60_000,
    )
    await _slow_refresh(hass, coordinator)
    assert await entity.async_image() == b"avatar"
    assert entity.image_last_updated == initial


@pytest.mark.parametrize(
    ("outcome", "next_url"),
    [
        ("success", NEW_AVATAR_URL),
        ("error", NEW_AVATAR_URL),
        ("error", NEW_SIGNED_URL),
        ("empty", NEW_SIGNED_URL),
    ],
)
async def test_avatar_changes_during_fetch(
    hass: HomeAssistant, popur: FakePopur, setup_entry, monkeypatch, outcome, next_url
) -> None:
    coordinator = setup_entry.runtime_data.coordinator
    _set_profile(popur, avatar=RELATIVE_AVATAR, avatar_display=SIGNED_URL, gmt_modified=BASE_TIME_MS)
    await _slow_refresh(hass, coordinator)
    entity = _image_entity(hass)
    started = asyncio.Event()
    release = asyncio.Event()

    async def fetch(url):
        if url == SIGNED_URL:
            started.set()
            await release.wait()
            if outcome == "error":
                raise OSError("stale request failed")
            if outcome == "empty":
                return None
            return Image("image/jpeg", b"old")
        assert url == next_url
        return Image("image/jpeg", b"new")

    monkeypatch.setattr(entity, "_async_load_image_from_url", fetch)
    pending = asyncio.create_task(entity.async_image())
    await started.wait()
    _set_profile(
        popur,
        avatar=NEW_AVATAR if next_url == NEW_AVATAR_URL else RELATIVE_AVATAR,
        avatar_display=next_url,
        gmt_modified=BASE_TIME_MS + 60_000,
    )
    await _slow_refresh(hass, coordinator)
    release.set()

    assert await pending == b"new"
    assert await entity.async_image() == b"new"


async def test_removed_pet_becomes_unavailable_and_can_return(
    hass: HomeAssistant, popur: FakePopur, setup_entry
) -> None:
    coordinator = setup_entry.runtime_data.coordinator
    _set_profile(popur, avatar=RELATIVE_AVATAR, avatar_display=SIGNED_URL)
    await _slow_refresh(hass, coordinator)
    entity_id = _image_entity_id(hass)

    popur.pets = []
    await _slow_refresh(hass, coordinator)
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
    assert _image_entity(hass).image_url is None

    _set_profile(popur, avatar=RELATIVE_AVATAR, avatar_display=NEW_SIGNED_URL)
    await _slow_refresh(hass, coordinator)
    assert _image_entity_id(hass) == entity_id
    assert _image_entity(hass).available


async def test_current_avatar_fetch_error_propagates(
    hass: HomeAssistant, popur: FakePopur, setup_entry, monkeypatch
) -> None:
    _set_profile(popur, avatar_display=SIGNED_URL)
    await _slow_refresh(hass, setup_entry.runtime_data.coordinator)
    entity = _image_entity(hass)
    fetch = AsyncMock(side_effect=OSError("current request failed"))
    monkeypatch.setattr(entity, "_async_load_image_from_url", fetch)

    with pytest.raises(OSError, match="current request failed"):
        await entity.async_image()
    fetch.assert_awaited_once_with(SIGNED_URL)
