"""Offline tests for the update_package service handler.

Run with: python -m unittest discover -s tests -v
"""
import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_update_api_catalogue import load_services

services = load_services()

CONFIG = {"host": "nas.example.invalid", "port": 5010, "username": "offline",
          "password": "unused"}


class FakePackage:
    """Minimal Package stand-in recording what the service asks for."""

    def __init__(self, installed="1.0-1", available="1.1-2"):
        self.installed = installed
        self.available = available
        self.upgraded = False
        self.quick_call = None

    def list_installed(self, additional=None):
        version = self.available if self.upgraded else self.installed
        return {"success": True, "data": {"packages": [
            {"id": "LogCenter", "version": version,
             "additional": {"status": "running"}}]}}

    def list_installable(self):
        return {"success": True, "data": {"packages": [
            {"id": "LogCenter", "version": self.available,
             "source": "syno", "qinst": True}]}}

    def check_installation(self, package_id):
        return {"success": True, "data": {
            "is_occupied": False, "volume_path": "/volume1"}}

    def upgrade_package_quick(self, package_id, volume_path, **kwargs):
        self.quick_call = (package_id, volume_path, kwargs)
        self.upgraded = True
        return {"success": True, "data": {
            "taskid": "@SYNOPKG_DOWNLOAD_LogCenter", "progress": 1e-05}}

    def get_dowload_package_status(self, task_id):
        return {"success": True, "data": {"finished": True}}

    def download_package(self, url, package_id, checksum, filesize):
        raise AssertionError("download_package must not be called")


class FakeServices:
    def __init__(self):
        self.handlers = {}

    def has_service(self, domain, service):
        return (domain, service) in self.handlers

    def async_register(self, domain, service, handler, **kwargs):
        self.handlers[(domain, service)] = handler


class FakeHass:
    def __init__(self, config):
        self.services = FakeServices()
        self.data = {services.DOMAIN: {"entry": SimpleNamespace(config=config)}}

    async def async_add_executor_job(self, job, *args):
        return job(*args)


class UpdatePackageTests(unittest.TestCase):
    def setUp(self):
        self.hass = FakeHass(dict(CONFIG))
        asyncio.run(services.async_register_services(self.hass))
        self.handler = self.hass.services.handlers[
            (services.DOMAIN, services.SERVICE_UPDATE_PACKAGE)
        ]

    def _call(self, pkg, **data):
        call = SimpleNamespace(data={"package_id": "LogCenter", **data})
        with patch.object(services, "_package_instance", return_value=pkg):
            return asyncio.run(self.handler(call))

    def test_update_uses_the_quick_call_and_waits_for_the_version(self):
        pkg = FakePackage()
        result = self._call(pkg, install_timeout=30)
        package_id, volume_path, kwargs = pkg.quick_call
        self.assertEqual(package_id, "LogCenter")
        self.assertEqual(volume_path, "/volume1")
        self.assertTrue(kwargs["blqinst"])
        self.assertTrue(kwargs["is_syno"])
        self.assertTrue(result["success"])
        self.assertTrue(result["installed"])
        self.assertFalse(result["in_progress"])
        self.assertEqual(result["installed_version"], "1.1-2")
        self.assertEqual(result["previous_version"], "1.0-1")

    def test_system_package_falls_back_to_the_first_volume(self):
        class SystemPackage(FakePackage):
            def check_installation(self, package_id):
                return {"success": True, "data": {
                    "is_occupied": False, "volume_path": "",
                    "volume_count": 1,
                    "volume_list": [{"mount_point": "/volume1"}]}}

        pkg = SystemPackage()
        result = self._call(pkg, install_timeout=30)
        package_id, volume_path, _ = pkg.quick_call
        self.assertEqual(package_id, "LogCenter")
        self.assertEqual(volume_path, "/volume1")
        self.assertTrue(result["success"])
        self.assertTrue(result["installed"])

    def test_zero_install_timeout_returns_after_the_start(self):
        pkg = FakePackage()
        result = self._call(pkg, install_timeout=0)
        self.assertIsNotNone(pkg.quick_call)
        self.assertTrue(result["success"])
        self.assertTrue(result["in_progress"])
        self.assertFalse(result["installed"])

    def test_up_to_date_package_is_not_touched(self):
        pkg = FakePackage(installed="1.1-2")
        result = self._call(pkg)
        self.assertTrue(result["up_to_date"])
        self.assertIsNone(pkg.quick_call)
        self.assertFalse(result["installed"])

    def test_unknown_package_returns_an_error(self):
        pkg = FakePackage()
        call = SimpleNamespace(data={"package_id": "Nope"})
        with patch.object(services, "_package_instance", return_value=pkg):
            result = asyncio.run(self.handler(call))
        self.assertFalse(result["success"])
        self.assertIn("not installed", result["error"])
        self.assertIsNone(pkg.quick_call)


if __name__ == "__main__":
    unittest.main()
