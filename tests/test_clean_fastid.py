import unittest
from unittest.mock import patch

from fastid_benchmark import run


class CleanFastidTests(unittest.TestCase):
    def test_strict_guard_requires_explicit_flag(self):
        with patch("sys.argv", ["benchmark"]):
            self.assertFalse(run.arguments().require_fastid_zero_failures)
        with patch("sys.argv", ["benchmark", "--require-fastid-zero-failures"]):
            self.assertTrue(run.arguments().require_fastid_zero_failures)

    def test_clean_fastid_is_accepted(self):
        run.enforce_clean_fastid({"system": "fastid"}, {"failures": 0}, {"warmup_failures": 0})

    def test_fastid_warmup_failures_stop_the_study(self):
        with self.assertRaisesRegex(RuntimeError, "FastID.*warmup=2.*measurement=0"):
            run.enforce_clean_fastid({"system": "fastid"}, {"failures": 0}, {"warmup_failures": 2})

    def test_fastid_measurement_failures_stop_the_study(self):
        with self.assertRaisesRegex(RuntimeError, "FastID.*warmup=0.*measurement=3"):
            run.enforce_clean_fastid({"system": "fastid"}, {"failures": 3}, {"warmup_failures": 0})

    def test_other_system_failures_are_retained_without_stopping(self):
        for system in ("keycloak", "authentik"):
            with self.subTest(system=system):
                run.enforce_clean_fastid({"system": system}, {"failures": 3}, {"warmup_failures": 2})
