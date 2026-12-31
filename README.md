# Home Assistant Synology Pro

A comprehensive Home Assistant custom integration for Synology NAS, exposing
**all** DSM subsystems as sensors, binary sensors, switches, update entities,
and services, powered by [`synology-api`](https://github.com/N4S4/synology-api).

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-41BDF5.svg?style=for-the-badge)](https://github.com/hacs/integration)
[![License: GPL-3.0](https://img.shields.io/badge/license-GPL--3.0-blue.svg?style=for-the-badge)](LICENSE)

<p align="center">
  <a href="https://my.home-assistant.io/redirect/hacs_repository/?owner=N4S4&repository=homeassistant-synology-pro&category=integration">
    <img src="https://my.home-assistant.io/badges/hacs_repository.svg" alt="Open your Home Assistant instance and open a repository inside the Home Assistant Community Store." />
  </a>
</p>

---

## Features

All sensors, binary sensors, and switches are **dynamically discovered**
from your NAS via the [`synology-api`](https://github.com/N4S4/synology-api)
library. No hardcoded entities.

### Sensors (~20 enabled by default, 2,000+ available)
- **System:** model, DSM version, serial, RAM, CPU temperature, uptime
- **Performance:** CPU utilization, memory utilization
- **Health:** system health status, overall status, DSM update available
- **Security:** security advisor rating and general info
- **Docker:** container count (total)
- **Downloads:** active download count
- **File Station:** service status

### Additional Modules (disabled by default, enable as needed)
- **Storage:** volume info, per-disk temperature, SMART status
- **Network:** interface details, firewall, DDNS, QuickConnect
- **Docker:** per-container stats, images, resources
- **Security Advisor:** scan results, login activity, checklist
- **Audio Station, Photos, VPN, Virtualization, Cloud Sync, DHCP, LDAP**
- **Log Center, Snapshots, Backup, Certificates, Users, Shares, Groups**
- **USB Copy, Note Station, Drive Admin Console, and more**

### Update entities
- DSM firmware and Package Center packages appear in Settings > Updates.
- Packages with a pending update can be installed from the panel.
- DSM installs are opt-in and reboot the NAS.

### Services (callable from automations)
- `synology_pro.create_snapshot`: Create a share snapshot
- `synology_pro.delete_snapshot`: Delete a share snapshot
- `synology_pro.restart_container`: Restart a Docker container
- `synology_pro.update_container`: Pull latest image & recreate
- `synology_pro.run_security_scan`: Trigger Security Advisor scan
- `synology_pro.create_vm_snapshot`: Snapshot a virtual machine
- `synology_pro.delete_vm_snapshot`: Delete a VM snapshot
- `synology_pro.list_vm_snapshots`: List a VM's snapshots
- `synology_pro.restore_vm_snapshot`: Restore a VM from a snapshot
- `synology_pro.list_vm`: List virtual machines
- `synology_pro.list_packages`: List installed Package Center packages
- `synology_pro.update_package`: Download and install a package update
- `synology_pro.check_dsm_update`: Check for a DSM firmware update
- `synology_pro.download_dsm_update`: Download the DSM firmware update
- `synology_pro.install_dsm_update`: Install the downloaded DSM update

Every service has a **NAS** field, a device selector that lists the Synology Pro
devices. Pick the NAS there and the call runs against it. Without it, with one
NAS configured, the call applies to that one. With several NAS configured, a
call that changes anything on the NAS is rejected until the NAS is picked, so it
cannot hit the wrong device. A device that does not belong to a loaded Synology
Pro entry is refused as well, instead of falling back to another NAS.

```yaml
action: synology_pro.restart_container
data:
  device_id: 0123456789abcdef0123456789abcdef
  container_id: plex
```

The field is `device_id`, the same attribute Home Assistant uses for service
targets, so a YAML call written with `target: device_id: ...` keeps working.

### Container updates

`synology_pro.update_container` takes the container name in `container_id`,
pulls its image again and then recreates the container with the same ports,
volumes and environment. The container is stopped while this happens. A
container built from a local image has no registry copy to pull and is
refused. It works through `containers`, `pull_image`, `pull_image_status`,
`delete_container` and `start_container` of the 2027.1.0 library; with an
older library the call fails before touching the container.

### VM Snapshots (Virtual Machine Manager)

These services snapshot and roll back virtual machines running on your NAS
through [Virtual Machine Manager](https://www.synology.com/dsm/feature/virtual_machine_manager).
They are **call-only** services: they create no entities, so nothing shows up
on your dashboard. Trigger them from automations or
**Developer Tools → Services**.

The snapshot calls take a `vm_name` field, which must match the VM name
shown in Virtual Machine Manager exactly (it is case-sensitive).

The flow is list → act:

1. `synology_pro.list_vm` returns the VMs and their state. Use `guest_name`
   as the `vm_name` for the snapshot calls. It takes an optional `vm_name`
   filter.
2. `synology_pro.list_vm_snapshots` with a `vm_name` returns the snapshots,
   newest first. Each carries a `gsnap_id`, `description`, `time`,
   `is_user_locked` and `status`. The optional `limit` caps the result.
3. Pass that `gsnap_id` to `delete_vm_snapshot` or `restore_vm_snapshot`.

| Service | Fields | Response |
|---------|--------|----------|
| `list_vm` | `vm_name` (optional) | `vms` list |
| `create_vm_snapshot` | `vm_name`, `description` (optional), `lock` (optional) | none |
| `list_vm_snapshots` | `vm_name`, `limit` (optional) | `snapshots` list (below) |
| `delete_vm_snapshot` | `vm_name`, `snapshot_id` | none |
| `restore_vm_snapshot` | `vm_name`, `snapshot_id` | none |

`create_vm_snapshot` accepts an optional `lock` flag. A locked snapshot is
not removed by automatic retention. It defaults to false.

`list_vm_snapshots` responds with:

```yaml
snapshots:
  - gsnap_id: "04dc2bc8-...-gsnap-1792071191"
    description: "before upgrade"
    time: "Thu Oct 15 15:33:11 CEST 2026"
    is_user_locked: false
```

Requirements: the
[Virtual Machine Manager](https://www.synology.com/dsm/feature/virtual_machine_manager)
package installed, and a DSM account with VMM permissions. Snapshots work on
VMM **Basic** (no Pro license required).

> **Heads-up:** `restore_vm_snapshot` powers off the VM while restoring, and
> `delete_vm_snapshot` removes a snapshot permanently. Neither can be undone.

### Package and DSM updates

The integration creates update entities for the DSM firmware and for every
package installed through Package Center. They appear in
**Settings → Updates** and are checked every 6 hours. This is separate from
the sensor discovery above: the update platform adds one DSM entity and one
entity per installed package, not thousands of sensors.

- A package with a pending update shows the installed and the available
  version. **Install** asks Package Center to download and install the
  update in one call. It is the same path as `synology_pro.update_package`.
- The DSM entity shows the installed version and, when DSM reports one, the
  available firmware with its release notes. The install button is disabled
  by default because the install reboots the NAS. Enable
  **Allow DSM firmware installs from the update entity** in the integration
  options to use it. The install path is download, pre-checks, install.

Scope: this covers Package Center packages. Docker containers do not
appear. A manually uploaded spk is not in the Package Center catalogue, so
it cannot be updated from here.

#### Update services

| Service | Fields | Response |
|---------|--------|----------|
| `list_packages` | `package_id` (optional), `only_updates` (optional, default false) | `packages` list and `count` |
| `update_package` | `package_id` (required), `download_only` (optional, default false), `timeout` (optional, default 300 s), `install_timeout` (optional, default 900 s, 0 returns after the upgrade starts) | `success`, `up_to_date`, `downloaded`, `installed`, `version` |
| `check_dsm_update` | none | `available`, `version`, `title`, `release_notes`, `details` |
| `download_dsm_update` | `timeout` (optional, default 300 s, 0 returns after the start) | `success`, `started`, `completed`, `percent`, `status` |
| `install_dsm_update` | `confirm` (required true), `base` and `nano` (optional build), `lang` (optional, default `enu`) | `success`, `installing`, `note`, `steps` |

`list_packages` returns one entry per installed package with `id`, `name`,
`version`, `latest_version`, `status`, `autoupdate`, `update_available` and
`available_operation`. `only_updates` keeps only the packages with a pending
update. The service refreshes the Package Center catalogue first: DSM reports
the pending operation on the installed list only after that refresh.

`update_package` compares the catalogue version with the installed one and
then asks Package Center to download and install the update in one call. It
returns when the installed version changes or when `install_timeout`
expires; with `install_timeout: 0` it returns as soon as the install starts.
Use `download_only` to fetch the spk without installing it; the optional
`timeout` caps that download wait.

`download_dsm_update` only fetches the firmware. `install_dsm_update` runs
the DSM basic status, feasibility and pre-check calls first, stops when one
reports a blocking problem, and only then starts the install. It requires
`confirm: true`. If `base` and `nano` are omitted, the upgradeable drive
check is skipped. A dropped connection after the install call is expected:
the NAS is rebooting.

Typical DSM flow:

1. `check_dsm_update` to see whether a firmware update is available.
2. `download_dsm_update` with `timeout: 0` to start the download and return,
   or with a timeout to wait for it.
3. `install_dsm_update` with `confirm: true` after a backup.

The DSM install reboots the NAS, interrupts every service on it and cannot
be undone. The package install writes to the NAS. Test both on a
non-critical target first.

### Multiple NAS devices

You can add more than one NAS. Each device keeps its own entities, so two
devices never mix or overwrite each other, even after a reload. Each entry also
keeps its own library session, so a login for one NAS is never reused for
another.

Services are shared by every entry. To run one against a specific NAS, pick it
in the NAS field of the service. A call that leaves the field empty, with no
other indication, applies to the only NAS configured. With two or more NAS, a
service that changes state is refused until the NAS is picked.

A single NAS is added once. Two entries on the same host compute the same
entity identities, so Home Assistant rejects the second set of entities and the
registry ends up split between the two. This does not depend on the account: an
admin and a normal user with the same permissions collide in exactly the same
way, and the sensors every account can read (model, uptime, temperature, disks)
collide even when the permissions differ. Use one entry per NAS.

## Troubleshooting

### The entry is loaded but every entity is unavailable

The first probe returned nothing, so the platforms created no entities and the
registry restored the old ones as unavailable. Release 0.2.9 fails the setup in
that case, so the entry shows as an error with a retry button instead of staying
quietly empty. If you are on an older version, reload the config entry and check
that the NAS is reachable.

### The log repeats `Invalid session / SID not found`

DSM invalidated the login the library cached, and the request came back with DSM
error 119. `synology-api` keeps one session per connection and reuses it, so a
session that DSM drops (a NAS reboot, sessions disconnected from the DSM
interface, idle expiry, another login with the same device token) stays broken
and every later request fails.

Reloading the config entry does not help. The session cache is class state that
lives for the whole Home Assistant process, so a reload picks up the same dead
session. Restarting Home Assistant is what clears it.

Removing the entry and adding the NAS again does not clear it either: the cache
key is built from the connection and the account, so the new entry computes the
same key and picks up the same dead session.

1. Restart Home Assistant. If the entry comes back healthy, the cause was the
   stale session.
2. If it fails again within minutes, look for whatever else signs in to that NAS
   with the same account and the same device token.
3. To tell a NAS or credential problem from a session problem, build a client
   with `reuse_session=False` from a separate process. That path logs in fresh
   and bypasses the cache.

The library fix is prepared but not published yet: on error 119 it drops the
cached session and logs in once more. Until it ships, restarting Home
Assistant stays the answer.

## Installation

### HACS (Recommended)

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=N4S4&repository=homeassistant-synology-pro&category=integration)

1. Click the badge above (or go to HACS → Integrations → ⋮ → Custom repositories)
2. Add `https://github.com/N4S4/homeassistant-synology-pro` as an **Integration** type
3. Search for "Synology Pro" and install
4. Restart Home Assistant
5. Go to **Settings → Devices & Services → Add Integration** → search "Synology Pro"

### Manual

```bash
cd /path/to/homeassistant/config/custom_components
git clone https://github.com/N4S4/homeassistant-synology-pro.git synology_pro
```

Then restart HA and add the integration via the UI.

## Configuration

The integration uses the Home Assistant config flow (UI):

| Field | Description | Default |
|-------|-------------|---------|
| **Host** | NAS IP address or hostname | |
| **Port** | DSM port | `5001` |
| **Username** | DSM account with admin rights | |
| **Password** | DSM password | |
| **Verification code** | 2FA code (optional, only if enabled on the account) | |
| **Use SSL** | Enable HTTPS | ✅ On |
| **Verify SSL** | Validate certificate | ❌ Off |
| **DSM Version** | 6 or 7 | `7` |
| **Poll Interval** | Sensor refresh (seconds) | `60` |

If your DSM account has two-factor authentication enabled, enter the
verification code once during setup. The integration exchanges it for a
device token, stores it, and reuses it on every refresh. No further codes
are needed after the first login.

### Options

Open **Settings → Devices & Services → Synology Pro → Configure** to set:

| Option | Description | Default |
|--------|-------------|---------|
| **Allow DSM firmware installs from the update entity** | Adds the install button to the DSM update entity. The install downloads the firmware, runs the DSM pre-checks and reboots the NAS. | Off |
| **Modules to disable** | API modules the coordinator skips, so their entities are not created. Useful when a module hangs or a package is not installed. | None |

The option is read live. With it off, the DSM update entity is read only and
`synology_pro.install_dsm_update` still requires `confirm: true`.

## Automation Examples

```yaml
# Alert when NAS CPU temperature gets too high
- alias: "NAS Temperature Alert"
  trigger:
    - platform: numeric_state
      entity_id: sensor.synology_nas_192_168_1_2_core_sys_info_dsm_info_temperature
      above: 55
  action:
    - service: notify.telegram
      data:
        message: >-
          🔥 NAS is at
          {{ states('sensor.synology_nas_192_168_1_2_core_sys_info_dsm_info_temperature') }}°C!

# Get notified when a DSM update is available
- alias: "DSM Update Available"
  trigger:
    - platform: state
      entity_id: sensor.synology_nas_192_168_1_2_core_sys_info_upgrade_status_available_version
  action:
    - service: notify.telegram
      data:
        message: >-
          📦 DSM {{ states('sensor.synology_nas_192_168_1_2_core_sys_info_upgrade_status_available_version') }}
          is available!

# Create daily snapshots at 3 AM
- alias: "Daily NAS Snapshot"
  trigger:
    - platform: time
      at: "03:00:00"
  action:
    - service: synology_pro.create_snapshot
      data:
        share: "Documents"
        description: "Daily auto-snapshot"

# Weekly VM snapshot before upgrades
- alias: "Weekly VM Snapshot"
  trigger:
    - platform: time
      at: "04:00:00"
  action:
    - service: synology_pro.create_vm_snapshot
      data:
        vm_name: "proxmox"
        description: "Weekly auto-snapshot"
```

## Entities Created

All entities are dynamically discovered from your NAS via the
[`synology-api`](https://github.com/N4S4/synology-api) Python library.
**Every available API endpoint is probed** and its data exposed as sensors.

### How many entities?

The integration scans **25+ DSM modules** (System Info, Docker, Download Station,
File Station, Security Advisor, Audio Station, VPN, Virtualization, Log Center,
Snapshots, Photos, Cloud Sync, DHCP, LDAP, OAuth, USB Copy, Note Station, and more).
Depending on your NAS configuration and account permissions, this can produce
**2,000+ entities**.

> **Only ~20 entities start enabled.** Everything else is disabled by default
> and won't clutter your dashboard. You enable the ones you need manually.

### Entity naming

Entities are named dynamically based on the API response:

```
sensor.synology_nas_<ip>_<module>_<method>_<field>
binary_sensor.synology_nas_<ip>_<module>_<method>_<field>
```

Examples:
- `sensor.synology_nas_192_168_1_2_core_sys_info_dsm_info_model` → `DS218+`
- `sensor.synology_nas_192_168_1_2_core_sys_info_dsm_info_temperature` → `42`
- `sensor.synology_nas_192_168_1_2_core_sys_info_get_cpu_utilization_system_load` → `5.2`
- `binary_sensor.synology_nas_192_168_1_2_core_sys_info_dsm_info_temperature_warn` → `off`

### Enabled by default (curated ~20 entities)

Only the most useful sensors start active:

| Group | Methods | What you see |
|-------|---------|-------------|
| **System** | `dsm_info` | Model, serial, DSM version, RAM, temperature, uptime |
| **Performance** | `cpu_utilization`, `memory_utilization` | CPU load, RAM usage |
| **Health** | `system_health`, `sys_status`, `upgrade_status` | Overall health, update available |
| **Security** | `security_advisor.general_info` | Security rating |
| **Docker** | `containers.count` | Total container count |
| **Downloads** | `tasks_list.count` | Active download count |
| **File Station** | `get_info` | File Station status |

### Enabling additional entities

1. Go to **Settings → Devices & Services → Synology NAS → *N entities disabled***
2. Browse the disabled entities grouped by module
3. Enable the ones you want with one click

> **Tip for admin accounts:** if you use a DSM administrator account,
> the number of discovered entities grows significantly (2,000+). The
> curated default keeps your dashboard clean. Enable only what you need.

### Account permissions matter

The number of entities depends on your DSM account's privileges:

| Account Type | Typical Entities | Modules Available |
|-------------|-----------------|-------------------|
| **User** | ~500 | File Station, Download Station, basic info |
| **Admin** | ~2,000+ | All modules including Docker, Security Advisor, Logs, VPN, etc. |

Use a restricted account for a leaner integration, or an admin account for full visibility.

## Requirements

- Home Assistant 2024.1+
- Python 3.11+
- `synology-api >= 2027.1.0` (auto-installed)

## Contributing

Pull requests welcome! See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

GPL-3.0. See [LICENSE](LICENSE).

## Related Projects

- [synology-api](https://github.com/N4S4/synology-api): Python wrapper for Synology DSM APIs
- [synology-dashboard](https://github.com/N4S4/synology-dashboard): Web dashboard for NAS management
- [synology-api-recipes](https://github.com/N4S4/synology-api-recipes): Cookbook of ready-to-use scripts

---

© 2026 Renato Visaggio. Licensed under GPL-3.0.
