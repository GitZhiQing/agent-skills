from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import helpers

helpers.setup_env()

from disk_cleanup.selection import (
    Selection,
    SelectionError,
    entry_map,
    load_scan,
    load_selection,
    resolve_plan_file,
    validate_selection,
)


class SelectionSchema3Tests(unittest.TestCase):
    def _fixture(self, tmp: Path):
        root = helpers.make_fixture(tmp / "fixture")
        out = tmp / "out"
        scan = helpers.scan_fixture(root, output_dir=out)
        helpers.write_scan(scan, out)
        scan_dict = json.loads((out / "scan.json").read_text(encoding="utf-8"))
        return out, scan_dict

    def _payload(self, out: Path, scan, paths):
        return {
            "skill": "windows-disk-cleanup",
            "schema": 3,
            "scan_id": scan["scan_id"],
            "scan_file": str(out / "scan.json"),
            "root": scan["root"],
            "mode": "recycle",
            "modes": {},
            "plan_id": "recommended",
            "plan_file": str(out / "plan.json"),
            "plan_hash": "a" * 64,
            "opt_ins": ["caution"],
            "confirmed": False,
            "paths": paths,
        }

    def test_schema3_roundtrip_and_validation_metadata(self):
        with tempfile.TemporaryDirectory(prefix="wdc-sel-") as tmp:
            tmp_path = Path(tmp)
            out, scan = self._fixture(tmp_path)
            paths = [
                helpers.entry_by_suffix(scan, "AppData\\Local\\Temp")["path"],
                helpers.entry_by_suffix(scan, "node_modules")["path"],
            ]
            selection_file = out / "selection.plan.json"
            selection_file.write_text(
                json.dumps(self._payload(out, scan, paths), ensure_ascii=False),
                encoding="utf-8",
            )
            selection = load_selection(str(selection_file))
            self.assertEqual(selection.schema, 3)
            self.assertEqual(selection.plan_id, "recommended")
            self.assertEqual(selection.plan_hash, "a" * 64)
            self.assertEqual(selection.opt_ins, ["caution"])
            self.assertFalse(selection.confirmed)

            validation = validate_selection(load_scan(str(out / "scan.json")), selection)
            self.assertEqual(validation.plan_id, "recommended")
            self.assertEqual(validation.plan_hash, "a" * 64)
            self.assertEqual(validation.opt_ins, ["caution"])
            data = validation.to_dict()
            self.assertEqual(data["plan_id"], "recommended")
            self.assertEqual(data["plan_file"], str(out / "plan.json"))

    def test_schema3_requires_plan_fields_and_valid_hash(self):
        with tempfile.TemporaryDirectory(prefix="wdc-sel-") as tmp:
            tmp_path = Path(tmp)
            out, scan = self._fixture(tmp_path)
            path = helpers.entry_by_suffix(scan, "AppData\\Local\\Temp")["path"]
            base = self._payload(out, scan, [path])

            for field in ("plan_id", "plan_file", "plan_hash"):
                with self.subTest(field=field):
                    payload = dict(base)
                    payload.pop(field)
                    selection_file = out / f"bad-{field}.json"
                    selection_file.write_text(json.dumps(payload), encoding="utf-8")
                    with self.assertRaises(SelectionError):
                        load_selection(str(selection_file))

            payload = dict(base)
            payload["plan_hash"] = "not-a-hash"
            selection_file = out / "bad-hash.json"
            selection_file.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaises(SelectionError) as ctx:
                load_selection(str(selection_file))
            self.assertIn("plan_hash", str(ctx.exception))

    def test_schema3_rejects_illegal_opt_ins(self):
        with tempfile.TemporaryDirectory(prefix="wdc-sel-") as tmp:
            tmp_path = Path(tmp)
            out, scan = self._fixture(tmp_path)
            path = helpers.entry_by_suffix(scan, "AppData\\Local\\Temp")["path"]
            payload = self._payload(out, scan, [path])
            payload["opt_ins"] = ["caution", "burn"]
            selection_file = out / "bad-opt.json"
            selection_file.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaises(SelectionError) as ctx:
                load_selection(str(selection_file))
            self.assertIn("opt_ins", str(ctx.exception))

    def test_schema4_is_rejected(self):
        with tempfile.TemporaryDirectory(prefix="wdc-sel-") as tmp:
            tmp_path = Path(tmp)
            out, scan = self._fixture(tmp_path)
            path = helpers.entry_by_suffix(scan, "AppData\\Local\\Temp")["path"]
            selection_file = helpers.write_selection(out, scan, [path], schema=4)
            with self.assertRaises(SelectionError) as ctx:
                load_selection(str(selection_file))
            self.assertIn("schema", str(ctx.exception))

    def test_resolve_plan_file_precedence(self):
        selection = Selection(
            scan_id="x",
            paths=["C:\\Temp\\a"],
            plan_file=r"plans\plan.json",
        )
        selection_file = r"C:\data\wdc\selection.plan.json"
        self.assertEqual(
            resolve_plan_file(selection, selection_file, r"C:\other\plan.json"),
            r"C:\other\plan.json",
        )
        self.assertEqual(
            resolve_plan_file(selection, selection_file),
            r"C:\data\wdc\plans\plan.json",
        )
        fallback = Selection(scan_id="x", paths=["C:\\Temp\\a"])
        self.assertEqual(
            resolve_plan_file(fallback, selection_file),
            r"C:\data\wdc\plan.json",
        )

    def test_entry_map_is_public(self):
        scan = {
            "entries": [
                {"path": r"C:\Temp\A", "recommendation": "safe"},
            ]
        }
        mapping = entry_map(scan)
        self.assertIn(r"c:\temp\a", mapping)


if __name__ == "__main__":
    unittest.main()
