"""Constants for the Synology Pro integration."""
from __future__ import annotations

DOMAIN = "synology_pro"

# Platforms
PLATFORMS = ["sensor", "binary_sensor", "switch", "update"]

# Configuration keys
CONF_HOST = "host"
CONF_PORT = "port"
CONF_USERNAME = "username"
CONF_PASSWORD = "password"
CONF_SSL = "use_ssl"
CONF_VERIFY_SSL = "verify_ssl"
CONF_DSM_VERSION = "dsm_version"
CONF_SCAN_INTERVAL = "scan_interval"
CONF_OTP_CODE = "otp_code"
CONF_DEVICE_ID = "device_id"
CONF_ALLOW_DSM_INSTALL = "allow_dsm_install"
CONF_DISABLED_MODULES = "disabled_modules"

# Defaults
DEFAULT_PORT = 5001
DEFAULT_SSL = True
DEFAULT_VERIFY_SSL = False
DEFAULT_DSM_VERSION = 7
DEFAULT_SCAN_INTERVAL = 60

# Service names
SERVICE_CREATE_SNAPSHOT = "create_snapshot"
SERVICE_DELETE_SNAPSHOT = "delete_snapshot"
SERVICE_RESTART_CONTAINER = "restart_container"
SERVICE_UPDATE_CONTAINER = "update_container"
SERVICE_RUN_SECURITY_SCAN = "run_security_scan"
SERVICE_CREATE_VM_SNAPSHOT = "create_vm_snapshot"
SERVICE_DELETE_VM_SNAPSHOT = "delete_vm_snapshot"
SERVICE_LIST_VM_SNAPSHOTS = "list_vm_snapshots"
SERVICE_RESTORE_VM_SNAPSHOT = "restore_vm_snapshot"
SERVICE_LIST_VM = "list_vm"
SERVICE_LIST_PACKAGES = "list_packages"
SERVICE_CHECK_DSM_UPDATE = "check_dsm_update"
SERVICE_UPDATE_PACKAGE = "update_package"
SERVICE_DOWNLOAD_DSM_UPDATE = "download_dsm_update"
SERVICE_INSTALL_DSM_UPDATE = "install_dsm_update"

# Service attributes
ATTR_SHARE = "share"
ATTR_DESCRIPTION = "description"
ATTR_SNAPSHOT_NAME = "snapshot_name"
ATTR_CONTAINER_ID = "container_id"
ATTR_VM_NAME = "vm_name"
ATTR_SNAPSHOT_ID = "snapshot_id"
ATTR_LOCK = "lock"
ATTR_LIMIT = "limit"
ATTR_PACKAGE_ID = "package_id"
ATTR_ONLY_UPDATES = "only_updates"
ATTR_DOWNLOAD_ONLY = "download_only"
ATTR_TIMEOUT = "timeout"
ATTR_INSTALL_TIMEOUT = "install_timeout"
ATTR_CONFIRM = "confirm"
ATTR_BUILD_BASE = "base"
ATTR_BUILD_NANO = "nano"
ATTR_LANG = "lang"

# ── Entity priority: only these key prefixes start enabled ──────────
# Every other sensor starts DISABLED and appears under
# "Entities disabled" on the device page. User enables them manually.
# Use prefix matching: any key starting with these strings is enabled.
PRIMARY_PREFIXES: list[str] = [
    # ── System overview ──
    "core_sys_info.dsm_info.model",
    "core_sys_info.dsm_info.serial",
    "core_sys_info.dsm_info.version",
    "core_sys_info.dsm_info.temperature",
    "core_sys_info.dsm_info.ram",
    "core_sys_info.dsm_info.uptime",
    # ── Performance ──
    "core_sys_info.get_cpu_utilization",
    "core_sys_info.get_memory_utilization",
    # ── Health & status ──
    "core_sys_info.get_system_health",
    "core_sys_info.sys_status",
    "core_sys_info.upgrade_status",
    # ── Security ──
    "security_advisor.general_info",
    # ── Docker summary ──
    "docker_api.containers.count",
    # ── Download Station ──
    "downloadstation.tasks_list.count",
    # ── File Station ──
    "filestation.get_info",
    # ── Surveillance Station ──
    "surveillancestation.surveillance_station_info",
    "surveillancestation.camera_list.cameras.count",
    "surveillancestation.camera.",  # per-camera entities (status, name, events)
]


def is_entity_enabled_default(sensor_key: str) -> bool:
    """Only a curated set of ~20 sensors start active.
    
    Uses prefix matching against PRIMARY_PREFIXES.
    Everything else starts disabled → user enables from device page.
    """
    return any(sensor_key.startswith(prefix) for prefix in PRIMARY_PREFIXES)
