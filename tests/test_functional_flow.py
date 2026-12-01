"""Exercise the real CLI entry points without deploying resources."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SKILLS = ROOT / "skills" / "software-development"
RUNNERS = (
    ROOT / "scripts/run_intel_flow.py",
    SKILLS / "intel-orchestrator/scripts/run_intel_flow.py",
)
GENERATORS = (
    ROOT / "scripts/generate_spec.py",
    SKILLS / "deployment-executor/scripts/generate_spec.py",
)


class FunctionalFlowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.env = {
            **{key: value for key, value in os.environ.items()
               if key not in {"FIREWORKS_API_KEY", "GROQ_API_KEY"}},
            "HOME": str(self.home),
            "USERPROFILE": str(self.home),
            "DEPLOYBUDDY_HOME": str(self.home / ".deploybuddy"),
            "PYTHONIOENCODING": "utf-8",
            "TMP": str(self.root),
            "TEMP": str(self.root),
            "TMPDIR": str(self.root),
        }
        self.store = self.home / ".deploybuddy/blueprints"

    def fixture(self, name, dependencies):
        path = self.root / name
        path.mkdir()
        (path / "package.json").write_text(
            json.dumps({"name": name, "dependencies": dependencies}), encoding="utf-8"
        )
        return path

    def cli(self, script, *args, expected=0):
        result = subprocess.run(
            [sys.executable, str(script), *map(str, args), "--json"],
            env=self.env, cwd=self.root, capture_output=True, text=True,
            encoding="utf-8", timeout=30,
        )
        self.assertEqual(result.returncode, expected, (result.stdout, result.stderr))
        return json.loads(result.stdout), result.stderr

    def test_auto_deploy_and_costs_in_both_installations(self):
        repo = self.fixture("with-db", {"next": "14", "pg": "8"})
        spec_ids = set()
        for runner in RUNNERS:
            with self.subTest(runner=runner):
                result, logs = self.cli(
                    runner, "--local", repo, "--budget", 5, "--geography", "Jepang",
                    "--auto-deploy", "--no-mock",
                )
                self.assertTrue(result["ok"])
                self.assertIn("detected stack", logs)
                blueprint = result["blueprint"]
                self.assertEqual(blueprint["repo_context"]["layers"], ["frontend", "database"])
                self.assertEqual(blueprint["user_requirement"]["target_user_geography"], "Jepang")
                self.assertIn("melebihi budget", result["chat_response"])
                self.assertEqual(result["cost_estimation"], blueprint["cost_estimation"])
                cost = blueprint["cost_estimation"]
                self.assertEqual(cost["total_monthly_estimate"], 26)
                self.assertEqual(cost["database"], 19)
                self.assertEqual(sum(value for key, value in cost.items() if key != "total_monthly_estimate"), 26)
                nodes = {node["id"]: node["label"] for node in result["visualization_data"]["nodes"]}
                self.assertEqual(nodes["user"], "User (Jepang)")
                self.assertIn("database", nodes)
                self.assertNotIn("backend", nodes)
                spec = result["deployment_spec"]["deployment_executor_spec"]
                spec_ids.add(spec["spec_id"])
                self.assertEqual(spec["blueprint_ref"], result["blueprint_id"])
                self.assertTrue(spec["requires_user_confirmation"])
                self.assertFalse(spec["executable_now"])
                self.assertTrue((self.store / f"{spec['spec_id']}.json").is_file())
                self.assertEqual(spec["request"]["body"]["env"], [
                    {"key": "DATABASE_URL", "value": "${USER_DATABASE_URL}"},
                ])
                self.assertNotIn("body_template", spec["request"])
        self.assertEqual(len(spec_ids), len(RUNNERS))

    def test_unknown_stack_and_invalid_input_fail_in_json_mode(self):
        repo = self.fixture("unknown", {"unrecognized-package": "1"})
        for runner in RUNNERS:
            with self.subTest(runner=runner):
                result, _ = self.cli(runner, "--local", repo, "--auto-deploy", expected=1)
                self.assertEqual(result["error"], "STACK_EMPTY")
                self.assertFalse(result["ok"])
                result, _ = self.cli(runner, "--local", repo, "--budget", -1, expected=2)
                self.assertIn("nonnegative", result["message"])
        self.assertFalse(self.store.exists())

    def test_repository_url_credentials_do_not_reach_output_or_storage(self):
        for runner in RUNNERS:
            for url in (
                "https://user:fixture-secret@github.com/example/app.git",
                "https://github.com/example/app.git?token=fixture-secret",
                "https://github.com/example/app.git#fixture-secret",
            ):
                with self.subTest(runner=runner, url=url):
                    result, stderr = self.cli(runner, "--repo", url, expected=2)
                    self.assertIn("clean repository URL", result["message"])
                    self.assertNotIn("fixture-secret", json.dumps(result) + stderr)
        self.assertFalse(self.store.exists())

    def test_backend_cli_contract_for_chat_advisor_and_deploy(self):
        repo = self.fixture("backend-contract", {"next": "14", "pg": "8"})
        for runner in RUNNERS:
            with self.subTest(runner=runner):
                stored = set(self.store.glob("bp_*.json"))
                result, _ = self.cli(runner, "--mode", "chat", "--prompt", "What is Vercel?")
                self.assertTrue(result["ok"])
                self.assertEqual(result["mode"], "chat")
                result, _ = self.cli(
                    runner, "--mode", "advisor", "--local", repo, "--service-type", "web_frontend",
                    "--prompt", "Compare providers",
                )
                self.assertEqual(result["mode"], "advisor")
                self.assertEqual(result["advisor_summary"]["detected_stack"], ["nextjs", "postgresql"])
                self.assertEqual(set(self.store.glob("bp_*.json")), stored)
                result, _ = self.cli(
                    runner, "--mode", "deploy", "--local", repo, "--provider", "Render",
                    "--project", "fixture-release", "--auto-deploy",
                )
                self.assertEqual(result["blueprint"]["recommendation"]["primary_provider"], "Render")
                self.assertEqual(result["blueprint"]["user_requirement"]["project_name"], "fixture-release")
                self.assertTrue(Path(result["saved_to"]).is_file())

    def test_generator_reads_legacy_formats_and_rejects_invalid_content(self):
        repo = self.fixture("legacy", {"next": "14"})
        result, _ = self.cli(RUNNERS[0], "--local", repo)
        blueprint = result["blueprint"]
        blueprint["repo_context"].pop("repo_url")
        blueprint["cost_estimation"].pop("database")
        raw = self.root / "raw.json"
        raw.write_text(json.dumps(blueprint), encoding="utf-8")
        envelope = self.root / "envelope.json"
        envelope.write_text(json.dumps({
            "_envelope": {"schema_version": 1, "status": "final"},
            "blueprint": blueprint,
        }), encoding="utf-8")
        incomplete = self.root / "incomplete.json"
        draft = self.root / "draft.json"
        draft.write_text(json.dumps({
            "_envelope": {"schema_version": 1, "status": "draft"},
            "blueprint": blueprint,
        }), encoding="utf-8")
        blueprint.pop("requires_user_confirmation_for_auto_deploy")
        blueprint["recommendation"].pop("region")
        incomplete.write_text(json.dumps(blueprint), encoding="utf-8")
        malformed = self.root / "malformed.json"
        malformed.write_text("{", encoding="utf-8")

        for generator in GENERATORS:
            with self.subTest(generator=generator):
                for path in (raw, envelope):
                    out, _ = self.cli(generator, "--blueprint", path)
                    self.assertEqual(out["deployment_executor_spec"]["blueprint_ref"], result["blueprint_id"])
                out, _ = self.cli(generator, "--blueprint", incomplete, "--save", expected=1)
                self.assertIn("requires_user_confirmation_for_auto_deploy", out["message"])
                self.assertIn("recommendation.region", out["message"])
                out, _ = self.cli(generator, "--blueprint", draft, expected=1)
                self.assertIn("_envelope.status", out["message"])
                out, _ = self.cli(generator, "--blueprint", malformed, expected=2)
                self.assertEqual(out["error"], "DEPLOYMENT_SPEC_FAILED")
        self.assertEqual(list(self.store.glob("spec_*.json")), [])

    def test_provider_region_and_failed_spec_generation(self):
        repo = self.root / "go-app"
        repo.mkdir()
        (repo / "go.mod").write_text(
            "module example.test/app\n\ngo 1.22\n\nrequire github.com/gin-gonic/gin v1.10.0\n",
            encoding="utf-8",
        )
        result, _ = self.cli(RUNNERS[0], "--local", repo, "--auto-deploy", "--region", "ap-southeast")
        spec = result["deployment_spec"]["deployment_executor_spec"]
        self.assertEqual(spec["provider"], "Fly.io")
        self.assertEqual(spec["region"], "sin")
        self.assertIn("--region sin ", spec["cli"]["command"])
        self.assertNotIn("database", {node["id"] for node in result["visualization_data"]["nodes"]})

        result, _ = self.cli(
            RUNNERS[0], "--local", repo, "--auto-deploy", "--region", "invalid region", expected=1,
        )
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "DEPLOYMENT_SPEC_FAILED")
        self.assertIn("recommendation.region", result["message"])
        self.assertTrue(Path(result["saved_to"]).is_file())
        self.assertEqual(len(list(self.store.glob("spec_*.json"))), 1)

    def test_follow_up_and_concurrent_writes_stay_scoped_to_the_repo(self):
        a = self.fixture("repo-a", {"next": "14"})
        b = self.fixture("repo-b", {"next": "14"})
        commands = [
            [sys.executable, str(runner), "--local", str(repo), "--json"]
            for runner, repo in zip(RUNNERS, (a, b))
        ]
        processes = [
            subprocess.Popen(args, env=self.env, cwd=self.root, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, encoding="utf-8")
            for args in commands
        ]
        results = []
        for process in processes:
            stdout, stderr = process.communicate(timeout=30)
            self.assertEqual(process.returncode, 0, stderr)
            results.append(json.loads(stdout))
        a_id, b_id = [result["blueprint_id"] for result in results]

        follow_up, logs = self.cli(RUNNERS[1], "--local", a, "--follow-up", "--budget", 5)
        self.assertIn(f"loaded previous blueprint {a_id}", logs)
        self.assertNotIn(f"loaded previous blueprint {b_id}", logs)
        self.assertIn("Budget sebelumnya USD 20/bulan", follow_up["chat_response"])
        index = json.loads((self.store / "index.json").read_text(encoding="utf-8"))
        entries = {entry["blueprint_id"]: entry for entry in index["blueprints"]}
        self.assertEqual(len(entries), 3)
        self.assertEqual(entries[a_id]["status"], "superseded")
        self.assertEqual(entries[b_id]["status"], "final")
        self.assertNotEqual(entries[a_id]["repo_fingerprint"], entries[b_id]["repo_fingerprint"])
        self.assertEqual(entries[follow_up["blueprint_id"]]["supersedes"], a_id)

    def test_clone_cleanup_on_success_and_stack_failure(self):
        for name, deps, expected in (("known", {"next": "14"}, 0), ("unknown", {}, 1)):
            with self.subTest(repo=name):
                path = self.fixture(name, deps)
                commands = (
                    ("init", "-q"),
                    ("add", "package.json"),
                    ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                     "-c", "commit.gpgsign=false", "commit", "-qm", "fixture"),
                )
                for args in commands:
                    subprocess.run(["git", *args], cwd=path, check=True, capture_output=True)
                self.cli(RUNNERS[0], "--repo", path.as_uri(), expected=expected)
                self.assertEqual(list(self.root.glob("deploybuddy-clone-*")), [])

    def test_packaged_copies_match_root_scripts(self):
        for root, packaged in (RUNNERS, GENERATORS):
            self.assertEqual(root.read_bytes(), packaged.read_bytes())
            self.assertEqual(
                (root.parent / "blueprint_validation.py").read_bytes(),
                (packaged.parent / "blueprint_validation.py").read_bytes(),
            )


if __name__ == "__main__":
    unittest.main()
