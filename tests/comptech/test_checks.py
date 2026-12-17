"""Unit tests for gateway/comptech/checks.py: what LiteLLM loaded, checked after start-up."""

from collections.abc import Mapping
from types import SimpleNamespace
from typing import Final

import pytest

from gateway.comptech import checks, guard

ENV = {"CONFIG_FILE_PATH": "/app/gateway/comptech/config.yaml"}
MODELS = frozenset({"local-model"})


DEPLOYMENT = {"model_name": "local-model", "litellm_params": {"model": "hosted_vllm/local-model", "api_base": "http://stub:8000/v1"}}


def router(**changes: object) -> SimpleNamespace:
    """A stand-in for LiteLLM's router, with every setting checks.py reads, all empty."""
    values = {name: None for name in checks.RENAMING_ROUTER_SETTINGS}
    values.update(model_list=[DEPLOYMENT], disable_cooldowns=True, pattern_router=SimpleNamespace(patterns={}),
                  num_retries=0, retry_policy=None, fallbacks=[])
    values.update(changes)
    return SimpleNamespace(**values)


def proxy(**changes: object) -> SimpleNamespace:
    from gateway.comptech import signin_hook

    values = {
        "user_custom_auth": signin_hook.user_api_key_auth,
        "premium_user": False,
        "user_config_file_path": ENV["CONFIG_FILE_PATH"],
        "llm_router": router(),
        "user_model": None,
        "user_api_base": None,
    }
    values.update(changes)
    return SimpleNamespace(**values)


@pytest.fixture(autouse=True)
def guard_passes(monkeypatch):
    monkeypatch.setattr(guard, "collect_problems", lambda environ: [])
    monkeypatch.setattr(checks, "REQUIRED_CALLBACK_CLASSES", frozenset())


def test_good_start_up_passes():
    assert checks.after_start_up_problems(proxy(), ENV, MODELS) == []


def test_runtime_reader_release_cannot_be_downgraded_aliased_or_duplicated() -> None:
    from gateway.comptech.model_rules import ModelRules
    from tests.comptech.test_reader_policy import HOST, MODEL, reader_rules

    rules: Final = ModelRules(reader_rules())
    key: Final = "m" * 40
    env: Final = {**ENV, "COMPTECH_GW_MODEL_API_KEY": key, "COMPTECH_GW_MASTER_KEY": "s" * 40}
    params: Final = {"model": f"hosted_vllm/{MODEL}", "api_base": f"https://{HOST}/v1"}

    def accepted(changes: Mapping[str, str] | None = None, count: int = 1, disabled: object = True) -> bool:
        engine: Final = proxy(
            general_settings={"disable_model_info_refresh": disabled} if disabled is not None else {},
            llm_router=router(model_list=[
                {"model_name": MODEL, "litellm_params": {**params, **(changes or {})}} for _ in range(count)
            ]),
        )
        return not checks.after_start_up_problems(
            engine, env, frozenset({MODEL}), expected_hosts=rules.hosts, expected_reader=rules.reader,
        )

    assert accepted()
    assert not accepted(disabled=False)
    assert not accepted(disabled=1)
    assert not accepted(disabled=None)
    assert not accepted(count=2)
    assert not accepted({"api_base": f"http://{HOST}/v1"})
    assert not accepted({"api_key": "k" * 40})
    assert not accepted({"api_key": key})
    assert not accepted({"model": "hosted_vllm/other"})
    alias: Final = {"model_name": "local-model", "litellm_params": params}
    engine: Final = proxy(llm_router=router(model_list=[alias]))
    assert checks.after_start_up_problems(engine, env, MODELS, expected_hosts={"local-model": HOST})


@pytest.mark.parametrize("premium", [True, None, "False"])
def test_premium_must_be_false(premium):
    assert any("paid features" in p for p in checks.after_start_up_problems(proxy(premium_user=premium), ENV, MODELS))


