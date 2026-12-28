from decimal import Decimal
from itertools import product
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import httpx
import yaml
from dify_plugin import OAICompatLargeLanguageModel
from dify_plugin.entities.model import ModelFeature
from dify_plugin.errors.model import CredentialsValidateFailedError

from models.llm.llm import HuaweiCloudMaasLargeLanguageModel
from models.rerank.rerank import HuaweiCloudMaasRerankModel
from models.text_embedding.text_embedding import HuaweiCloudMaasTextEmbeddingModel
from provider.maas import HuaweiCloudMaasProvider

LLM_DIR = Path(__file__).resolve().parents[1] / "models" / "llm"
PANGU = "openpangu-2.1-pro"
DEEPSEEK = "deepseek-v4.1-flash-1017"
DEEPSEEK_1214 = "deepseek-v4.1-flash-1214"
RETIRED_PRESETS = (
    "openpangu-2.0-flash",
    "openpangu-2.0-pro",
    "deepseek-v4.1-flash",
    "deepseek-v4-flash",
    "glm-5.1",
)
SWITCHABLE = (PANGU, DEEPSEEK, DEEPSEEK_1214, "glm-5.2", "glm.5.2-arkts-spark")
PUBLIC_V2 = "https://api.modelarts-maas.com/v2"
CUSTOM = "https://example.invalid/v2"


