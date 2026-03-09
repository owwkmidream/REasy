import json
import subprocess
import sys
import unittest
from pathlib import Path


script_dir = Path(__file__).resolve().parent
project_root = next(
    (p for p in script_dir.parents if (p / "resources" / "data" / "dumps").is_dir()),
    None,
)
if project_root is None:
    raise RuntimeError("Could not locate project root (expecting resources/data/dumps)")

sys.path.insert(0, str(project_root))

from tools.rsz_user_cli import (
    load_enum_alias_catalog,
    load_enum_catalog,
    load_name_lookup_catalog,
    resolve_enum_query,
    summarize_lookup_names,
)


class TestRszUserCliQueryResolution(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.repo_root = project_root
        cls.registry_path = cls.repo_root / "resources" / "data" / "dumps" / "rszre4.json"
        cls.input_file = cls.repo_root / "ingameshoprewardsettinguserdata.user.2"

        cls.enum_catalog, cls.enum_path = load_enum_catalog(cls.repo_root, "re4", cls.registry_path)
        cls.alias_catalog, cls.alias_path = load_enum_alias_catalog(cls.repo_root, "re4", cls.registry_path)
        cls.lookup_catalog, cls.lookup_paths = load_name_lookup_catalog(cls.repo_root, "re4", cls.registry_path)

    def test_multilingual_item_query_hits_lookup(self):
        candidates = resolve_enum_query(
            "chainsaw.ItemID",
            self.enum_catalog["chainsaw.ItemID"],
            self.alias_catalog,
            self.lookup_catalog,
            "re4",
            self.registry_path,
            "Hierba verde",
            limit=5,
            min_score=0.35,
        )

        self.assertTrue(candidates)
        self.assertEqual(candidates[0]["name"], "Green Herb")
        self.assertEqual(candidates[0]["value"], 114400000)
        self.assertEqual(candidates[0]["reason"], "exact_lookup_spa")

    def test_weapon_lookup_search_hits_multilingual_name(self):
        candidates = resolve_enum_query(
            "chainsaw.WeaponID",
            self.enum_catalog["chainsaw.WeaponID"],
            self.alias_catalog,
            self.lookup_catalog,
            "re4",
            self.registry_path,
            "惩罚者",
            limit=5,
            min_score=0.35,
        )

        self.assertTrue(candidates)
        self.assertEqual(candidates[0]["name"], "Punisher")
        self.assertEqual(candidates[0]["value"], 4001)
        self.assertEqual(candidates[0]["reason"], "exact_lookup_chS")

    def test_lookup_summary_returns_multilingual_names(self):
        summary = summarize_lookup_names(
            self.lookup_catalog,
            "re4",
            self.registry_path,
            "chainsaw.ItemID",
            114400000,
        )

        self.assertIn("eng", summary)
        self.assertIn("chS", summary)
        self.assertIn("spa", summary)
        self.assertIn("Green Herb", summary["eng"])
        self.assertIn("绿色草药", summary["chS"])
        self.assertIn("Hierba verde", summary["spa"])

    def test_set_field_by_query_rejects_ambiguous_query(self):
        output_path = self.repo_root / "_test_should_not_exist.user.2"
        if output_path.exists():
            output_path.unlink()

        cmd = [
            sys.executable,
            str(self.repo_root / "tools" / "rsz_user_cli.py"),
            "set-field-by-query",
            str(self.input_file),
            "--game",
            "re4",
            "--instance",
            "51",
            "--field",
            "_Settings[0]._RewardItemId",
            "--query",
            "herb",
            "--output",
            str(output_path),
        ]
        result = subprocess.run(
            cmd,
            cwd=self.repo_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )

        self.assertEqual(result.returncode, 2)
        self.assertFalse(output_path.exists())
        json_start = result.stdout.find("{")
        self.assertNotEqual(json_start, -1, msg=result.stdout)
        payload = json.loads(result.stdout[json_start:])
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["command"], "set-field-by-query")
        self.assertIn("ambiguous", payload["error"].lower())


if __name__ == "__main__":
    unittest.main(verbosity=2)