def test_settings_file_must_be_the_checked_one():
    problems = checks.after_start_up_problems(proxy(user_config_file_path="/elsewhere.yaml"), ENV, MODELS)
    assert any("did not load the settings file" in p for p in problems)


@pytest.mark.parametrize("loaded", [None, router(model_list=[])])
def test_models_must_be_loaded(loaded):
    assert any("No model was loaded" in p for p in checks.after_start_up_problems(proxy(llm_router=loaded), ENV, MODELS))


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
    values.update({name: None for name in checks.RENAMING_LITELLM_SETTINGS})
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
    # Named by its full module path, which an operator needs to find it (not only "FakeHook").
    assert (f"Callbacks beyond the clean start-up set are present: {__name__}.FakeHook "
            '("engine." is the engine\'s package).') in problems


def test_an_engine_callback_is_named_by_its_path_with_the_engine_worded():
    """Fable's verification review, finding 7: the path stays findable, the engine's name does not show."""
    EngineHook = type("SomeLogger", (), {"__module__": "litellm.integrations.some_logger"})
    problems = checks.after_start_up_problems(proxy(), ENV, MODELS, litellm_stub(success_callback=[EngineHook()]))
    line = next(p for p in problems if p.startswith("Callbacks beyond"))
    assert "engine.integrations.some_logger.SomeLogger" in line and "litellm" not in line.lower()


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
    environ = {**ENV, "COMPTECH_GW_MASTER_KEY": "the-master-key", **env}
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
    loaded = router(**{"num_retries": 0, "retry_policy": None, "fallbacks": [], **router_changes})
    problems = checks.after_start_up_problems(proxy(llm_router=loaded), ENV, MODELS, litellm_stub())
    assert any(text in p for p in problems)


# ----- step 5: LiteLLM must call the model that was checked -----
@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("context_window_fallbacks", [{"local-model": ["relay-model"]}]),
        ("content_policy_fallbacks", [{"local-model": ["relay-model"]}]),
        ("model_group_alias", {"local-model": "relay-model"}),
        ("default_deployment", {"model": "hosted_vllm/x"}),
        ("routing_groups", {"g": object()}),
        ("auto_routers", {"r": [object()]}),
        ("model_group_retry_policy", {"local-model": object()}),
        ("team_pattern_routers", {"team": object()}),
        ("provider_default_deployment_ids", ["x"]),
    ],
)
def test_router_renaming_settings_must_be_empty(name, value):
    problems = checks.after_start_up_problems(proxy(llm_router=router(**{name: value})), ENV, MODELS)
    assert any(f"router's {name} must be empty" in p for p in problems), problems


def test_router_wildcard_patterns_refused():
    loaded = router(pattern_router=SimpleNamespace(patterns={"x.*": [{}]}))
    problems = checks.after_start_up_problems(proxy(llm_router=loaded), ENV, MODELS)
    assert any("wildcard patterns must be empty" in p for p in problems), problems


@pytest.mark.parametrize("name", checks.RENAMING_LITELLM_SETTINGS)
def test_litellm_renaming_settings_must_be_empty(name):
    module = litellm_stub(**{name: {"local-model": "relay-model"} if name == "model_alias_map" else ["x"]})
    problems = checks.renaming_problems(None, module)
    assert problems == [f"The engine's {name} must be empty: it would call a model other than the one checked."]


@pytest.mark.parametrize("name", checks.RENAMING_PROXY_SETTINGS)
def test_the_proxys_model_and_address_overrides_must_be_empty(name):
    problems = checks.after_start_up_problems(proxy(**{name: "hosted_vllm/relay-model"}), ENV, MODELS)
    assert any(f"The proxy's {name} must be empty" in p for p in problems), problems


