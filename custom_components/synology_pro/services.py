"""Services for the Synology Pro integration."""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from homeassistant.const import ATTR_AREA_ID, ATTR_DEVICE_ID, ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.service import SupportsResponse
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import (
    ATTR_BUILD_BASE,
    ATTR_BUILD_NANO,
    ATTR_CONFIRM,
    ATTR_CONTAINER_ID,
    ATTR_DESCRIPTION,
    ATTR_DOWNLOAD_ONLY,
    ATTR_INSTALL_TIMEOUT,
    ATTR_LANG,
    ATTR_LIMIT,
    ATTR_LOCK,
    ATTR_ONLY_UPDATES,
    ATTR_PACKAGE_ID,
    ATTR_SHARE,
    ATTR_SNAPSHOT_ID,
    ATTR_SNAPSHOT_NAME,
    ATTR_TIMEOUT,
    ATTR_VM_NAME,
    DOMAIN,
    SERVICE_CHECK_DSM_UPDATE,
    SERVICE_CREATE_SNAPSHOT,
    SERVICE_CREATE_VM_SNAPSHOT,
    SERVICE_DELETE_SNAPSHOT,
    SERVICE_DELETE_VM_SNAPSHOT,
    SERVICE_DOWNLOAD_DSM_UPDATE,
    SERVICE_INSTALL_DSM_UPDATE,
    SERVICE_LIST_PACKAGES,
    SERVICE_LIST_VM,
    SERVICE_LIST_VM_SNAPSHOTS,
    SERVICE_RESTART_CONTAINER,
    SERVICE_RESTORE_VM_SNAPSHOT,
    SERVICE_RUN_SECURITY_SCAN,
    SERVICE_UPDATE_CONTAINER,
    SERVICE_UPDATE_PACKAGE,
)

_LOGGER = logging.getLogger(__name__)

#: DSM codes that mean the request itself was malformed. Home Assistant turns a
#: ServiceValidationError into HTTP 400, which is what a caller mistake deserves.
_PARAMETER_ERROR_CODES = frozenset({101, 102, 114})


def _snapshot_consistency(snapshot: dict) -> str | None:
    """Map the VMM cw_type flag to a readability label."""
    if "cw_type" not in snapshot or snapshot.get("cw_type") is None:
        return None
    return "filesystem_consistent" if snapshot.get("cw_type") else "crash_consistent"


def _with_complete_api_catalogue(api):
    """Use all advertised APIs without altering the shared session catalogue."""
    # Config flow may have opened this session through FileStation. Its filtered
    # app_api_list then lacks Package/Upgrade APIs, even though full discovery
    # already contains them. Keep the merged map local to this service client.
    api.core_list = {**api.core_list, **api.gen_list}
    return api


def _package_instance(config: dict):
    """Instantiate Package for the given NAS config."""
    from synology_api.core_package import Package

    return _with_complete_api_catalogue(Package(
        config["host"], config["port"],
        config["username"], config["password"],
        secure=config.get("use_ssl", True),
        cert_verify=config.get("verify_ssl", False),
        dsm_version=config.get("dsm_version", 7),
    ))


def _sysinfo_instance(config: dict):
    """Instantiate SysInfo for the given NAS config."""
    from synology_api.core_sys_info import SysInfo

    return _with_complete_api_catalogue(SysInfo(
        config["host"], config["port"],
        config["username"], config["password"],
        secure=config.get("use_ssl", True),
        cert_verify=config.get("verify_ssl", False),
        dsm_version=config.get("dsm_version", 7),
    ))


def _core_upgrade_instance(config: dict):
    """Instantiate CoreUpgrade for the given NAS config."""
    from synology_api.core_upgrade import CoreUpgrade

    return _with_complete_api_catalogue(CoreUpgrade(
        config["host"], config["port"],
        config["username"], config["password"],
        secure=config.get("use_ssl", True),
        cert_verify=config.get("verify_ssl", False),
        dsm_version=config.get("dsm_version", 7),
    ))


def _docker_instance(config: dict):
    """Instantiate Docker for the given NAS config."""
    from synology_api.docker_api import Docker

    return Docker(
        config["host"], config["port"],
        config["username"], config["password"],
        secure=config.get("use_ssl", True),
        cert_verify=config.get("verify_ssl", False),
        dsm_version=config.get("dsm_version", 7),
    )


#: Seconds update_container waits for the image pull to finish.
_CONTAINER_PULL_TIMEOUT = 300


def _parse_image_reference(image: str) -> tuple[str, str] | None:
    """Split a container image into repository and tag.

    Returns None when the container runs a local image, which has no
    registry copy to pull: DSM reports it as a bare ``sha256:`` id.
    """
    if not image or image.startswith("sha256:"):
        return None
    if ":" not in image.rsplit("/", 1)[-1]:
        return image, "latest"
    repository, tag = image.rsplit(":", 1)
    if not repository:
        return None
    return repository, tag or "latest"


def _pending_operation(package: dict):
    """Return the DSM pending operation of a package, if any."""
    additional = package.get("additional") or {}
    return additional.get("available_operation") or package.get("available_operation")


