"""Проверки научного анализатора на независимых синтетических данных."""

import csv
import json
import tempfile
import unittest
from pathlib import Path

from analyzer.study import analyze, memory_mib, resource_metrics


class ResourceTests(unittest.TestCase):
    def test_units_do_not_confuse_decimal_and_binary(self):
        self.assertEqual(memory_mib("1GiB / 4GiB"), 1024)
        self.assertAlmostEqual(memory_mib("1GB / 4GB"), 1e9 / 2**20)
        self.assertEqual(memory_mib("1024KiB"), 1)
        self.assertIsNone(memory_mib("garbage"))

    def test_clipped_trapezoid_and_synchronous_sum(self):
        samples = [
            {
                "timestamp": t,
                "containers": [
                    {"Name": "authentik-server", "CPUPerc": f"{cpu}%", "MemUsage": f"{ram}MiB"},
                    {"Name": "authentik-worker", "CPUPerc": "100%", "MemUsage": f"{110 - ram}MiB"},
                    {"Name": "postgresql", "CPUPerc": "100%", "MemUsage": "10MiB"},
                ],
            }
            for t, cpu, ram in [(0, 0, 100), (10, 200, 10), (20, 400, 100)]
        ]
        rows, _ = resource_metrics(samples, {}, "authentik", 5, 15)
        backend = next(r for r in rows if r["component"] == "backend")
        iam = next(r for r in rows if r["component"] == "iam")
        self.assertEqual(backend["cpu_seconds"], 40)
        self.assertEqual(backend["cpu_mean_cores"], 4)
        self.assertEqual(backend["ram_sampled_peak_mib"], 120)
        self.assertEqual(iam["ram_sampled_peak_mib"], 110)

    def test_gap_and_missing_components_are_na(self):
        samples = [
            {"timestamp": t, "containers": [{"Name": "fastid-server", "CPUPerc": "100%", "MemUsage": "20MiB"}]}
            for t in (0, 30)
        ]
        rows, _ = resource_metrics(samples, {}, "fastid", 0, 30)
        row = next(r for r in rows if r["component"] == "backend")
        self.assertIsNone(row["cpu_seconds"])
        self.assertIsNone(row["ram_mean_mib"])
        self.assertIn("gap", row["resource_flags"])


class StudyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)

    def write(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value))

    def fixture(self, name="run", image="sha:one", cpu=1, failures=0):
        session = self.root / "results" / "runs" / name
        self.write(
            session / "session.json",
            {
                "options": {
                    "users": 2000,
                    "duration": 20,
                    "warmup": 120,
                    "request_timeout": 10,
                    "database_mode": "direct",
                    "mode": "saturation",
                }
            },
        )
        self.write(session / "status.json", {"state": "complete"})
        self.write(
            session / "trials.json",
            [
                {
                    "system": "fastid",
                    "cpu": cpu,
                    "repeat": 1,
                    "mode": "saturation",
                    "database_mode": "direct",
                    "outcome": "all_success",
                    "quality_flags": [],
                }
            ],
        )
        trial = session / "001_fastid_cpu1_r1"
        self.write(trial / "phase.json", {"measurement_start": 10, "measurement_end": 30, "users": 2000})
        deployment = {
            "containers": [{"service": "fastid-server", "name": "fastid-server", "image_id": image}],
            "tuning": {"fastid-server": {"FASTID_GUNICORN_WORKERS": str(cpu)}},
        }
        self.write(trial / "deployment.json", deployment)
        self.write(trial / "deployment_after.json", deployment)
        self.write(trial / "token.json", {"algorithm": "HS256"})
        self.write(trial / "token_after.json", {"algorithm": "HS256"})
        with (trial / "token_stats.csv").open("w") as stream:
            writer = csv.DictWriter(
                stream, fieldnames=["Name", "Request Count", "Failure Count", "Requests/s", "50%", "95%", "99%"]
            )
            writer.writeheader()
            writer.writerow(
                {
                    "Name": "Aggregated",
                    "Request Count": 200,
                    "Failure Count": failures,
                    "Requests/s": 999,
                    "50%": 5,
                    "95%": 30,
                    "99%": 70,
                }
            )
        samples = [
            {"timestamp": t, "containers": [{"Name": "fastid-server", "CPUPerc": "100%", "MemUsage": "20MiB"}]}
            for t in (0, 10, 20, 30, 40)
        ]
        (trial / "resources.jsonl").write_text("\n".join(json.dumps(s) for s in samples))
        return {
            "session_path": str(session.relative_to(self.root)),
            "role": "main",
            "cohort": "a",
            "include": True,
            "exclusion_reason": None,
        }

    def run_study(self, entries, *, plots=False):
        manifest = self.root / "manifest.json"
        self.write(manifest, {"schema_version": 1, "study_id": "test", "entries": entries})
        return analyze(manifest, self.root / "out", repo_root=self.root, plots=plots)

    def test_completed_trial_remains_eligible_when_later_session_was_stopped(self):
        entry = self.fixture(failures=20)
        entry["role"] = "control"
        bad = self.fixture("incomplete")
        bad["role"] = "control"
        self.write(self.root / bad["session_path"] / "status.json", {"state": "failed"})
        trials, summary, _, _ = self.run_study([entry, bad])
        self.assertEqual(trials.iloc[0]["successful_rps"], 899.1)
        self.assertEqual(trials.iloc[0]["counts_per_phase_second"], 9)
        self.assertAlmostEqual(trials.iloc[0]["rps_phase_discrepancy"], 890.1)
        self.assertEqual(trials.iloc[0]["failure_rate"], 0.1)
        self.assertTrue(trials.iloc[1]["analysis_eligible"])
        self.assertEqual(len(trials), 2)
        self.assertEqual(summary.iloc[0]["n"], 2)
        self.assertFalse(trials["capacity_eligible"].any())
        for name in ("trials.csv", "summary.csv", "resources.csv", "coverage.csv"):
            self.assertTrue((self.root / "out" / name).exists())

    def test_mixed_images_within_cpu_never_silently_pool_but_cpu_points_are_independent(self):
        entries = [self.fixture(), self.fixture("second", "sha:two"), self.fixture("cpu4", cpu=4)]
        trials, summary, _, _ = self.run_study(entries)
        self.assertTrue(trials.iloc[:2]["quality_flags"].str.contains("image_mismatch").all())
        self.assertNotIn("image_mismatch", trials.iloc[2]["quality_flags"])
        self.assertEqual(len(summary), 1)

    def test_manifest_validation(self):
        with self.assertRaises(ValueError):
            self.run_study([{"session_path": "../outside", "role": "main", "cohort": "a", "include": True}])

    def test_fastid_main_requires_clean_warmup_and_measurement(self):
        measured = self.fixture("measured_errors", failures=1)
        warmup = self.fixture("warmup_errors")
        phase_path = self.root / warmup["session_path"] / "001_fastid_cpu1_r1" / "phase.json"
        phase = json.loads(phase_path.read_text())
        phase["warmup_failures"] = 1
        self.write(phase_path, phase)
        trials, summary, _, _ = self.run_study([measured, warmup])
        self.assertTrue(trials["quality_flags"].str.contains("fastid_errors_rejected").all())
        self.assertTrue(summary.empty)
        self.assertEqual(len(trials), 2)

    def test_fastid_main_rejects_worker_count_that_differs_from_cpu_quota(self):
        entry = self.fixture(cpu=1)
        trial = self.root / entry["session_path"] / "001_fastid_cpu1_r1"
        for name in ("deployment.json", "deployment_after.json"):
            path = trial / name
            data = json.loads(path.read_text())
            data["tuning"]["fastid-server"]["FASTID_GUNICORN_WORKERS"] = "4"
            self.write(path, data)
        trials, summary, _, _ = self.run_study([entry])
        self.assertIn("fastid_workers_not_equal_cpu", trials.iloc[0]["quality_flags"])
        self.assertFalse(trials.iloc[0]["analysis_eligible"])
        self.assertTrue(summary.empty)

    def test_missing_postflight_is_informational(self):
        entry = self.fixture()
        (self.root / entry["session_path"] / "001_fastid_cpu1_r1" / "token_after.json").unlink()
        trials, summary, _, _ = self.run_study([entry])
        self.assertTrue(trials.iloc[0]["analysis_eligible"])
        self.assertEqual(len(summary), 1)
        self.assertIn("no_postflight", trials.iloc[0]["method_limitations"])

    def test_missing_deployment_does_not_invalidate_other_trials(self):
        good = self.fixture()
        bad = self.fixture("missing")
        (self.root / bad["session_path"] / "001_fastid_cpu1_r1" / "deployment.json").unlink()
        trials, summary, _, _ = self.run_study([good, bad])
        self.assertTrue(trials.iloc[0]["analysis_eligible"])
        self.assertEqual(summary.iloc[0]["n"], 1)

    def test_invalid_sample_blocks_cpu_interpolation(self):
        samples = [
            {"timestamp": t, "containers": [{"Name": "fastid-server", "CPUPerc": cpu, "MemUsage": "10MiB"}]}
            for t, cpu in [(0, "100%"), (5, "N/A"), (10, "100%")]
        ]
        rows, _ = resource_metrics(samples, {}, "fastid", 0, 10)
        row = next(r for r in rows if r["component"] == "iam")
        self.assertIsNone(row["cpu_seconds"])
        self.assertIn("invalid_resource_sample", row["resource_flags"])

    def test_measured_peaks_exclude_warmup_and_after(self):
        samples = [
            {"timestamp": t, "containers": [{"Name": "fastid-server", "CPUPerc": f"{cpu}%", "MemUsage": f"{ram}MiB"}]}
            for t, cpu, ram in [(0, 900, 999), (10, 100, 10), (20, 200, 20), (30, 900, 999)]
        ]
        rows, _ = resource_metrics(samples, {}, "fastid", 10, 20)
        row = next(r for r in rows if r["component"] == "iam")
        self.assertEqual(row["cpu_seconds"], 15)
        self.assertEqual(row["ram_sampled_peak_mib"], 20)

    def test_token_ttl_rounding_is_not_semantic_drift(self):
        entries = [self.fixture(), self.fixture("rounded")]
        for entry, ttl in zip(entries, (300, 299), strict=True):
            base = self.root / entry["session_path"] / "001_fastid_cpu1_r1"
            token = {"algorithm": "HS256", "lifetime": ttl, "expires_in": ttl, "token_type": "bearer"}
            self.write(base / "token.json", token)
            self.write(base / "token_after.json", dict(token, lifetime=300, expires_in=300))
        trials, summary, _, _ = self.run_study(entries)
        self.assertTrue(trials["analysis_eligible"].all())
        self.assertEqual(summary.iloc[0]["n"], 2)

    def test_actual_token_policy_change_is_rejected(self):
        entry = self.fixture()
        base = self.root / entry["session_path"] / "001_fastid_cpu1_r1"
        self.write(base / "token.json", {"algorithm": "HS256", "token_type": "bearer", "lifetime": 300})
        self.write(base / "token_after.json", {"algorithm": "HS256", "token_type": "different", "lifetime": 300})
        trials, summary, _, _ = self.run_study([entry])
        self.assertIn("token_semantics_changed", trials.iloc[0]["quality_flags"])
        self.assertTrue(summary.empty)

    def test_configured_duration_is_compared_without_actual_clock_noise(self):
        entries = [self.fixture(), self.fixture("longer")]
        session_path = self.root / entries[1]["session_path"] / "session.json"
        session = json.loads(session_path.read_text())
        session["options"]["duration"] = 30
        self.write(session_path, session)
        trials, summary, _, _ = self.run_study(entries)
        self.assertTrue(trials["quality_flags"].str.contains("cohort_mismatch_configured_duration_seconds").all())
        self.assertTrue(summary.empty)

    def set_deployment_fields(self, entry, fields, *, after_only=False):
        base = self.root / entry["session_path"] / "001_fastid_cpu1_r1"
        for name in ("deployment_after.json",) if after_only else ("deployment.json", "deployment_after.json"):
            deployment = json.loads((base / name).read_text())
            deployment["containers"][0].update(fields)
            self.write(base / name, deployment)

    def test_cpu_affinity_changes_within_trial_are_rejected(self):
        entry = self.fixture()
        self.set_deployment_fields(entry, {"cpuset_cpus": "0"})
        self.set_deployment_fields(entry, {"cpuset_cpus": "1"}, after_only=True)
        trials, summary, _, _ = self.run_study([entry])
        self.assertIn("cpu_affinity_changed_during_trial", trials.iloc[0]["quality_flags"])
        self.assertTrue(summary.empty)

    def test_cpu_affinity_compares_within_point_only(self):
        entries = [self.fixture(), self.fixture("cpu4", cpu=4)]
        self.set_deployment_fields(entries[0], {"cpuset_cpus": "0"})
        self.set_deployment_fields(entries[1], {"cpuset_cpus": "0-3"})
        trials, _, _, _ = self.run_study(entries)
        self.assertTrue(trials["analysis_eligible"].all())
        self.assertEqual(json.loads(trials.iloc[0]["cpu_affinity"]), {"fastid-server": "0"})
        same_cpu = self.fixture("same_cpu")
        self.set_deployment_fields(same_cpu, {"cpuset_cpus": "1"})
        trials, summary, _, _ = self.run_study([entries[0], same_cpu])
        self.assertTrue(trials["quality_flags"].str.contains("configuration_mismatch_cpu_affinity").all())
        self.assertTrue(summary.empty)

    def test_component_limits_match_across_repeats_and_trial_bounds(self):
        for field in ("nano_cpus", "memory"):
            with self.subTest(field=field):
                entries = [self.fixture(), self.fixture("other_limits")]
                self.set_deployment_fields(entries[0], {field: 1000})
                self.set_deployment_fields(entries[1], {field: 2000})
                trials, summary, _, _ = self.run_study(entries)
                self.assertTrue(trials["quality_flags"].str.contains("configuration_mismatch_component_limits").all())
                self.assertTrue(summary.empty)
                self.set_deployment_fields(entries[0], {field: 2000}, after_only=True)
                trials, _, _, _ = self.run_study([entries[0]])
                self.assertIn("component_limits_changed_during_trial", trials.iloc[0]["quality_flags"])

    def test_graph_generation(self):
        self.run_study([self.fixture()], plots=True)
        self.assertTrue((self.root / "out" / "throughput.png").exists())
        self.assertTrue((self.root / "out" / "throughput_latency.png").exists())


if __name__ == "__main__":
    unittest.main()
