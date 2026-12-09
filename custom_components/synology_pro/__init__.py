"""Synology Pro — Home Assistant custom integration."""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL, DOMAIN, PLATFORMS
from .coordinator import SynologyDynamicCoordinator
from .services import async_register_services


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Synology Pro from a config entry."""
    hass.data.setdefault(DOMAIN, {})

    # Create the shared coordinator BEFORE forwarding platforms so every
    # platform (sensor, binary_sensor, switch) can read from it.
    config = entry.data
    scan_interval = config.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
    coordinator = SynologyDynamicCoordinator(
        hass, config, scan_interval, entry_id=entry.entry_id
    )
    await coordinator.async_config_entry_first_refresh()
    hass.data[DOMAIN][entry.entry_id] = coordinator

    # Probe deferred modules after the first refresh, so a slow API
    # cannot block the config entry setup.
    entry.async_create_background_task(
        hass,
        coordinator.async_probe_deferred(),
        "synology_pro_deferred_probe",
    )

    # Forward entry setups — coordinator is already in hass.data
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Register services
    await async_register_services(hass)

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    if unload_ok and entry.entry_id in hass.data.get(DOMAIN, {}):
        del hass.data[DOMAIN][entry.entry_id]

    return unload_ok