@pytest.mark.parametrize("name", checks.RENAMING_ROUTER_SETTINGS)
def test_a_setting_that_cannot_be_found_is_a_problem(name):
    # An upstream merge that renames a setting must stop the gateway, not pass a check that checks nothing.
    loaded = router()
    delattr(loaded, name)
    problems = checks.after_start_up_problems(proxy(llm_router=loaded), ENV, MODELS)
    assert any(f"router's {name} cannot be found" in p for p in problems), problems
    bare = proxy()
    del bare.user_model
    assert any("user_model cannot be found" in p for p in checks.after_start_up_problems(bare, ENV, MODELS))


def test_loaded_model_hosts_must_be_the_rules_files():
    assert checks.after_start_up_problems(proxy(), ENV, MODELS, expected_hosts={"local-model": "stub:8000"}) == []
    problems = checks.after_start_up_problems(proxy(), ENV, MODELS, expected_hosts={"local-model": "vllm:8000"})
    assert any("host and port are not the ones the rules file gives" in p for p in problems)


# The names are written out here, not taken from checks.py, so dropping one from checks.py fails a test.
EXPECTED_ROUTER = {
    "context_window_fallbacks", "content_policy_fallbacks", "model_group_alias", "default_deployment", "routing_groups",
    "auto_routers", "complexity_routers", "quality_routers", "adaptive_routers", "routing_plugins",
    "model_group_retry_policy", "team_pattern_routers", "provider_default_deployment_ids",
}
EXPECTED_LITELLM = {"model_alias_map", "context_window_fallbacks", "content_policy_fallbacks", "default_fallbacks"}
EXPECTED_PROXY = {"user_model", "user_api_base"}


def test_the_renaming_settings_checked_are_the_expected_ones():
    assert set(checks.RENAMING_ROUTER_SETTINGS) == EXPECTED_ROUTER
    assert set(checks.RENAMING_LITELLM_SETTINGS) == EXPECTED_LITELLM
    assert set(checks.RENAMING_PROXY_SETTINGS) == EXPECTED_PROXY


def test_the_renaming_settings_exist_in_this_litellm():
    """Read LiteLLM's source (it cannot be imported here): every name the checks read is set where expected."""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[2] / "litellm"
    router = (root / "router.py").read_text()
    for name in EXPECTED_ROUTER | {"fallbacks", "num_retries", "retry_policy", "disable_cooldowns", "pattern_router"}:
        assert re.search(rf"self\.{name}\s*(:[^=\n]+)?=", router), name
    module = (root / "__init__.py").read_text()
    for name in EXPECTED_LITELLM:
        assert re.search(rf"^{name}\s*(:[^=\n]+)?=", module, re.M), name
    proxy = (root / "proxy" / "proxy_server.py").read_text()
    for name in EXPECTED_PROXY:
        assert re.search(rf"^{name}\s*(:[^=\n]+)?=", proxy, re.M), name
    patterns = (root / "router_utils" / "pattern_match_deployments.py").read_text()
    assert re.search(r"self\.patterns\s*(:[^=\n]+)?=", patterns)


@pytest.mark.parametrize("name", ["fallbacks", "num_retries", "retry_policy"])
def test_a_missing_retry_or_fallback_setting_is_a_problem(name):
    loaded = router()
    delattr(loaded, name)
    assert checks.after_start_up_problems(proxy(llm_router=loaded), ENV, MODELS)


def test_engine_settings_after_start_up():
    from gateway.comptech import engine_settings
    from gateway.comptech.checks import engine_settings_problems

    good = dict(engine_settings.SETTINGS)
    headers = {"User-Agent": engine_settings.USER_AGENT}
    assert engine_settings_problems(good, headers) == []
    assert engine_settings_problems({**good, "LITELLM_OFFLINE_MODE": "1"}, headers) == [
        "The engine's setting LITELLM_OFFLINE_MODE changed during start-up."]
    assert engine_settings_problems(good, {"User-Agent": "litellm/1.0"}) == [
        "The engine's HTTP client did not take the gateway's User-Agent."]
