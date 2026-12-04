import asyncio
import importlib.util
import json
import os
import tempfile
import unittest
from http import HTTPStatus
from pathlib import Path
from unittest.mock import patch

from fastid_benchmark.run import compose


class DiagnosticComposeTests(unittest.TestCase):
    def test_diagnostics_override_requires_explicit_opt_in(self):
        with patch.dict(os.environ, {"BENCHMARK_DIAGNOSTICS": "1"}):
            args, _ = compose(1, 0.75)
        self.assertIn("docker-compose.diagnostics.yml", args)
        with patch.dict(os.environ, {"BENCHMARK_DIAGNOSTICS": "0"}):
            args, _ = compose(1, 0.75)
        self.assertNotIn("docker-compose.diagnostics.yml", args)


class RequestProbeTests(unittest.IsolatedAsyncioTestCase):
    async def test_probe_preserves_response_and_records_safe_slow_stages(self):
        spec = importlib.util.spec_from_file_location("request_probe", Path("scripts/request_probe.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        sent = []
        incoming = {"type": "http.request", "body": b"secret-body"}

        async def receive():
            return incoming

        async def send(message):
            sent.append(message)

        async def fake_app(_scope, receive, send):
            self.assertIs(await receive(), incoming)
            await asyncio.sleep(0.04)
            await send(
                {
                    "type": "http.response.start",
                    "status": HTTPStatus.CREATED,
                    "headers": [(b"x-fixture", b"secret-header")],
                }
            )
            await send({"type": "http.response.body", "body": b"secret-token"})

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "probe.jsonl"
            probe = module.RequestProbe(fake_app, log_path=path, slow_seconds=0.01, interval_seconds=0.01)
            scope = {
                "type": "http",
                "path": "/api/v1/token",
                "query_string": b"secret-query",
                "client": ("secret-ip", 1),
            }
            await probe(scope, receive, send)
            probe.aggregate_task.cancel()
            await asyncio.gather(probe.aggregate_task, return_exceptions=True)
            raw = path.read_text()
            events = [json.loads(line) for line in raw.splitlines()]
        self.assertEqual(sent[-1], {"type": "http.response.body", "body": b"secret-token"})
        self.assertEqual(sent[0]["status"], HTTPStatus.CREATED)
        self.assertEqual(probe.started, 1)
        self.assertEqual(probe.finished, 1)
        self.assertEqual(probe.active, {})
        self.assertTrue(any(event["event"] == "aggregate" and event["active"] == 1 for event in events))
        self.assertTrue(any(event["event"] == "slow_threshold" and event["stage"] == "app" for event in events))
        self.assertTrue(any(event["event"] == "slow_end" and event["status"] == HTTPStatus.CREATED for event in events))
        self.assertNotIn("secret-", raw)
