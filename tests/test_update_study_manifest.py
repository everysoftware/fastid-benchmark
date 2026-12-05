"""Проверки пополнения manifest по журналам runner."""

import json
import tempfile
import unittest
from pathlib import Path

from scripts.update_study_manifest import update_manifest


class ManifestUpdateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.log = self.root / "cpu1.log"
        self.manifest = self.root / "results/studies/manifest.json"
        self.session = self.root / "results/runs/session1"
        self.session.mkdir(parents=True)

    def write_log(self, artifact=None):
        self.log.write_text(f"runner output\nArtifacts: {artifact or self.session}\nfailed\n")

    def update(self):
        return update_manifest(self.log, self.manifest, "hs256-direct-saturation-2000", repo_root=self.root)

    def test_creates_v1_manifest_even_for_failed_session(self):
        self.write_log()
        self.update()
        value = json.loads(self.manifest.read_text())
        self.assertEqual(value["schema_version"], 1)
        self.assertEqual(value["study_id"], "2026-12-04-m2m")
        self.assertEqual(
            value["entries"],
            [
                {
                    "session_path": "results/runs/session1",
                    "role": "main",
                    "cohort": "hs256-direct-saturation-2000",
                    "include": True,
                    "exclusion_reason": None,
                }
            ],
        )

    def test_malformed_log_does_not_change_manifest(self):
        self.log.write_text("Artifacts ???\n")
        with self.assertRaises(ValueError):
            self.update()
        self.assertFalse(self.manifest.exists())

    def test_rejects_artifacts_outside_runs(self):
        for path in (self.root / "elsewhere", self.root / "results/runs/../other", self.root.parent / "outside-run"):
            with self.subTest(path=path):
                self.write_log(path)
                with self.assertRaises(ValueError):
                    self.update()
        self.assertFalse(self.manifest.exists())

    def test_repeated_log_is_idempotent_and_preserves_excluded_control(self):
        self.write_log()
        self.update()
        self.update()
        value = json.loads(self.manifest.read_text())
        self.assertEqual(len(value["entries"]), 1)
        value["entries"][0].update(role="control", include=False, exclusion_reason="diagnostic errors")
        self.manifest.write_text(json.dumps(value))
        self.update()
        self.assertEqual(json.loads(self.manifest.read_text()), value)

    def test_first_artifacts_line_is_authoritative(self):
        self.write_log()
        with self.log.open("a") as stream:
            stream.write("Artifacts: /tmp/unrelated\n")
        self.update()
        value = json.loads(self.manifest.read_text())
        self.assertEqual(value["entries"][0]["session_path"], "results/runs/session1")


if __name__ == "__main__":
    unittest.main()
