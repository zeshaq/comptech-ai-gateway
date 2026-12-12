"""Unit tests for gateway/comptech/checks.py: what LiteLLM loaded, checked after start-up."""

from types import SimpleNamespace

import pytest

from gateway.comptech import checks, guard

ENV = {"CONFIG_FILE_PATH": "/app/gateway/comptech/config.yaml"}
MODELS = frozenset({"local-model"})


def proxy(**changes: object) -> SimpleNamespace:
    deployment = {"model_name": "local-model", "litellm_params": {"model": "hosted_vllm/local-model", "api_base": "http://stub:8000/v1"}}
    values = {
        "premium_user": False,
        "user_config_file_path": ENV["CONFIG_FILE_PATH"],
        "llm_router": SimpleNamespace(model_list=[deployment]),
    }
    values.update(changes)
    return SimpleNamespace(**values)


@pytest.fixture(autouse=True)
def guard_passes(monkeypatch):
    monkeypatch.setattr(guard, "collect_problems", lambda environ: [])


def test_good_start_up_passes():
    assert checks.after_start_up_problems(proxy(), ENV, MODELS) == []


@pytest.mark.parametrize("premium", [True, None, "False"])
def test_premium_must_be_false(premium):
    assert any("paid features" in p for p in checks.after_start_up_problems(proxy(premium_user=premium), ENV, MODELS))


def test_settings_file_must_be_the_checked_one():
    problems = checks.after_start_up_problems(proxy(user_config_file_path="/elsewhere.yaml"), ENV, MODELS)
    assert any("did not load the settings file" in p for p in problems)


@pytest.mark.parametrize("router", [None, SimpleNamespace(model_list=[])])
def test_models_must_be_loaded(router):
    assert any("No model was loaded" in p for p in checks.after_start_up_problems(proxy(llm_router=router), ENV, MODELS))


@pytest.mark.parametrize(
    ("params", "text"),
    [
        ({"model": "hosted_vllm/x", "api_base": ""}, "not on the local network"),
        ({"model": "hosted_vllm/x"}, "not on the local network"),
        ({"model": "hosted_vllm/x", "api_base": "https://api.openai.com/v1"}, "not on the local network"),
        ({"model": "openai/x", "api_base": "http://stub:8000/v1"}, "our own machines"),
    ],
)
def test_loaded_models_must_stay_local(params, text):
    router = SimpleNamespace(model_list=[{"model_name": "local-model", "litellm_params": params}])
    assert any(text in p for p in checks.after_start_up_problems(proxy(llm_router=router), ENV, MODELS))


def test_loaded_models_must_match_the_checked_ones():
    problems = checks.after_start_up_problems(proxy(), ENV, frozenset({"other"}))
    assert any("different models" in p for p in problems)


def test_guard_problems_are_included(monkeypatch):
    monkeypatch.setattr(guard, "collect_problems", lambda environ: ["a .env file appeared"])
    assert "a .env file appeared" in checks.after_start_up_problems(proxy(), ENV, MODELS)


def litellm_stub(**changes: object) -> SimpleNamespace:
    values = {name: [] for name in checks.CALLBACK_LISTS}
    values["cache"] = None
    values.update(changes)
    return SimpleNamespace(**values)


def test_clean_litellm_passes():
    assert checks.after_start_up_problems(proxy(), ENV, MODELS, litellm_stub(callbacks=[object()])) == []


@pytest.mark.parametrize(
    ("proxy_changes", "litellm_changes", "text"),
    [
        ({"prisma_client": object()}, {}, "database"),
        ({"redis_usage_cache": object()}, {}, "Redis"),
        ({}, {"cache": object()}, "cache"),
        ({}, {"success_callback": ["langsmith"]}, "langsmith"),
        ({}, {"_async_failure_callback": ["sentry"]}, "sentry"),
        ({}, {"callbacks": ["datadog"]}, "datadog"),
    ],
)
def test_outside_services_after_start_up_refused(proxy_changes, litellm_changes, text):
    problems = checks.after_start_up_problems(proxy(**proxy_changes), ENV, MODELS, litellm_stub(**litellm_changes))
    assert any(text in p for p in problems)
