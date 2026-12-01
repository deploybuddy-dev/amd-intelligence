"""Offline tests for Fireworks-primary and Groq-fallback routing."""

import importlib.util
import json
import os
import sys
import tempfile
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
        "deploybuddy_test_orchestrator", ORCHESTRATOR_PATH
    )
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    sys.path.insert(0, str(ORCHESTRATOR_PATH.parent))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.pop(0)
    return module


class LLMProviderPriorityTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.orchestrator = load_orchestrator()

    @mock.patch.dict(os.environ, {"FIREWORKS_API_KEY": "", "GEMINI_API_KEY": "", "GROQ_API_KEY": "test", "GROQ_MODEL": "openai/gpt-oss-20b"})
    def test_advisor_accepts_groq_json_without_a_blueprint(self):
        reply = {
            "chat_response": "Use containers for this application.",
            "architecture_recommendation": {"architecture": "container"},
            "visualization_data": {"nodes": [], "edges": []},
            "cost_estimation": {"total_monthly_estimate": 5},
        }
        complete = mock.Mock(return_value=SimpleNamespace(choices=[
            SimpleNamespace(message=SimpleNamespace(content=json.dumps(reply))),
        ]))
        openai = SimpleNamespace(OpenAI=mock.Mock(return_value=SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=complete)),
        )))
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(sys.modules, {"openai": openai}):
            (Path(root) / "package.json").write_text(
                '{"dependencies":{"next":"14"}}', encoding="utf-8"
            )
            result = self.orchestrator.run_advisor(
                repos=None, local=root, budget=20, ccu=100,
                region="ap-southeast", geography="Indonesia",
                service_type="", provider="", project="", use_mock=False,
            )

        self.assertEqual(result["provider"], "groq")
        self.assertEqual(result["advisor_summary"]["detected_stack"], ["nextjs"])
        self.assertEqual(result["chat_response"], reply["chat_response"])
        self.assertNotIn("deploybuddy_blueprint", result)
        args = complete.call_args.kwargs
        self.assertEqual(args["model"], "openai/gpt-oss-20b")
        self.assertEqual(args["response_format"], {"type": "json_object"})
        self.assertIn("exactly these four fields", args["messages"][0]["content"])

    @mock.patch.dict(os.environ, {"GEMINI_API_KEY": "test-gemini", "GEMINI_MODEL": "gemini-3.1-flash-lite"})
    def test_advisor_reports_metadata_from_gemini(self):
        payload = {
            "chat_response": "Deploy the Go API as a container.",
            "architecture_recommendation": {"primary_provider": "Render"},
            "visualization_data": {"nodes": [{"id": "app"}], "edges": []},
            "cost_estimation": {"total_monthly_estimate": 7},
        }
        complete = mock.Mock(return_value=SimpleNamespace(
            model="gemini-3.1-flash-lite", id="google-test-response",
            choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(payload)))],
        ))
        sdk = SimpleNamespace(APIError=RuntimeError, OpenAI=mock.Mock(return_value=SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=complete)),
        )))
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(sys.modules, {"openai": sdk}):
            (Path(root) / "go.mod").write_text(
                "module example.test/app\n\nrequire github.com/gin-gonic/gin v1.10.0\n", encoding="utf-8"
            )
            result = self.orchestrator.run_advisor(
                repos=None, local=root, budget=20, ccu=100,
                region="ap-southeast", geography="Indonesia",
                service_type="", provider="", project="", use_mock=False,
            )

        self.assertEqual(result["provider"], "gemini")
        self.assertEqual(result["model"], "gemini-3.1-flash-lite")
        self.assertEqual(result["llm_response_id"], "google-test-response")
        self.assertIn("generativelanguage.googleapis.com", sdk.OpenAI.call_args.kwargs["base_url"])
        self.assertEqual(complete.call_args.kwargs["response_format"], {"type": "json_object"})

    @mock.patch.dict(
        os.environ,
        {"FIREWORKS_API_KEY": "fw-test", "GROQ_API_KEY": "groq-test", "GEMINI_API_KEY": "test-gemini"},
    )
    def test_fireworks_is_primary(self):
        expected = {"provider": "fireworks"}
        with mock.patch.object(
            self.orchestrator,
            "_fireworks_llm_response",
            return_value=expected,
        ) as fireworks_call, mock.patch.object(
            self.orchestrator,
            "_groq_llm_response",
        ) as groq_call:
            result = self.orchestrator.call_llm({}, use_mock=False)

        self.assertEqual(expected, result)
        fireworks_call.assert_called_once()
        groq_call.assert_not_called()

    @mock.patch.dict(
        os.environ,
        {"FIREWORKS_API_KEY": "fw-test", "GROQ_API_KEY": "groq-test"},
    )
    def test_groq_is_used_when_fireworks_fails(self):
        expected = {"provider": "groq"}
        with mock.patch.object(
            self.orchestrator,
            "_fireworks_llm_response",
            side_effect=RuntimeError("fireworks unavailable"),
        ), mock.patch.object(
            self.orchestrator,
            "_groq_llm_response",
            return_value=expected,
        ) as groq_call:
            result = self.orchestrator.call_llm({}, use_mock=False)

        self.assertEqual(expected, result)
        groq_call.assert_called_once()

    @mock.patch.dict(
        os.environ,
        {"FIREWORKS_API_KEY": "fw-test", "GROQ_API_KEY": "groq-test"},
    )
    def test_chat_mode_reports_groq_fallback(self):
        fireworks_module = SimpleNamespace(
            fireworks_chat_completion=mock.Mock(
                side_effect=RuntimeError("fireworks unavailable")
            )
        )
        groq_module = SimpleNamespace(
            groq_chat_completion=mock.Mock(return_value="Groq fallback response")
        )
        args = SimpleNamespace(
            prompt="Hello",
            no_mock=True,
            json=True,
            budget=20,
            ccu=100,
            region="ap-southeast",
            geography="Indonesia",
            service_type="",
            provider="",
            project="",
            repo="",
            local="",
        )

        with mock.patch.object(
            self.orchestrator,
            "_groq_skill_path",
            return_value=Path("."),
        ), mock.patch.dict(
            sys.modules,
            {
                "fireworks_client": fireworks_module,
                "groq_client": groq_module,
            },
        ):
            result = self.orchestrator._run_chat_mode(args)

        self.assertTrue(result["ok"])
        self.assertEqual("groq", result["provider"])
        self.assertEqual("Groq fallback response", result["response"])
        self.assertIn("Fireworks", result["fallback_reason"])

    def test_reasoning_trace_is_removed_from_chat_response(self):
        response = """Here's a thinking process:

Analyze User Input:
The user asks about Netlify.

Ready. Output matches response.✅

Netlify is a deployment platform for modern web applications."""

        cleaned = self.orchestrator._sanitize_chat_response(response)

        self.assertEqual(
            "Netlify is a deployment platform for modern web applications.",
            cleaned,
        )

    def test_think_tags_are_removed_from_chat_response(self):
        response = "<think>Private reasoning must not be shown.</think>Final answer."

        cleaned = self.orchestrator._sanitize_chat_response(response)

        self.assertEqual("Final answer.", cleaned)

    def test_explicit_final_response_marker_wins_over_reasoning(self):
        response = """Here's a thinking process:

Analyze the request. ✅
Draft an answer that should not be exposed. ✅

FINAL_RESPONSE: Netlify is a managed platform for web applications."""

        cleaned = self.orchestrator._sanitize_chat_response(response)

        self.assertEqual(
            "Netlify is a managed platform for web applications.",
            cleaned,
        )
