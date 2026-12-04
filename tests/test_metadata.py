import json
import unittest
from unittest.mock import patch

from fastid_benchmark.run import metadata


class MetadataTests(unittest.TestCase):
    def test_metadata_preserves_cpu_zero_and_unrestricted_cpuset(self):
        explicit_tuning = {
            "FASTID_GUNICORN_WORKER_CLASS": "benchmark_probe_workers.AsyncioProbeWorker",
            "FASTID_GUNICORN_APP": "benchmark_request_probe:app",
            "FASTID_GUNICORN_MAX_REQUESTS": "10000",
            "FASTID_GUNICORN_KEEP_ALIVE": "5",
            "FASTID_GUNICORN_BACKLOG": "2048",
            "FASTID_GUNICORN_TIMEOUT": "30",
        }
        config = {
            "services": {
                "fastid-server": {"image": "fastid:fixture", "environment": {"FASTID_DB_URL": "postgresql://db/fixture"}},
                "keycloak-server": {
                    "image": "keycloak:fixture",
                    "environment": {"KC_DB_URL": "jdbc:postgresql://db/fixture"},
                },
                "authentik-server": {
                    "image": "authentik:fixture",
                    "environment": {"AUTHENTIK_POSTGRESQL__HOST": "db"},
                },
                "authentik-worker": {
                    "image": "authentik:fixture",
                    "environment": {"AUTHENTIK_POSTGRESQL__HOST": "db"},
                },
            }
        }
        config["services"]["fastid-server"]["environment"].update(explicit_tuning, FASTID_SECRET_KEY="fixture-secret")
        for cpuset in ("0", "", None):
            with self.subTest(cpuset=cpuset):
                host_config = {"NanoCpus": 1_000_000_000, "Memory": 4_294_967_296}
                if cpuset is not None:
                    host_config["CpusetCpus"] = cpuset
                inspected = {
                    "HostConfig": host_config,
                    "State": {"OOMKilled": False},
                    "Config": {
                        "Labels": {"com.docker.compose.service": "fastid-server"},
                        "Image": "fastid:fixture",
                    },
                    "Name": "/fixture-fastid-server",
                    "Id": "fixture-container-id",
                    "Image": "sha256:fixture-image-id",
                    "RestartCount": 0,
                }
                with patch(
                    "fastid_benchmark.run.command", side_effect=["fixture-container-id\n", json.dumps([inspected])]
                ):
                    deployment = metadata(["docker", "compose"], {}, config)
                self.assertEqual(deployment["containers"][0].get("cpuset_cpus"), cpuset if cpuset is not None else "")
                self.assertEqual(deployment["tuning"]["fastid-server"], explicit_tuning)
                self.assertNotIn("fixture-secret", json.dumps(deployment))


if __name__ == "__main__":
    unittest.main()