def _list_packages_sync(
    config: dict, package_id: str | None = None, only_updates: bool = False
) -> dict:
    """Blocking: list installed packages and their update state."""
    pkg = _package_instance(config)
    # Package Center caches its catalogue for about 30 minutes. The installed
    # list only reports available_operation when this ran first in the session.
    catalog = pkg.list_installable()
    catalog_entries = (catalog.get("data") or {}).get("packages") or []
    latest_by_id = {
        entry.get("id"): entry.get("version")
        for entry in catalog_entries
        if entry.get("id")
    }

    response = pkg.list_installed(
        additional=["available_operation", "status", "autoupdate", "install_type"]
    )
    packages = (response.get("data") or {}).get("packages") or []
    result = []
    for package in packages:
        if package_id and package.get("id") != package_id:
            continue
        operation = _pending_operation(package)
        if only_updates and not operation:
            continue
        additional = package.get("additional") or {}
        latest = latest_by_id.get(package.get("id")) if operation else None
        result.append(
            {
                "id": package.get("id"),
                "name": package.get("name"),
                "version": package.get("version"),
                "latest_version": latest or package.get("version"),
                "status": additional.get("status"),
                "autoupdate": additional.get("autoupdate"),
                "update_available": bool(operation),
                "available_operation": operation,
            }
        )
    _LOGGER.info(
        "Listed %s packages (%s with a pending update)",
        len(result), sum(1 for p in result if p["update_available"]),
    )
    return {"packages": result, "count": len(result)}


def _installed_package(pkg, package_id: str) -> dict:
    """Blocking: read one package row from the installed list."""
    response = pkg.list_installed(
        additional=["available_operation", "status", "autoupdate", "install_type"]
    )
    packages = (response.get("data") or {}).get("packages") or []
    return next((p for p in packages if p.get("id") == package_id), {})


def _check_dsm_update_sync(config: dict) -> dict:
    """Blocking: ask the DSM update server whether a new firmware exists."""
    response = _sysinfo_instance(config).upgrade_server_check()
    if not isinstance(response, dict) or not response.get("success", False):
        _LOGGER.error("DSM update check failed: %s", response)
        return {"available": False, "error": "DSM update check failed"}

    data = response.get("data") or {}
    update = data.get("update") or {}
    promotion = data.get("promotion") or {}
    result = {
        "available": bool(update.get("available")),
        "version": update.get("version"),
        "title": update.get("title") or update.get("name"),
        "release_notes": update.get("description") or update.get("release_note"),
        "promotion_available": bool(promotion.get("available")),
        "details": update,
    }
    _LOGGER.info(
        "DSM update check: available=%s version=%s",
        result["available"], result["version"],
    )
    return result


def _as_list(value: Any) -> list[str]:
    """Normalize a service target value into a list of ids."""
    if not value:
        return []
    if isinstance(value, str):
        return [value]
    return [item for item in value if isinstance(item, str)]


def _resolve_nas_config(
    hass: HomeAssistant,
    call: ServiceCall | None = None,
    *,
    require_target: bool = False,
) -> dict | None:
    """Resolve the NAS config targeted by a service call.

    The target is resolved from the service call: an entity in the target is
    mapped to its device, a device carries its config entry, and an area is
    expanded to every device in that area. When no target is given and only one
    entry is configured the call applies to it. With several entries a read
    falls back to the first one with a warning, while a call that changes state
    on the NAS is rejected so it cannot hit the wrong device.
    """
    coordinators = {
        entry_id: data
        for entry_id, data in hass.data.get(DOMAIN, {}).items()
        if isinstance(data, DataUpdateCoordinator)
    }
    if not coordinators:
        return None

    if call is not None:
        device_ids = _as_list(call.data.get(ATTR_DEVICE_ID))
        area_ids = _as_list(call.data.get(ATTR_AREA_ID))
        entity_ids = _as_list(call.data.get(ATTR_ENTITY_ID))
        target_given = bool(device_ids or area_ids or entity_ids)

        entity_registry = er.async_get(hass)
        device_registry = dr.async_get(hass)

        for entity_id in entity_ids:
            entity = entity_registry.async_get(entity_id)
            if entity is not None and entity.device_id:
                device_ids.append(entity.device_id)

        if area_ids:
            wanted = set(area_ids)
            device_ids.extend(
                device.id
                for device in device_registry.devices.values()
                if device.area_id in wanted
            )

        for device_id in device_ids:
            device = device_registry.async_get(device_id)
            if device is None:
                continue
            # Match through the identifier the integration registers, which is
            # (DOMAIN, host). Never resolve through the config entry link: that
            # attribute is deprecated and, more importantly, an unresolved
            # target must not silently fall back to another NAS.
            for ident in device.identifiers:
                if not ident or ident[0] != DOMAIN or len(ident) < 2:
                    continue
                for coordinator in coordinators.values():
                    if str(coordinator.config.get("host")) == str(ident[1]):
                        return coordinator.config

        if target_given:
            raise ServiceValidationError(
                "The selected target is not backed by a loaded Synology NAS "
                "entry. Check the target device and that its entry is set up."
            )

    if len(coordinators) == 1:
        return next(iter(coordinators.values())).config

    if require_target:
        raise ServiceValidationError(
            f"{len(coordinators)} Synology NAS entries are configured. "
            "Select the target NAS with a device, entity or area in the "
            "service target before calling this service."
        )

    first = next(iter(coordinators.values())).config
    _LOGGER.warning(
        "Service call reached %d Synology NAS entries without a target, "
        "using %s. Select a device in the target to choose the NAS.",
        len(coordinators),
        first.get("host"),
    )
    return first


