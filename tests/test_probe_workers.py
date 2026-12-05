import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch


class ProbeWorkerTests(unittest.TestCase):
    def test_diagnostic_workers_override_only_selected_transport_option(self):
        class FixtureWorker:
            CONFIG_KWARGS = {"loop": "uvloop", "http": "httptools", "lifespan": "on", "timeout_keep_alive": 77}

        workers = types.ModuleType("fastid.core.workers")
        workers.MyUvicornWorker = FixtureWorker
        with patch.dict(sys.modules, {"fastid.core.workers": workers}):
            spec = importlib.util.spec_from_file_location("probe_workers", Path("scripts/probe_workers.py"))
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        self.assertTrue(issubclass(module.AsyncioProbeWorker, FixtureWorker))
        self.assertTrue(issubclass(module.H11ProbeWorker, FixtureWorker))
        self.assertTrue(issubclass(module.ProfiledUvicornWorker, FixtureWorker))
        self.assertEqual(module.ProfiledUvicornWorker.PROFILE_INTERVAL_SECONDS, 0.1)
        self.assertEqual(
            module.AsyncioProbeWorker.CONFIG_KWARGS,
            {"loop": "asyncio", "http": "httptools", "lifespan": "on", "timeout_keep_alive": 77},
        )
        self.assertEqual(
            module.H11ProbeWorker.CONFIG_KWARGS,
            {"loop": "uvloop", "http": "h11", "lifespan": "on", "timeout_keep_alive": 77},
        )
        self.assertEqual(
            FixtureWorker.CONFIG_KWARGS,
            {"loop": "uvloop", "http": "httptools", "lifespan": "on", "timeout_keep_alive": 77},
        )
