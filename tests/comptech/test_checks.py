"""Unit tests for gateway/comptech/checks.py: what LiteLLM loaded, checked after start-up."""

from types import SimpleNamespace

import pytest

from gateway.comptech import checks, guard

ENV = {"CONFIG_FILE_PATH": "/app/gateway/comptech/config.yaml"}
MODELS = frozenset({"local-model"})


def proxy(**changes: object) -> SimpleNamespace:
    deployment = {"model_name": "local-model", "litellm_params": {"model": "hosted_vllm/local-model", "api_base": "http://stub:8000/v1"}}
    from gateway.comptech import signin_hook

    values = {
        "user_custom_auth": signin_hook.user_api_key_auth,
        "premium_user": False,
        "user_config_file_path": ENV["CONFIG_FILE_PATH"],
        "llm_router": SimpleNamespace(model_list=[deployment], disable_cooldowns=True),
    }
    values.update(changes)
    return SimpleNamespace(**values)


@pytest.fixture(autouse=True)
def guard_passes(monkeypatch):
    monkeypatch.setattr(guard, "collect_problems", lambda environ: [])
    monkeypatch.setattr(checks, "REQUIRED_CALLBACK_CLASSES", frozenset())


def test_good_start_up_passes():
    assert checks.after_start_up_problems(proxy(), ENV, MODELS) == []


@pytest.mark.parametrize("premium", [True, None, "False"])
def test_premium_must_be_false(premium):
    assert any("paid features" in p for p in checks.after_start_up_problems(proxy(premium_user=premium), ENV, MODELS))


def test_settings_file_must_be_the_checked_one():
    problems = checks.after_start_up_problems(proxy(user_config_file_path="/elsewhere.yaml"), ENV, MODELS)
    assert any("did not load the settings file" in p for p in problems)


@pytest.mark.parametrize("router", [None, SimpleNamespace(model_list=[], disable_cooldowns=True)])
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
    router = SimpleNamespace(model_list=[{"model_name": "local-model", "litellm_params": params}], disable_cooldowns=True)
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
    values["num_retries"] = 0
    values.update(changes)
    return SimpleNamespace(**values)


class FakeHook:
    def on_success(self) -> None:
        pass


def test_clean_litellm_passes(monkeypatch):
    monkeypatch.setattr(checks, "ALLOWED_CALLBACK_CLASSES", frozenset({f"{__name__}.FakeHook"}))
    assert checks.after_start_up_problems(proxy(), ENV, MODELS, litellm_stub(callbacks=[FakeHook()])) == []


def test_unknown_callback_objects_refused():
    problems = checks.after_start_up_problems(proxy(), ENV, MODELS, litellm_stub(success_callback=[FakeHook()]))
    assert any("FakeHook" in p for p in problems)


def test_callback_methods_are_named_precisely():
    found = checks.callback_classes(litellm_stub(callbacks=[FakeHook().on_success, FakeHook(), "langsmith"]))
    assert found == {f"{__name__}.FakeHook.on_success", f"{__name__}.FakeHook", "str:langsmith"}


@pytest.mark.parametrize(
    ("changes", "text"),
    [
        ({"open_telemetry_logger": object()}, "OpenTelemetry"),
        ({"proxy_logging_obj": SimpleNamespace(alerting=["slack"])}, "Alerting"),
        ({"general_settings": {"master_key": "x", "store_model_in_db": True}}, "store_model_in_db"),
        ({"llm_router": SimpleNamespace(model_list=[], cache=SimpleNamespace(redis_cache=object()))}, "Redis cache"),
    ],
)
def test_other_outside_services_refused(changes, text):
    assert any(text in p for p in checks.after_start_up_problems(proxy(**changes), ENV, MODELS))


def test_secret_manager_refused():
    problems = checks.after_start_up_problems(proxy(), ENV, MODELS, litellm_stub(secret_manager_client=object()))
    assert any("secret manager" in p for p in problems)


@pytest.mark.parametrize(
    ("api_key", "env", "text"),
    [
        ("os.environ/COMPTECH_GW_K", {"COMPTECH_GW_K": "oidc/google/x"}, "another reference"),
        ("oidc/env/LITELLM_MASTER_KEY", {}, "another reference"),
        ("os.environ/COMPTECH_GW_K", {"COMPTECH_GW_K": "the-master-key"}, "master key"),
        ("the-master-key", {}, "master key"),
    ],
)
def test_loaded_api_keys_checked(api_key, env, text):
    deployment = {"model_name": "local-model", "litellm_params": {"model": "hosted_vllm/x", "api_base": "http://stub:8000/v1", "api_key": api_key}}
    environ = {**ENV, "LITELLM_MASTER_KEY": "the-master-key", **env}
    problems = checks.after_start_up_problems(proxy(llm_router=SimpleNamespace(model_list=[deployment], disable_cooldowns=True)), environ, MODELS)
    assert any(text in p for p in problems)


def test_loop_check():
    import asyncio

    loop = asyncio.new_event_loop()
    try:
        assert checks.loop_problem(loop) is None
    finally:
        loop.close()

    class OtherLoop:
        pass

    OtherLoop.__module__ = "uvloop"
    assert "--loop asyncio" in checks.loop_problem(OtherLoop())


def test_our_sign_in_hook_must_be_loaded():
    problems = checks.after_start_up_problems(proxy(user_custom_auth=None), ENV, MODELS)
    assert any("sign-in hook" in p for p in problems)


def test_our_usage_recorder_must_be_in_both_async_lists(monkeypatch):
    monkeypatch.setattr(checks, "REQUIRED_CALLBACK_CLASSES", frozenset({f"{__name__}.FakeHook"}))
    monkeypatch.setattr(checks, "ALLOWED_CALLBACK_CLASSES", frozenset({f"{__name__}.FakeHook"}))
    hook = FakeHook()
    problems = checks.after_start_up_problems(proxy(), ENV, MODELS, litellm_stub(callbacks=[hook], _async_success_callback=[hook]))
    assert any("missing from _async_failure_callback" in p for p in problems)
    ok = litellm_stub(_async_success_callback=[hook], _async_failure_callback=[hook])
    assert checks.after_start_up_problems(proxy(), ENV, MODELS, ok) == []


def test_retries_must_be_off():
    problems = checks.after_start_up_problems(proxy(), ENV, MODELS, litellm_stub(num_retries=None))
    assert any("retries must be off" in p for p in problems)


@pytest.mark.parametrize(
    ("router_changes", "text"),
    [({"num_retries": 2}, "router's retries"), ({"retry_policy": object()}, "retry policy"), ({"fallbacks": [{"a": ["b"]}]}, "fallbacks"),
     ({"disable_cooldowns": False}, "cooldowns must be off")],
)
def test_router_retries_and_fallbacks_must_be_off(router_changes, text):
    deployment = {"model_name": "local-model", "litellm_params": {"model": "hosted_vllm/local-model", "api_base": "http://stub:8000/v1"}}
    router = SimpleNamespace(**{"model_list": [deployment], "num_retries": 0, "retry_policy": None, "fallbacks": [],
                                "disable_cooldowns": True, **router_changes})
    problems = checks.after_start_up_problems(proxy(llm_router=router), ENV, MODELS, litellm_stub())
    assert any(text in p for p in problems)