async def async_register_services(hass: HomeAssistant) -> None:
    """Register all custom services."""
    if hass.services.has_service(DOMAIN, SERVICE_CREATE_SNAPSHOT):
        # Registration is already done by the first config entry. The handlers
        # read hass.data at call time, so one registration serves every entry.
        return

    def _get_nas_config(
        call: ServiceCall | None = None,
        *,
        require_target: bool = False,
    ) -> dict | None:
        """Resolve the NAS config targeted by a service call."""
        return _resolve_nas_config(
            hass, call, require_target=require_target
        )

    def _nas_error(action: str, exc: Exception) -> HomeAssistantError:
        """Turn a library failure into an error the UI can show.

        Home Assistant answers 400 for a ServiceValidationError and 500 for a
        plain HomeAssistantError, so a request the NAS rejected for a bad
        parameter has to be the former: a wrong container name is a caller
        mistake, not a server fault.
        """
        code = getattr(exc, "error_code", None)
        detail = str(exc) or exc.__class__.__name__
        if code is not None:
            message = f"{action} failed on the NAS (error {code}): {detail}"
        else:
            message = f"{action} failed on the NAS: {detail}"
        if code in _PARAMETER_ERROR_CODES:
            return ServiceValidationError(message)
        return HomeAssistantError(message)

    async def _run_guarded(action: str, job):
        """Run a blocking helper in the executor and map its errors.

        Library exceptions carry the numeric DSM code and dozens of codes share
        one generic sentence, so the code has to reach the message. Without this
        the exception escapes the handler and HA answers 500 instead of showing
        what the NAS refused.
        """
        try:
            return await hass.async_add_executor_job(job)
        except Exception as exc:  # noqa: BLE001
            raise _nas_error(action, exc) from exc

    def _package_error(
        package_id: str, exc: Exception, **extra
    ) -> dict:
        """Build a failed package result from a DSM exception."""
        result = {
            "success": False,
            "package_id": package_id,
            "error": str(exc),
            "error_code": getattr(exc, "error_code", None),
        }
        result.update(extra)
        return result

    def _log_package_result(package_id: str, result: dict) -> dict:
        """Log a package update result and return it unchanged."""
        if result.get("success"):
            _LOGGER.info(
                "Package update for %s: %s", package_id,
                "already up to date" if result.get("up_to_date") else result.get("version"),
            )
        else:
            error_code = result.get("error_code")
            if error_code is None:
                _LOGGER.error(
                    "Package update failed for %s: %s",
                    package_id,
                    result.get("error"),
                )
            else:
                _LOGGER.error(
                    "Package update failed for %s (code %s): %s",
                    package_id,
                    error_code,
                    result.get("error"),
                )
        return result

    def _log_dsm_download_result(result: dict) -> dict:
        """Log a DSM download result and return it unchanged."""
        if result.get("completed"):
            _LOGGER.info("DSM update download completed")
        elif result.get("started"):
            _LOGGER.warning("DSM update download started but not completed yet")
        else:
            _LOGGER.error("DSM update download failed: %s", result.get("error"))
        return result

    async def create_snapshot(call: ServiceCall):
        """Create a snapshot of a shared folder."""
        config = _get_nas_config(call, require_target=True)
        if not config:
            _LOGGER.error("No NAS config found")
            return

        share = call.data.get(ATTR_SHARE)
        desc = call.data.get(ATTR_DESCRIPTION, "HA auto-snapshot")

        def _run():
            from synology_api.snapshot import Snapshot

            snap = Snapshot(
                config["host"], config["port"],
                config["username"], config["password"],
                secure=config.get("use_ssl", True),
                cert_verify=config.get("verify_ssl", False),
                dsm_version=config.get("dsm_version", 7),
            )
            snap.create_snapshot(share, desc)

        await _run_guarded("Create snapshot", _run)
        _LOGGER.info("Snapshot created for %s: %s", share, desc)

    async def delete_snapshot(call: ServiceCall):
        """Delete a snapshot."""
        config = _get_nas_config(call, require_target=True)
        if not config:
            _LOGGER.error("No NAS config found")
            return

        share = call.data.get(ATTR_SHARE)
        name = call.data.get(ATTR_SNAPSHOT_NAME)

        def _run():
            from synology_api.snapshot import Snapshot

            snap = Snapshot(
                config["host"], config["port"],
                config["username"], config["password"],
                secure=config.get("use_ssl", True),
                cert_verify=config.get("verify_ssl", False),
                dsm_version=config.get("dsm_version", 7),
            )
            snap.delete_snapshot(share, name)

        await _run_guarded("Delete snapshot", _run)
        _LOGGER.info("Snapshot deleted: %s/%s", share, name)

    async def restart_container(call: ServiceCall):
        """Restart a Docker container."""
        config = _get_nas_config(call, require_target=True)
        if not config:
            _LOGGER.error("No NAS config found")
            return

        container_id = call.data.get(ATTR_CONTAINER_ID)

        def _run():
            from synology_api.docker_api import Docker

            docker = Docker(
                config["host"], config["port"],
                config["username"], config["password"],
                secure=config.get("use_ssl", True),
                cert_verify=config.get("verify_ssl", False),
                dsm_version=config.get("dsm_version", 7),
            )
            docker.restart_container(container_id)

        await _run_guarded("Restart container", _run)
        _LOGGER.info("Container restarted: %s", container_id)

    async def update_container(call: ServiceCall):
        """Pull the latest image of a container and recreate it."""
        config = _get_nas_config(call, require_target=True)
        if not config:
            _LOGGER.error("No NAS config found")
            return

        container_name = call.data.get(ATTR_CONTAINER_ID)

        def _find():
            """Return the Docker client and the container entry."""
            docker = _docker_instance(config)
            result = docker.containers()
            data = result.get("data") if isinstance(result, dict) else {}
            containers = (data or {}).get("containers") or []
            container = next(
                (c for c in containers
                 if container_name in (c.get("name"), c.get("id"))),
                None,
            )
            return docker, container

        docker, container = await _run_guarded("Update container", _find)
        if container is None:
            raise ServiceValidationError(
                f"Container '{container_name}' was not found on the NAS."
            )
        name = container.get("name") or container_name
        image = container.get("Image") or ""
        parsed = _parse_image_reference(image)
        if parsed is None:
            raise ServiceValidationError(
                f"Container '{name}' runs {image or 'an image without a name'},"
                " which has no registry copy to pull."
            )
        repository, tag = parsed

        def _start_pull():
            """Start the pull and return its task id."""
            result = docker.pull_image(repository, tag)
            data = result.get("data") if isinstance(result, dict) else {}
            return (data or {}).get("task_id")

        task_id = await _run_guarded("Update container", _start_pull)
        if not task_id:
            raise HomeAssistantError(f"The NAS did not start a pull for {image}.")

        def _pull_finished():
            """Report whether the pull task has finished."""
            result = docker.pull_image_status(task_id)
            data = result.get("data") if isinstance(result, dict) else {}
            return bool((data or {}).get("finished"))

        deadline = time.monotonic() + _CONTAINER_PULL_TIMEOUT
        while not await _run_guarded("Update container", _pull_finished):
            if time.monotonic() >= deadline:
                raise HomeAssistantError(
                    f"Pulling {image} did not finish within "
                    f"{_CONTAINER_PULL_TIMEOUT} seconds."
                )
            await asyncio.sleep(1)

        def _recreate():
            """Reset the container and start it on the pulled image."""
            # A delete that keeps the profile stops the container, and the
            # next start rebuilds it from that profile and the image on the
            # NAS. This is the Reset action of Container Manager.
            docker.delete_container(name, force=True, preserve_profile=True)
            docker.start_container(name)

        await _run_guarded("Update container", _recreate)
        _LOGGER.info("Container updated: %s (%s)", name, image)
        return {"success": True, "container": name, "image": image}

    async def run_security_scan(call: ServiceCall):
        """Run a Security Advisor scan."""
        config = _get_nas_config(call, require_target=True)
        if not config:
            _LOGGER.error("No NAS config found")
            return

        def _run():
            from synology_api.security_advisor import SecurityAdvisor

            advisor = SecurityAdvisor(
                config["host"], config["port"],
                config["username"], config["password"],
                secure=config.get("use_ssl", True),
                cert_verify=config.get("verify_ssl", False),
                dsm_version=config.get("dsm_version", 7),
            )
            advisor.run_scan()

        await _run_guarded("Run security scan", _run)
        _LOGGER.info("Security scan triggered")

    async def list_packages(call: ServiceCall):
        """List installed packages with their version and update state."""
        config = _get_nas_config(call)
        if not config:
            _LOGGER.error("No NAS config found")
            return {"packages": [], "count": 0}

        package_id = call.data.get(ATTR_PACKAGE_ID)
        only_updates = bool(call.data.get(ATTR_ONLY_UPDATES, False))
        return await hass.async_add_executor_job(
            _list_packages_sync, config, package_id, only_updates
        )

    async def check_dsm_update(call: ServiceCall):
        """Check whether a DSM system update is available."""
        config = _get_nas_config(call)
        if not config:
            _LOGGER.error("No NAS config found")
            return {"available": False, "error": "No NAS config found"}

        return await hass.async_add_executor_job(_check_dsm_update_sync, config)

    async def update_package(call: ServiceCall):
        """Update an installed package through the Package Center quick call."""
        config = _get_nas_config(call, require_target=True)
        if not config:
            _LOGGER.error("No NAS config found")
            return {"success": False, "error": "No NAS config found"}

        package_id = call.data.get(ATTR_PACKAGE_ID)
        if not package_id:
            return {"success": False, "error": "package_id is required"}
        download_only = bool(call.data.get(ATTR_DOWNLOAD_ONLY, False))
        try:
            timeout = int(call.data.get(ATTR_TIMEOUT, 300))
        except (TypeError, ValueError):
            timeout = 300
        try:
            install_timeout = int(call.data.get(ATTR_INSTALL_TIMEOUT, 900))
        except (TypeError, ValueError):
            install_timeout = 900
        if install_timeout < 0:
            install_timeout = 0

        def _prepare():
            """Blocking: inspect the package and its catalogue entry."""
            pkg = _package_instance(config)

            installed = pkg.list_installed(additional=["available_operation"])
            installed_packages = (installed.get("data") or {}).get("packages") or []
            current = next(
                (p for p in installed_packages if p.get("id") == package_id), None
            )
            if current is None:
                return pkg, {
                    "success": False,
                    "package_id": package_id,
                    "error": "Package is not installed. This service only updates "
                             "installed packages.",
                }

            # Refresh the catalogue, then pick the entry to update from.
            catalog = pkg.list_installable()
            entries = (catalog.get("data") or {}).get("packages") or []
            entry = next((p for p in entries if p.get("id") == package_id), None)
            if entry is None:
                return pkg, {
                    "success": False,
                    "package_id": package_id,
                    "error": "Package not found in the Package Center catalogue.",
                }

            if entry.get("version") == current.get("version"):
                return pkg, {
                    "success": True,
                    "package_id": package_id,
                    "version": current.get("version"),
                    "up_to_date": True,
                    "downloaded": False,
                    "installed": False,
                }

            return pkg, {
                "ready": True,
                "version": entry.get("version"),
                "current_version": current.get("version"),
                # Package Center runs download and install in one call unless
                # the catalogue entry forbids the quick install.
                "blqinst": (
                    entry.get("qinst") is not False
                    and entry.get("qupgrade") is not False
                ),
                "beta": bool(entry.get("beta")),
                "is_syno": entry.get("source") == "syno",
                "link": entry.get("link"),
                "md5": entry.get("md5"),
                "size": entry.get("size"),
            }

        try:
            pkg, prepared = await hass.async_add_executor_job(_prepare)
        except Exception as exc:
            return _log_package_result(
                package_id,
                _package_error(package_id, exc, stage="prepare"),
            )
        if not prepared.get("ready"):
            return _log_package_result(package_id, prepared)

        version = prepared["version"]
        current_version = prepared["current_version"]

        if download_only:
            def _start_download():
                """Blocking: start the download only."""
                return pkg.download_package(
                    prepared["link"],
                    package_id,
                    prepared["md5"],
                    str(prepared["size"]),
                )

            try:
                started = await hass.async_add_executor_job(_start_download)
            except Exception as exc:
                return _log_package_result(
                    package_id,
                    _package_error(package_id, exc, stage="download"),
                )
            task_id = (started.get("data") or {}).get("taskid")
            if not started.get("success", False) or not task_id:
                return _log_package_result(package_id, {
                    "success": False,
                    "package_id": package_id,
                    "error": "DSM refused to start the download.",
                    "details": started,
                })

            def _poll_download():
                """Blocking: read the download status once."""
                return pkg.get_dowload_package_status(task_id)

            deadline = time.monotonic() + timeout
            status = {}
            while time.monotonic() < deadline:
                try:
                    status = await hass.async_add_executor_job(_poll_download)
                except Exception as exc:
                    return _log_package_result(
                        package_id,
                        _package_error(
                            package_id, exc, task_id=task_id, stage="poll"
                        ),
                    )
                data = status.get("data") or {}
                if data.get("finished"):
                    break
                if status.get("success") is False or data.get("success") is False:
                    return _log_package_result(package_id, {
                        "success": False,
                        "package_id": package_id,
                        "task_id": task_id,
                        "error": "DSM reported a download failure.",
                        "details": status,
                    })
                await asyncio.sleep(2)
            else:
                return _log_package_result(package_id, {
                    "success": False,
                    "package_id": package_id,
                    "task_id": task_id,
                    "error": f"Download did not finish within {timeout} seconds.",
                    "progress": (status.get("data") or {}).get("progress"),
                })
            return _log_package_result(package_id, {
                "success": True,
                "package_id": package_id,
                "version": version,
                "task_id": task_id,
                "downloaded": True,
                "installed": False,
            })

        def _start_install():
            """Blocking: read the volume and start download plus install."""
            check = pkg.check_installation(package_id)
            check_data = check.get("data") or {}
            if not check.get("success", False):
                return {
                    "error": "DSM refused the installation check.",
                    "details": check,
                }
            if check_data.get("is_occupied"):
                return {
                    "error": "Another package operation is running on the NAS.",
                    "details": check,
                }
            volume_path = check_data.get("volume_path")
            if not volume_path:
                # A system package answers without a volume: Package Center
                # takes the first volume of the list in that case.
                volumes = check_data.get("volume_list") or []
                if volumes:
                    volume_path = volumes[0].get("mount_point")
            if not volume_path:
                return {
                    "error": "DSM returned no installation volume.",
                    "details": check,
                }
            started = pkg.upgrade_package_quick(
                package_id,
                volume_path,
                blqinst=prepared["blqinst"],
                installrunpackage=True,
                beta=prepared["beta"],
                is_syno=prepared["is_syno"],
            )
            task_id = (started.get("data") or {}).get("taskid")
            if not started.get("success", False) or not task_id:
                return {
                    "error": "DSM refused the package upgrade.",
                    "details": started,
                }
            return {"task_id": task_id, "details": started}

        try:
            started = await hass.async_add_executor_job(_start_install)
        except Exception as exc:
            return _log_package_result(
                package_id,
                _package_error(package_id, exc, stage="upgrade"),
            )
        task_id = started.get("task_id")
        if not task_id:
            return _log_package_result(package_id, {
                "success": False,
                "package_id": package_id,
                "version": version,
                "previous_version": current_version,
                "stage": "upgrade",
                "error": started.get("error"),
                "details": started.get("details"),
            })

        def _poll_install():
            """Blocking: read the installed version and the task once."""
            package = _installed_package(pkg, package_id)
            try:
                status = pkg.get_dowload_package_status(task_id)
            except Exception:
                status = {}
            return package, status

        # The install runs on the NAS: poll the installed version in short
        # executor jobs instead of holding one thread for the whole timeout.
        wait: dict = {}
        if install_timeout <= 0:
            wait = {"installed": False, "in_progress": True}
        else:
            deadline = time.monotonic() + install_timeout
            started_at = time.monotonic()
            saw_progress = False
            last_status: dict = {}
            while time.monotonic() <= deadline:
                try:
                    package, last_status = await hass.async_add_executor_job(
                        _poll_install
                    )
                except Exception as exc:
                    wait = {
                        "installed": False,
                        "in_progress": True,
                        "error": str(exc),
                    }
                    break
                if package.get("version") == version:
                    wait = {
                        "installed": True,
                        "in_progress": False,
                        "installed_version": package.get("version"),
                        "status": (package.get("additional") or {}).get("status"),
                    }
                    break
                data = last_status.get("data") or {}
                if data.get("installing") or data.get("status") in (
                    "upgrading",
                    "installing",
                ):
                    saw_progress = True
                if data.get("status") in ("failed", "error"):
                    wait = {
                        "installed": False,
                        "in_progress": False,
                        "error": data.get("status_description") or data.get("status"),
                        "status": data,
                    }
                    break
                if not saw_progress and time.monotonic() - started_at > 30:
                    wait = {
                        "installed": False,
                        "in_progress": False,
                        "error": "DSM did not start the install.",
                        "status": data,
                    }
                    break
                await asyncio.sleep(5)
            else:
                wait = {
                    "installed": False,
                    "in_progress": True,
                    "error": f"Install did not finish within {install_timeout} seconds.",
                    "status": last_status.get("data") or {},
                }

        installed = bool(wait.get("installed"))
        in_progress = bool(wait.get("in_progress"))
        result = {
            "success": installed or in_progress,
            "package_id": package_id,
            "version": version,
            "previous_version": current_version,
            "installed_version": (
                wait.get("installed_version") if installed else current_version
            ),
            "task_id": task_id,
            "stage": "upgrade",
            "downloaded": True,
            "installed": installed,
            "in_progress": in_progress,
            "error": wait.get("error"),
            "details": started.get("details"),
        }
        return _log_package_result(package_id, result)

    async def download_dsm_update(call: ServiceCall):
        """Start the DSM system update download and optionally wait for it."""
        config = _get_nas_config(call, require_target=True)
        if not config:
            _LOGGER.error("No NAS config found")
            return {"success": False, "error": "No NAS config found"}

        try:
            timeout = int(call.data.get(ATTR_TIMEOUT, 300))
        except (TypeError, ValueError):
            timeout = 300

        def _start():
            """Blocking: start the download and prepare the poll client."""
            from requests.exceptions import RequestException
            from synology_api.exceptions import SynoBaseException

            upgrade = _core_upgrade_instance(config)
            try:
                started = upgrade.upgrade_download_start(
                    target="update", need_auto_smallupdate=True
                )
            except (SynoBaseException, RequestException) as exc:
                return None, {
                    "success": False,
                    "error": f"DSM refused to start the download: {exc}",
                }
            if not isinstance(started, dict) or not started.get("success", False):
                return None, {
                    "success": False,
                    "error": "DSM refused to start the download.",
                    "details": started,
                }
            if timeout <= 0:
                return None, {
                    "success": True,
                    "started": True,
                    "completed": False,
                    "details": started,
                }
            return _sysinfo_instance(config), {
                "success": True,
                "started": True,
                "details": started,
            }

        sysinfo, first = await hass.async_add_executor_job(_start)
        if sysinfo is None:
            return _log_dsm_download_result(first)

        def _poll():
            """Blocking: read the download progress once."""
            from requests.exceptions import RequestException
            from synology_api.exceptions import SynoBaseException

            try:
                return sysinfo.sys_upgrade_download(need_download_target=True)
            except (SynoBaseException, RequestException) as exc:
                return {"_exception": str(exc)}

        deadline = time.monotonic() + timeout
        last = {}
        while time.monotonic() < deadline:
            last = await hass.async_add_executor_job(_poll)
            if "_exception" in last:
                return _log_dsm_download_result({
                    "success": False,
                    "started": True,
                    "completed": False,
                    "error": f"Could not read the download progress: {last['_exception']}",
                    "details": {},
                })
            data = last.get("data") or {}
            percent = data.get("percent")
            status = str(data.get("status") or "").lower()
            if isinstance(percent, (int, float)) and percent >= 100:
                return _log_dsm_download_result({
                    "success": True,
                    "started": True,
                    "completed": True,
                    "percent": percent,
                    "status": status,
                    "details": last,
                })
            if status in ("error", "failed", "fail", "cancel",
                          "cancelled", "canceled"):
                return _log_dsm_download_result({
                    "success": False,
                    "started": True,
                    "completed": False,
                    "percent": percent,
                    "status": status,
                    "error": "DSM reported a download problem.",
                    "details": last,
                })
            if status in ("done", "finished", "completed", "success"):
                return _log_dsm_download_result({
                    "success": True,
                    "started": True,
                    "completed": True,
                    "percent": percent,
                    "status": status,
                    "details": last,
                })
            await asyncio.sleep(5)

        return _log_dsm_download_result({
            "success": False,
            "started": True,
            "completed": False,
            "percent": (last.get("data") or {}).get("percent"),
            "status": (last.get("data") or {}).get("status"),
            "error": f"Download did not finish within {timeout} seconds. "
                     "It may still be running on the NAS.",
            "details": last,
        })

    async def install_dsm_update(call: ServiceCall):
        """Install the downloaded DSM update after the DSM pre-checks."""
        config = _get_nas_config(call, require_target=True)
        if not config:
            _LOGGER.error("No NAS config found")
            return {"success": False, "error": "No NAS config found"}

        if call.data.get(ATTR_CONFIRM) is not True:
            return {
                "success": False,
                "error": "Set confirm to true. This installs the DSM update and "
                         "reboots the NAS.",
            }

        base = call.data.get(ATTR_BUILD_BASE)
        nano = call.data.get(ATTR_BUILD_NANO)
        lang = call.data.get(ATTR_LANG) or "enu"

        def _run():
            from requests.exceptions import RequestException
            from synology_api.exceptions import SynoBaseException, SynoConnectionError

            upgrade = _core_upgrade_instance(config)
            sysinfo = _sysinfo_instance(config)
            steps = {}

            try:
                basic = upgrade.upgrade_basic_status()
                steps["basic_status"] = basic
                if not isinstance(basic, dict) or not basic.get("success", False):
                    return {
                        "success": False,
                        "error": "DSM did not answer the basic status check.",
                        "steps": steps,
                    }

                feasibility = sysinfo.upgrade_status(feasibility_check=True)
                steps["feasibility_check"] = feasibility
                if not isinstance(feasibility, dict) or not feasibility.get("success", False):
                    return {
                        "success": False,
                        "error": "DSM did not answer the feasibility check.",
                        "steps": steps,
                    }
                precheck = (feasibility.get("data") or {}).get("precheck_info") or {}
                if precheck.get("can_continue") is False:
                    return {
                        "success": False,
                        "error": "DSM feasibility check found a blocking problem.",
                        "steps": steps,
                    }

                if base is not None and nano is not None:
                    try:
                        build = {"base": int(base), "nano": int(nano)}
                    except (TypeError, ValueError):
                        return {
                            "success": False,
                            "error": "base and nano must be integers.",
                            "steps": steps,
                        }
                    steps["upgradeable_drives"] = (
                        upgrade.upgrade_check_upgradeable_drives(build)
                    )
                else:
                    steps["upgradeable_drives"] = {
                        "skipped": "base and nano were not provided"
                    }

                pre = upgrade.upgrade_precheck_start(lang=lang, upgrade_type="dsm")
                steps["precheck_start"] = pre
                if not isinstance(pre, dict) or not pre.get("success", False):
                    return {
                        "success": False,
                        "error": "DSM did not start the upgrade pre-check.",
                        "steps": steps,
                    }
            except SynoBaseException as exc:
                return {"success": False, "error": str(exc), "steps": steps}

            try:
                install = upgrade.upgrade_install(upgrade_type="dsm", force=True)
            except SynoConnectionError as exc:
                steps["install"] = {"connection_lost": str(exc)}
                return {
                    "success": True,
                    "installing": True,
                    "note": "The connection dropped after the install call. "
                            "This is expected when the NAS starts the reboot.",
                    "steps": steps,
                }
            except SynoBaseException as exc:
                steps["install"] = {"error": str(exc)}
                return {
                    "success": False,
                    "error": f"DSM refused the install: {exc}",
                    "steps": steps,
                }
            except RequestException as exc:
                steps["install"] = {"request_error": str(exc)}
                return {
                    "success": True,
                    "installing": True,
                    "note": "The request ended after the install call. "
                            "This is expected when the NAS starts the reboot.",
                    "steps": steps,
                }

            steps["install"] = install
            return {
                "success": isinstance(install, dict) and install.get("success", False),
                "steps": steps,
            }

        result = await hass.async_add_executor_job(_run)
        if result.get("success"):
            _LOGGER.warning("DSM update install started, the NAS will reboot")
        else:
            _LOGGER.error("DSM update install failed: %s", result.get("error"))
        return result

    def _vm_instance(config: dict):
        """Instantiate Virtualization for the given NAS config."""
        from synology_api.virtualization import Virtualization

        try:
            return Virtualization(
                config["host"], config["port"],
                config["username"], config["password"],
                secure=config.get("use_ssl", True),
                cert_verify=config.get("verify_ssl", False),
                dsm_version=config.get("dsm_version", 7),
            )
        except KeyError as exc:
            raise RuntimeError(
                "Virtual Machine Manager is not available on this NAS"
            ) from exc

    def _vm_guests(config: dict):
        """Return the Virtualization client and its guest list."""
        virt = _vm_instance(config)
        try:
            info = virt.get_vm_operation()
        except KeyError as exc:
            raise RuntimeError(
                "Virtual Machine Manager is not available on this NAS"
            ) from exc
        return virt, (info.get("data") or {}).get("guests", [])

    def _vm_client(config: dict, vm_name: str):
        """Instantiate Virtualization and resolve vm_name to its guest_id."""
        virt, guests = _vm_guests(config)
        for guest in guests:
            if guest.get("guest_name") == vm_name:
                return virt, guest.get("guest_id")
        return virt, None

    async def create_vm_snapshot(call: ServiceCall):
        """Start a snapshot of a virtual machine and return its task id."""
        config = _get_nas_config(call, require_target=True)
        if not config:
            _LOGGER.error("No NAS config found")
            return {"success": False, "error": "No NAS config found"}

        vm_name = call.data.get(ATTR_VM_NAME)
        desc = call.data.get(ATTR_DESCRIPTION, "HA auto-snapshot")
        lock = bool(call.data.get(ATTR_LOCK, False))

        def _run():
            try:
                virt, guest_id = _vm_client(config, vm_name)
                if not guest_id:
                    return {"success": False, "error": f"VM not found: {vm_name}"}
                result = virt.create_snapshot(guest_id, desc, is_user_locked=lock)
                if not isinstance(result, dict):
                    return {"success": False, "error": str(result)}
                data = result.get("data")
                if not isinstance(data, dict):
                    data = {}
                return {
                    "success": bool(result.get("success", True)),
                    "task_id": (
                        data.get("task_id")
                        or data.get("taskid")
                        or result.get("task_id")
                        or result.get("taskid")
                    ),
                    "details": result,
                }
            except Exception as exc:
                return {
                    "success": False,
                    "error": str(exc),
                    "error_code": getattr(exc, "error_code", None),
                }

        result = await hass.async_add_executor_job(_run)
        if result.get("success"):
            _LOGGER.info(
                "VM snapshot task started for %s: %s (locked=%s, task=%s)",
                vm_name,
                desc,
                lock,
                result.get("task_id"),
            )
        else:
            _LOGGER.error(
                "VM snapshot failed for %s: %s", vm_name, result.get("error")
            )
        return result

    async def delete_vm_snapshot(call: ServiceCall):
        """Delete a snapshot of a virtual machine."""
        config = _get_nas_config(call, require_target=True)
        if not config:
            _LOGGER.error("No NAS config found")
            return

        vm_name = call.data.get(ATTR_VM_NAME)
        snapshot_id = call.data.get(ATTR_SNAPSHOT_ID)

        def _run():
            virt, guest_id = _vm_client(config, vm_name)
            if not guest_id:
                _LOGGER.error("VM not found: %s", vm_name)
                return
            virt.delete_snapshot(guest_id, snapshot_id)

        await _run_guarded("Delete VM snapshot", _run)
        _LOGGER.info("VM snapshot deleted for %s: %s", vm_name, snapshot_id)

    async def list_vm_snapshots(call: ServiceCall):
        """List the snapshots of a virtual machine, newest first."""
        config = _get_nas_config(call)
        if not config:
            _LOGGER.error("No NAS config found")
            return {"snapshots": []}

        vm_name = call.data.get(ATTR_VM_NAME)
        limit = call.data.get(ATTR_LIMIT)

        def _run():
            virt, guest_id = _vm_client(config, vm_name)
            if not guest_id:
                _LOGGER.error("VM not found: %s", vm_name)
                return []
            snapshots = virt.get_snapshot_list(guest_id)
            return (snapshots.get("data") or {}).get("gsnaps", [])

        try:
            snaps = await hass.async_add_executor_job(_run)
        except Exception as exc:
            _LOGGER.error("VM snapshot list failed: %s", exc)
            return {"snapshots": [], "error": str(exc)}
        # Newest first, matching the VMM UI order.
        snaps = list(reversed(snaps))
        if isinstance(limit, int) and limit > 0:
            snaps = snaps[:limit]
        result = [
            {
                "gsnap_id": s.get("gsnap_id"),
                "description": s.get("desc"),
                "time": s.get("gsnap_time_str"),
                "is_user_locked": bool(s.get("is_user_locked", False)),
                "status": s.get("status"),
                "consistency": _snapshot_consistency(s),
            }
            for s in snaps
        ]
        for snap in result:
            _LOGGER.info(
                "VM snapshot: %s | %s | %s | locked=%s",
                snap["gsnap_id"], snap["description"], snap["time"],
                snap["is_user_locked"],
            )
        return {"snapshots": result}

    async def restore_vm_snapshot(call: ServiceCall):
        """Restore a virtual machine from a snapshot."""
        config = _get_nas_config(call, require_target=True)
        if not config:
            _LOGGER.error("No NAS config found")
            return

        vm_name = call.data.get(ATTR_VM_NAME)
        snapshot_id = call.data.get(ATTR_SNAPSHOT_ID)

        def _run():
            virt, guest_id = _vm_client(config, vm_name)
            if not guest_id:
                _LOGGER.error("VM not found: %s", vm_name)
                return
            virt.restore_snapshot(guest_id, snapshot_id)

        await _run_guarded("Restore VM snapshot", _run)
        _LOGGER.info("VM restored from snapshot %s for %s", snapshot_id, vm_name)

    async def list_vm(call: ServiceCall):
        """List all virtual machines with their status and details."""
        config = _get_nas_config(call)
        if not config:
            _LOGGER.error("No NAS config found")
            return {"vms": []}

        vm_name = call.data.get(ATTR_VM_NAME)

        def _run():
            _virt, guests = _vm_guests(config)
            return guests

        try:
            guests = await hass.async_add_executor_job(_run)
        except Exception as exc:
            _LOGGER.error("VM list failed: %s", exc)
            return {"vms": [], "error": str(exc)}
        result = [
            {
                "guest_id": g.get("guest_id"),
                "guest_name": g.get("guest_name"),
                "status": g.get("status"),
                "autorun": g.get("autorun"),
                "vcpu_num": g.get("vcpu_num"),
                "vram_size": g.get("vram_size"),
                "storage_id": g.get("storage_id"),
                "storage_name": g.get("storage_name"),
                "description": g.get("description"),
                "vdisks": g.get("vdisks", []),
                "vnics": g.get("vnics", []),
            }
            for g in guests
            if not vm_name or g.get("guest_name") == vm_name
        ]
        return {"vms": result}

    # Register all services
    hass.services.async_register(DOMAIN, SERVICE_CREATE_SNAPSHOT, create_snapshot)
    hass.services.async_register(DOMAIN, SERVICE_DELETE_SNAPSHOT, delete_snapshot)
    hass.services.async_register(DOMAIN, SERVICE_RESTART_CONTAINER, restart_container)
    hass.services.async_register(
        DOMAIN, SERVICE_UPDATE_CONTAINER, update_container,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(DOMAIN, SERVICE_RUN_SECURITY_SCAN, run_security_scan)
    hass.services.async_register(
        DOMAIN, SERVICE_CREATE_VM_SNAPSHOT, create_vm_snapshot,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(DOMAIN, SERVICE_DELETE_VM_SNAPSHOT, delete_vm_snapshot)
    hass.services.async_register(
        DOMAIN, SERVICE_LIST_VM_SNAPSHOTS, list_vm_snapshots,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(DOMAIN, SERVICE_RESTORE_VM_SNAPSHOT, restore_vm_snapshot)
    hass.services.async_register(
        DOMAIN, SERVICE_LIST_VM, list_vm,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN, SERVICE_LIST_PACKAGES, list_packages,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN, SERVICE_CHECK_DSM_UPDATE, check_dsm_update,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN, SERVICE_UPDATE_PACKAGE, update_package,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN, SERVICE_DOWNLOAD_DSM_UPDATE, download_dsm_update,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN, SERVICE_INSTALL_DSM_UPDATE, install_dsm_update,
        supports_response=SupportsResponse.OPTIONAL,
    )
