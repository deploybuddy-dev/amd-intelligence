"""Offline tests for repository clone recovery and diagnostics."""

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, mock


ORCHESTRATOR_PATH = (
    Path(__file__).resolve().parents[1]
    / "skills"
    / "software-development"
    / "intel-orchestrator"
    / "scripts"
    / "run_intel_flow.py"
)


def load_orchestrator():
    spec = importlib.util.spec_from_file_location(
        "deploybuddy_source_test_orchestrator", ORCHESTRATOR_PATH
    )
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    sys.path.insert(0, str(ORCHESTRATOR_PATH.parent))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.pop(0)
    return module


class SourceAcquisitionTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.orchestrator = load_orchestrator()

    def test_access_failure_has_actionable_code(self):
        error = self.orchestrator._classify_clone_failure(
            "https://github.com/example/private-repo",
            "fatal: repository not found",
        )

        self.assertEqual("REPOSITORY_ACCESS_DENIED", error.code)
        self.assertIn("publicly accessible", error.remediation)

    def test_clone_retries_with_http_1_1(self):
        failed = SimpleNamespace(returncode=128, stderr="HTTP/2 stream error")
        succeeded = SimpleNamespace(returncode=0, stderr="")

        with mock.patch.object(
            self.orchestrator.subprocess,
            "run",
            side_effect=[failed, succeeded],
        ) as run:
            self.orchestrator._clone_with_git(
                "https://github.com/example/public-repo",
                Path("/tmp/deploybuddy-source-test/repo"),
            )

        self.assertEqual(2, run.call_count)
        second_command = run.call_args_list[1].args[0]
        self.assertIn("http.version=HTTP/1.1", second_command)
        self.assertEqual("0", run.call_args_list[0].kwargs["env"]["GIT_TERMINAL_PROMPT"])

    def test_git_error_redacts_url_credentials(self):
        cleaned = self.orchestrator._safe_git_error(
            "fatal: https://github-token@github.com/example/repo failed"
        )

        self.assertNotIn("github-token", cleaned)
        self.assertIn("https://github.com/example/repo", cleaned)