class TestMaaS(TestCase):
    def test_mainland_preset_catalog(self):
        positions = yaml.safe_load((LLM_DIR / "_position.yaml").read_text())
        presets = {
            path.stem: yaml.safe_load(path.read_text())["model"]
            for path in LLM_DIR.glob("*.yaml")
            if path.name != "_position.yaml"
        }
        self.assertCountEqual(positions, presets.keys())
        self.assertEqual(presets, {model: model for model in positions})
        for model in RETIRED_PRESETS:
            with self.subTest(model=model):
                self.assertNotIn(model, positions)
                self.assertNotIn(model, presets)
        self.assertTrue({*SWITCHABLE, "glm-5.3", "glm-5.4"}.issubset(positions))

    def test_legacy_custom_thinking(self):
        for model, enabled in product(RETIRED_PRESETS, (True, False)):
            with self.subTest(model=model, enabled=enabled):
                result = self.invoke(model, {"enable_thinking": enabled}, CUSTOM)
                expected = "enabled" if enabled else "disabled"
                self.assertEqual(result, {"thinking": {"type": expected}})

    def test_custom_invocation_without_preset_schema(self):
        llm = object.__new__(HuaweiCloudMaasLargeLanguageModel)
        for model in RETIRED_PRESETS:
            with (
                self.subTest(model=model),
                patch.object(type(llm), "get_model_schema", return_value=None),
                patch.object(OAICompatLargeLanguageModel, "_invoke") as send,
            ):
                llm._invoke(model, {"maas_base_url": CUSTOM}, [], {"enable_thinking": False})
                send.assert_called_once()
                name, credentials, _, params = send.call_args.args[:4]
                self.assertEqual(name, model)
                self.assertEqual(credentials["endpoint_url"], CUSTOM)
                self.assertNotIn("function_calling_type", credentials)
                self.assertEqual(params, {"thinking": {"type": "disabled"}})

    def test_preset(self):
        positions = yaml.safe_load((LLM_DIR / "_position.yaml").read_text())
        self.assertEqual(positions.count(PANGU), 1)
        schema = yaml.safe_load((LLM_DIR / f"{PANGU}.yaml").read_text())
        self.assertEqual(schema["model"], PANGU)
        self.assertEqual(schema["model_properties"], {"mode": "chat", "context_size": 512000})
        self.assertIn("tool-call", schema["features"])
        self.assertNotIn("vision", schema["features"])
        rules = {rule["name"]: rule for rule in schema["parameter_rules"]}
        self.assertEqual(set(rules), {"temperature", "top_p", "max_tokens", "enable_thinking"})
        self.assertEqual(rules["temperature"]["default"], 1.0)
        self.assertEqual(rules["top_p"]["default"], 0.7)
        self.assertEqual(rules["max_tokens"]["max"], 128000)
        self.assertEqual(rules["enable_thinking"]["type"], "boolean")
        self.assertIs(rules["enable_thinking"]["default"], True)
        pricing = schema["pricing"]
        self.assertEqual(pricing["currency"], "RMB")
        for direction, price in (("input", "0.8"), ("output", "3.2")):
            cost = Decimal(pricing[direction]) * Decimal(pricing["unit"]) * 1_000_000
            self.assertEqual(cost, Decimal(price))

    def invoke(self, model, parameters, endpoint=None):
        credentials = {} if endpoint is None else {"maas_base_url": endpoint}
        llm = object.__new__(HuaweiCloudMaasLargeLanguageModel)
        schema = SimpleNamespace(features=[ModelFeature.TOOL_CALL])
        with (
            patch.object(type(llm), "get_model_schema", return_value=schema),
            patch.object(OAICompatLargeLanguageModel, "_invoke") as send,
        ):
            llm._invoke(model, credentials, [], parameters)
        send.assert_called_once()
        sent_model, sent_credentials = send.call_args.args[:2]
        self.assertEqual(sent_model, model)
        self.assertEqual(sent_credentials["endpoint_url"], endpoint or PUBLIC_V2)
        self.assertEqual(sent_credentials["function_calling_type"], "tool_call")
        return send.call_args.args[3]

    def test_v2_thinking(self):
        endpoints = (None, PUBLIC_V2, PUBLIC_V2 + "/")
        for model, endpoint, enabled in product(SWITCHABLE, endpoints, (True, False)):
            with self.subTest(model=model, endpoint=endpoint, enabled=enabled):
                params = {"enable_thinking": enabled, "max_tokens": 512}
                result = self.invoke(model, params, endpoint)
                expected = "enabled" if enabled else "disabled"
                self.assertEqual(
                    result,
                    {"thinking": {"type": expected}, "max_tokens": 512},
                )

    def test_v2_preserves_template_options(self):
        params = {"enable_thinking": False, "chat_template_kwargs": {"other": 1}}
        self.assertEqual(
            self.invoke(PANGU, params),
            {"chat_template_kwargs": {"other": 1}, "thinking": {"type": "disabled"}},
        )

    def test_custom_endpoint(self):
        for model, enabled in product(SWITCHABLE, (True, False)):
            with self.subTest(model=model, enabled=enabled):
                result = self.invoke(model, {"enable_thinking": enabled}, CUSTOM)
                expected = "enabled" if enabled else "disabled"
                self.assertEqual(result, {"thinking": {"type": expected}})

    def test_omitted_switch(self):
        for model, endpoint in product(SWITCHABLE, (None, CUSTOM)):
            with self.subTest(model=model, endpoint=endpoint):
                self.assertEqual(self.invoke(model, {}, endpoint), {})

    def test_always_thinking(self):
        cases = product(("glm-5.3", "glm-5.4"), (None, CUSTOM), (True, False))
        for model, endpoint, enabled in cases:
            with self.subTest(model=model, endpoint=endpoint, enabled=enabled):
                params = {"enable_thinking": enabled, "reasoning_effort": "max"}
                self.assertEqual(
                    self.invoke(model, params, endpoint),
                    {"thinking": {"type": "enabled"}, "reasoning_effort": "max"},
                )

    def test_reasoning_effort(self):
        for model in ("glm-5.3", "glm-5.4"):
            with self.subTest(model=model):
                self.assertEqual(self.invoke(model, {}), {"thinking": {"type": "enabled"}})
                for effort in ("low", "high", "max"):
                    result = self.invoke(model, {"reasoning_effort": effort})
                    self.assertEqual(result["reasoning_effort"], effort)
                with self.assertRaisesRegex(ValueError, "Invalid reasoning_effort"):
                    self.invoke(model, {"reasoning_effort": "none"})

    def test_documented_token_limits(self):
        for model, limit in ((DEEPSEEK, 393216), (DEEPSEEK_1214, 393216), ("glm-5.3", 131072)):
            with self.subTest(model=model):
                schema = yaml.safe_load((LLM_DIR / f"{model}.yaml").read_text())
                self.assertEqual(schema["model_properties"]["context_size"], 1000000)
                rules = {rule["name"]: rule for rule in schema["parameter_rules"]}
                self.assertEqual(rules["max_tokens"]["max"], limit)


