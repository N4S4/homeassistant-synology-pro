"""Offline regression tests with real synology-api 0.9.6.1 clients.

Run with: python -m unittest discover -s tests -v
Only the unused Home Assistant registration layer and NAS transport are stubbed.
"""
import importlib.util
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from synology_api.base_api import BaseApi
from synology_api.core_package import Package


def load_services():
    root = Path(__file__).resolve().parents[1] / "custom_components/synology_pro"
    package = ModuleType("catalogue_test")
    package.__path__ = [str(root)]
    homeassistant = ModuleType("homeassistant")
    const = ModuleType("homeassistant.const")
    const.ATTR_AREA_ID = "area_id"
    const.ATTR_DEVICE_ID = "device_id"
    const.ATTR_ENTITY_ID = "entity_id"
    core = ModuleType("homeassistant.core")
    core.HomeAssistant = core.ServiceCall = object
    exceptions = ModuleType("homeassistant.exceptions")
    exceptions.HomeAssistantError = type("HomeAssistantError", (Exception,), {})
    exceptions.ServiceValidationError = type(
        "ServiceValidationError", (Exception,), {}
    )
    helpers = ModuleType("homeassistant.helpers")
    service = ModuleType("homeassistant.helpers.service")

    class SupportsResponse:
        NONE = "none"
        OPTIONAL = "optional"
        ONLY = "only"

    service.SupportsResponse = SupportsResponse
    coordinator = ModuleType("homeassistant.helpers.update_coordinator")
    coordinator.DataUpdateCoordinator = object
    device_registry = ModuleType("homeassistant.helpers.device_registry")
    entity_registry = ModuleType("homeassistant.helpers.entity_registry")
    device_registry.async_get = lambda hass: SimpleNamespace(
        async_get=lambda device_id: None, devices=[]
    )
    entity_registry.async_get = lambda hass: SimpleNamespace(
        async_get=lambda entity_id: None
    )
    helpers.service = service
    helpers.update_coordinator = coordinator
    helpers.device_registry = device_registry
    helpers.entity_registry = entity_registry
    homeassistant.const = const
    homeassistant.core = core
    homeassistant.exceptions = exceptions
    homeassistant.helpers = helpers
    with patch.dict(sys.modules, {
        "catalogue_test": package,
        "homeassistant": homeassistant,
        "homeassistant.const": const,
        "homeassistant.core": core,
        "homeassistant.exceptions": exceptions,
        "homeassistant.helpers": helpers,
        "homeassistant.helpers.device_registry": device_registry,
        "homeassistant.helpers.entity_registry": entity_registry,
        "homeassistant.helpers.service": service,
        "homeassistant.helpers.update_coordinator": coordinator,
    }):
        spec = importlib.util.spec_from_file_location("catalogue_test.services", root / "services.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


services = load_services()


class UpdateCatalogueTests(unittest.TestCase):
    def setUp(self):
        self.config = {"host": "nas.example.invalid", "port": 5010,
                       "username": "offline", "password": "unused"}
        self.filtered = {"SYNO.FileStation.Info": {"path": "entry.cgi", "minVersion": 1}}
        self.full = {**self.filtered, **{name: {"path": "entry.cgi", "minVersion": 1, "maxVersion": 2}
                     for name in ("SYNO.Core.Package", "SYNO.Core.Package.Server", "SYNO.Core.Upgrade.Server")}}
        self.request = Mock(side_effect=self.respond)
        self.session = SimpleNamespace(app_api_list=self.filtered, full_api_list=self.full,
                                       request_data=self.request, request_multi_datas=Mock(),
                                       sid="offline", base_url="https://nas.example.invalid/webapi/")
        key = (False, self.config["host"], "5010", "offline", True, False, 7)
        for attribute, value in (("_sessions", {key: self.session}), ("_session_holders", {}), ("shared_session", self.session)):
            replacement = patch.object(BaseApi, attribute, value)
            replacement.start()
            self.addCleanup(replacement.stop)
        self.login = patch("synology_api.base_api.syn.Authentication", side_effect=AssertionError("Unexpected new NAS login"))
        self.login.start()
        self.addCleanup(self.login.stop)

    @staticmethod
    def respond(api, path, parameters, *args, **kwargs):
        if api == "SYNO.Core.Package.Server":
            return {"success": True, "data": {"packages": [{"id": "OAuthService", "version": "2.0"}]}}
        if api == "SYNO.Core.Package":
            return {"success": True, "data": {"packages": [
                {"id": "OAuthService", "name": "OAuth Service", "version": "1.0",
                 "additional": {"status": "running", "available_operation": "upgrade"}},
                {"id": "FileStation", "name": "File Station", "version": "1.0", "additional": {"status": "running"}},
            ]}}
        if api == "SYNO.Core.Upgrade.Server":
            return {"success": True, "data": {"update": {"available": False}}}
        raise AssertionError("Unexpected API: " + api)

    def test_library_reproduces_filtered_session_key_error(self):
        client = Package(self.config["host"], 5010, "offline", "unused", secure=True, cert_verify=False)
        with self.assertRaisesRegex(KeyError, "SYNO.Core.Package.Server"):
            client.list_installable()
        self.request.assert_not_called()

    def test_installed_packages_and_pending_version_are_recovered(self):
        result = services._list_packages_sync(self.config)
        self.assertEqual(result["count"], 2)
        self.assertEqual(result["packages"][0]["latest_version"], "2.0")
        self.assertTrue(result["packages"][0]["update_available"])
        self.assertFalse(result["packages"][1]["update_available"])
        self.assertEqual({call.args[2]["method"] for call in self.request.call_args_list}, {"list"})

    def test_package_filters_still_apply(self):
        self.assertEqual(services._list_packages_sync(self.config, only_updates=True)["count"], 1)
        self.assertEqual(services._list_packages_sync(self.config, package_id="FileStation")["packages"][0]["id"], "FileStation")

    def test_dsm_check_recovers_without_installing(self):
        self.assertFalse(services._check_dsm_update_sync(self.config)["available"])
        self.assertEqual(self.request.call_count, 1)
        self.assertEqual(self.request.call_args.args[2]["method"], "check")

    def test_all_service_clients_use_private_catalogue_without_mutating_session(self):
        for factory in (services._package_instance, services._sysinfo_instance, services._core_upgrade_instance):
            client = factory(self.config)
            self.assertIn("SYNO.Core.Package.Server", client.core_list)
            self.assertIsNot(client.core_list, self.session.app_api_list)
        self.assertEqual(list(self.filtered), ["SYNO.FileStation.Info"])
        self.assertIs(BaseApi.shared_session, self.session)

    def test_genuinely_unadvertised_api_is_not_invented(self):
        del self.full["SYNO.Core.Package.Server"]
        with self.assertRaisesRegex(KeyError, "SYNO.Core.Package.Server"):
            services._list_packages_sync(self.config)
        self.request.assert_not_called()

    def test_complete_session_stays_functional(self):
        self.session.app_api_list = dict(self.full)
        self.assertEqual(services._list_packages_sync(self.config)["count"], 2)


if __name__ == "__main__":
    unittest.main()
