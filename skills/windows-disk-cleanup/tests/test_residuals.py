from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import helpers

helpers.setup_env()

from disk_cleanup.residuals import collect_residuals


def empty_system_data():
    return 0, '{"registry": [], "appx": [], "appx_allusers": [], "processes": []}', ""


class ResidualFilesystemTests(unittest.TestCase):
    def test_collects_deterministic_residuals_and_ignores_unrelated_names(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            files = {
                "AppData/Local/Foo Files/cache.bin": 5,
                "AppData/Roaming/Foo/config.dat": 7,
                "AppData/Local/CrashDumps/foo.exe.123.dmp": 11,
                "Program Files/Foo/Foo.exe": 13,
                "Microsoft/Windows/Start Menu/Programs/Foo.lnk": 1,
                "Documents/FooBar/data.txt": 100,
                "Documents/NotFoo/data.txt": 100,
                "Documents/Foo Notes/data.txt": 100,
                "Documents/Foo.txt": 100,
            }
            for relative, size in files.items():
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"x" * size)

            with mock.patch(
                "disk_cleanup.residuals._run_powershell",
                return_value=empty_system_data(),
            ):
                result = collect_residuals(["Foo", "foo.exe"], roots=[root])

            paths = {item["path"] for item in result["matches"]}
            self.assertIn(str(root / "AppData" / "Local" / "Foo Files"), paths)
            self.assertIn(str(root / "AppData" / "Roaming" / "Foo"), paths)
            self.assertIn(
                str(root / "AppData" / "Local" / "CrashDumps" / "foo.exe.123.dmp"),
                paths,
            )
            self.assertIn(str(root / "Program Files" / "Foo"), paths)
            self.assertIn(
                str(root / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Foo.lnk"),
                paths,
            )
            self.assertNotIn(str(root / "Documents" / "FooBar"), paths)
            self.assertNotIn(str(root / "Documents" / "NotFoo"), paths)
            self.assertNotIn(str(root / "Documents" / "Foo Notes"), paths)
            self.assertNotIn(str(root / "Documents" / "Foo.txt"), paths)
            self.assertEqual(result["summary"]["total"], 5)
            self.assertEqual(result["summary"]["total_size"], 37)
            self.assertEqual(result["errors"], [])

            foo_files = next(
                item for item in result["matches"] if item["path"].endswith("Foo Files")
            )
            self.assertEqual(foo_files["source"], "appdata")
            self.assertEqual(foo_files["size"], 5)
            self.assertIsNotNone(foo_files["mtime"])

    def test_chinese_name_is_supported(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = root / "AppData" / "Roaming" / "微信"
            target.mkdir(parents=True)
            with mock.patch(
                "disk_cleanup.residuals._run_powershell",
                return_value=empty_system_data(),
            ):
                result = collect_residuals("微信", roots=[root])
            self.assertEqual([item["path"] for item in result["matches"]], [str(target)])

    def test_empty_residual_directory_is_reported_with_zero_size(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "Foo").mkdir()
            with mock.patch(
                "disk_cleanup.residuals._run_powershell",
                return_value=empty_system_data(),
            ):
                result = collect_residuals("Foo", roots=[root])
            self.assertEqual(len(result["matches"]), 1)
            self.assertEqual(result["matches"][0]["kind"], "dir")
            self.assertEqual(result["matches"][0]["size"], 0)

    def test_empty_search_root_returns_no_matches(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch(
                "disk_cleanup.residuals._run_powershell",
                return_value=empty_system_data(),
            ):
                result = collect_residuals("Foo", roots=[td])
            self.assertEqual(result["matches"], [])
            self.assertEqual(result["summary"]["total"], 0)

    def test_roots_limit_filesystem_search(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            scope = base / "scope"
            outside = base / "outside"
            (scope / "Foo").mkdir(parents=True)
            (outside / "Foo").mkdir(parents=True)
            with mock.patch(
                "disk_cleanup.residuals._run_powershell",
                return_value=empty_system_data(),
            ):
                result = collect_residuals("Foo", roots=[scope])
            self.assertEqual(
                [item["path"] for item in result["matches"]],
                [str(scope / "Foo")],
            )

    def test_scan_does_not_open_file_contents(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = root / "Foo"
            target.mkdir()
            (target / "cache.bin").write_bytes(b"payload")
            with mock.patch(
                "disk_cleanup.residuals._run_powershell",
                return_value=empty_system_data(),
            ), mock.patch("builtins.open", side_effect=AssertionError("file content read")):
                result = collect_residuals("Foo", roots=[root])
            self.assertEqual(len(result["matches"]), 1)
            self.assertEqual(result["matches"][0]["size"], 7)


class ResidualSystemMetadataTests(unittest.TestCase):
    def setUp(self):
        self.data = {
            "registry": [
                {
                    "key_path": r"HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\Foo",
                    "display_name": "Foo Suite",
                    "publisher": "Acme",
                    "install_location": r"C:\Apps\Foo",
                    "display_icon": r"C:\Apps\Foo\foo.exe",
                    "uninstall_string": r'"C:\Apps\Foo\uninstall.exe"',
                },
                {
                    "key_path": r"HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\Bar",
                    "display_name": "Bar",
                    "publisher": "Other",
                    "install_location": r"C:\Apps\Bar",
                    "display_icon": "",
                    "uninstall_string": "",
                },
            ],
            "appx": [
                {
                    "name": "Acme.Foo",
                    "package_full_name": "Acme.Foo_1.0.0.0_x64",
                    "package_family_name": "Acme.Foo_1.0",
                    "publisher": "CN=Acme",
                    "install_location": r"C:\Apps\FooAppx",
                }
            ],
            "appx_allusers": [],
            "processes": [
                {
                    "name": "foo",
                    "path": r"C:\Apps\Foo\foo.exe",
                    "pid": 123,
                }
            ],
        }

    def test_registry_appx_and_process_matches(self):
        with mock.patch(
            "disk_cleanup.residuals._run_powershell",
            return_value=(0, json.dumps(self.data), ""),
        ):
            result = collect_residuals(["Foo", "Acme"], roots=[])
        sources = {item["source"] for item in result["matches"]}
        self.assertEqual(sources, {"registry_hklm", "appx", "process"})
        self.assertEqual(result["summary"]["total"], 3)
        process = next(item for item in result["matches"] if item["source"] == "process")
        self.assertEqual(process["path"], r"C:\Apps\Foo\foo.exe")
        appx = next(item for item in result["matches"] if item["source"] == "appx")
        self.assertEqual(appx["path"], r"C:\Apps\FooAppx")

    def test_executable_name_matches_registry_icon_and_process(self):
        with mock.patch(
            "disk_cleanup.residuals._run_powershell",
            return_value=(0, json.dumps(self.data), ""),
        ):
            result = collect_residuals("foo.exe", roots=[])
        sources = {item["source"] for item in result["matches"]}
        self.assertEqual(sources, {"registry_hklm", "process"})

    def test_executable_name_matches_process_when_path_is_unavailable(self):
        data = dict(self.data)
        data["registry"] = []
        data["processes"] = [{"name": "foo", "path": "", "pid": 123}]
        with mock.patch(
            "disk_cleanup.residuals._run_powershell",
            return_value=(0, json.dumps(data), ""),
        ):
            result = collect_residuals("foo.exe", roots=[])
        self.assertEqual(
            [(item["source"], item["path"]) for item in result["matches"]],
            [("process", "foo")],
        )

    def test_powershell_unavailable_degrades_and_records(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "Foo").mkdir()
            with mock.patch(
                "disk_cleanup.residuals._run_powershell",
                return_value=(127, "", "PowerShell 不可用"),
            ):
                result = collect_residuals("Foo", roots=[root])
            self.assertEqual(len(result["matches"]), 1)
            self.assertTrue(result["errors"])
            self.assertEqual(result["errors"][0]["source"], "powershell")
            self.assertTrue(
                any("PowerShell 不可用" in item for item in result["limitations"])
            )

    def test_powershell_timeout_degrades_and_records(self):
        with mock.patch(
            "disk_cleanup.residuals._run_powershell",
            return_value=(124, "", "PowerShell 超时"),
        ):
            result = collect_residuals("Foo", roots=[])
        self.assertEqual(result["matches"], [])
        self.assertTrue(result["errors"])
        self.assertTrue(any("超时" in item for item in result["limitations"]))

    def test_partial_powershell_error_does_not_block_other_sources(self):
        data = dict(self.data)
        data["appx_allusers_error"] = "access denied"
        with mock.patch(
            "disk_cleanup.residuals._run_powershell",
            return_value=(0, __import__("json").dumps(data), ""),
        ):
            result = collect_residuals("Foo", roots=[])
        self.assertEqual(result["summary"]["total"], 3)
        self.assertTrue(
            any(item["source"] == "appx_allusers" for item in result["errors"])
        )


class ResidualInputTests(unittest.TestCase):
    def test_empty_query_is_reported_as_input_error(self):
        result = collect_residuals("", roots=[])
        self.assertEqual(result["matches"], [])
        self.assertEqual(result["errors"][0]["source"], "input")


if __name__ == "__main__":
    unittest.main()