class TestProviderValidation(TestCase):
    def setUp(self):
        self.provider = Mock()
        self.get = self.enterContext(patch("httpx.get"))

    def validate(self, **credentials):
        HuaweiCloudMaasProvider.validate_provider_credentials(self.provider, credentials)

    def tearDown(self):
        if self.get.called:
            self.provider.get_model_instance.assert_not_called()

    def test_public_list_without_deepseek_access(self):
        models = [{"id": DEEPSEEK, "status": "disabled"}, {"id": PANGU, "status": "active"}]
        self.get.return_value = httpx.Response(200, json={"object": "list", "data": models})
        for endpoint in (None, PUBLIC_V2, PUBLIC_V2 + "/"):
            with self.subTest(endpoint=endpoint):
                self.get.reset_mock()
                options = {} if endpoint is None else {"maas_base_url": endpoint}
                self.validate(api_key="test-only", **options)
                self.get.assert_called_once_with(
                    PUBLIC_V2 + "/models",
                    headers={"Authorization": "Bearer test-only"},
                    timeout=10.0,
                    follow_redirects=False,
                )

    def test_list_access_does_not_require_an_active_model(self):
        for models in ([], [{"id": PANGU, "status": "disabled"}]):
            with self.subTest(models=models):
                self.get.return_value = httpx.Response(200, json={"object": "list", "data": models})
                self.validate(api_key="test-only")
        self.assertEqual(self.get.call_count, 2)

    def test_custom_provider_does_not_fall_back_to_inference(self):
        self.get.return_value = httpx.Response(404)
        with self.assertRaisesRegex(CredentialsValidateFailedError, "404"):
            self.validate(maas_base_url=CUSTOM + "/", api_key="test-only")
        self.get.assert_called_once()
        self.assertEqual(self.get.call_args.args[0], CUSTOM + "/models")

    def test_model_credentials_only_list_models(self):
        self.get.return_value = httpx.Response(200, json={"object": "list", "data": []})
        classes = (
            HuaweiCloudMaasLargeLanguageModel,
            HuaweiCloudMaasTextEmbeddingModel,
            HuaweiCloudMaasRerankModel,
        )
        for cls, endpoint in product(classes, (None, CUSTOM + "/")):
            with self.subTest(cls=cls, endpoint=endpoint), patch.object(cls, "_invoke") as invoke:
                self.get.reset_mock()
                credentials = {"api_key": "test-only"}
                if endpoint:
                    credentials["maas_base_url"] = endpoint
                object.__new__(cls).validate_credentials("custom-model", credentials)
                invoke.assert_not_called()
                self.get.assert_called_once_with(
                    (endpoint or PUBLIC_V2).rstrip("/") + "/models",
                    headers={"Authorization": "Bearer test-only"},
                    timeout=10.0,
                    follow_redirects=False,
                )

    def test_missing_key(self):
        for key in (None, "", "  "):
            with self.assertRaises(CredentialsValidateFailedError):
                self.validate(api_key=key)
        self.get.assert_not_called()
        self.provider.get_model_instance.assert_not_called()

    def test_http_errors_and_redirects(self):
        for code in (301, 401, 403, 429, 500):
            with self.subTest(code=code):
                self.get.return_value = httpx.Response(code, text="test-only")
                with self.assertRaisesRegex(CredentialsValidateFailedError, str(code)) as err:
                    self.validate(api_key="test-only")
                self.assertNotIn("test-only", str(err.exception))
                if code in (401, 403):
                    self.assertIn("denied", str(err.exception))

    def test_invalid_success_response(self):
        for body in (
            b"not json",
            b'{"error_code":"ModelArts.81015"}',
            b'{"object":"list","data":[],"error":"denied"}',
            b'{"object":"list","data":{}}',
            b'{"object":"list","data":[{}]}',
            b'{"object":"list","data":[{"id":123}]}',
            b'[]',
        ):
            with self.subTest(body=body):
                self.get.return_value = httpx.Response(200, content=body)
                with self.assertRaises(CredentialsValidateFailedError):
                    self.validate(api_key="test-only")

    def test_transport_errors(self):
        for error, message in (
            (httpx.ReadTimeout("test-only"), "timed out"),
            (httpx.ConnectError("test-only"), "Could not request"),
        ):
            with self.subTest(error=type(error)):
                self.get.side_effect = error
                with self.assertRaisesRegex(CredentialsValidateFailedError, message) as err:
                    self.validate(api_key="test-only")
                self.assertNotIn("test-only", str(err.exception))
