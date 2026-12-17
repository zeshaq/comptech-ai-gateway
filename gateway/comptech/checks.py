"""Checks run once LiteLLM has started, against what it actually loaded.

Kept apart from main.py so tests can run them on a stand-in for LiteLLM's
proxy_server module, without starting LiteLLM.
"""

from collections.abc import Mapping
from types import SimpleNamespace

from gateway.comptech import guard
from gateway.comptech.logs import engine_worded
from gateway.comptech.reader_policy import ReaderPolicy, reserved_model

# What a clean start-up holds, seen on 12 December 2026. A change after an upstream
# merge stops the gateway until someone looks at the new callback and adds it here.
ALLOWED_CALLBACK_CLASSES: frozenset[str] = frozenset(
    {
        "litellm._service_logger.ServiceLogging",
        "litellm.proxy.hooks.cache_control_check._PROXY_CacheControlCheck",
        "litellm.proxy.hooks.litellm_skills.main.SkillsInjectionHook",
        "litellm.proxy.hooks.max_budget_per_session_limiter._PROXY_MaxBudgetPerSessionHandler",
        "litellm.proxy.hooks.max_iterations_limiter._PROXY_MaxIterationsHandler",
        "litellm.proxy.hooks.model_max_budget_limiter._PROXY_VirtualKeyModelMaxBudgetLimiter",
        "litellm.proxy.hooks.parallel_request_limiter_v3._PROXY_MaxParallelRequestsHandler_v3",
        "litellm.proxy.hooks.prompt_cache_prediction.PromptCacheObserver",
        "litellm.proxy.hooks.responses_id_security.ResponsesIDSecurity",
        "litellm.proxy.hooks.sensitive_data_routing._PROXY_SensitiveDataRoutingHandler",
        "litellm.router.Router.async_deployment_callback_on_failure",
        "litellm.router.Router.deployment_callback_on_failure",
        "litellm.router.Router.deployment_callback_on_success",
        "litellm.router.Router.sync_deployment_callback_on_success",
        # Our own usage recorder (step 3), registered in main.py; required below.
        "gateway.comptech.usage.UsageRecorder",
    }
)
REQUIRED_CALLBACK_CLASSES: frozenset[str] = frozenset({"gateway.comptech.usage.UsageRecorder"})


CALLBACK_LISTS = (
    "callbacks", "input_callback", "success_callback", "failure_callback", "service_callback",
    "_async_success_callback", "_async_failure_callback", "_async_input_callback", "audit_log_callbacks",
    "pre_call_rules", "post_call_rules", "batch_line_item_callbacks",
)


def callback_classes(litellm_module: object, lists: tuple[str, ...] = CALLBACK_LISTS) -> set[str]:
    """Every callback LiteLLM holds, by its class's full name ("str" for a callback named by text)."""
    found = set()
    for name in lists:
        for c in getattr(litellm_module, name, None) or []:
            if isinstance(c, str):
                found.add("str:" + c)
            elif hasattr(c, "__qualname__") and hasattr(c, "__module__"):  # a function or bound method
                found.add(f"{c.__module__}.{c.__qualname__}")
            else:
                found.add(f"{type(c).__module__}.{type(c).__qualname__}")
    return found


def loop_problem(loop: object) -> str | None:
    """Only Python's own event loop lets the connection check (egress.py) see every connection."""
    module = type(loop).__module__
    if module.split(".")[0] == "asyncio":
        return None
    return f"uvicorn runs on {module}. Run it with --loop asyncio: other event loops open connections out of sight of the connection check."


def _api_key_problem(value: object, environ: Mapping[str, str]) -> str | None:
    if isinstance(value, str) and value.startswith("os.environ/"):
        value = environ.get(value.removeprefix("os.environ/"), "")
    if not isinstance(value, str) or not value:
        return None
    if value.lower().startswith(("os.environ/", "oidc/")):
        return "it is another reference, which the engine would resolve again"
    master = environ.get(guard.MASTER_KEY_ENV)
    if master and master in value:
        return "it is the master key, which must never leave the gateway"
    return None


# Settings that would let LiteLLM call a model other than the one the model rules checked (step 5).
# Only the settings allow-list closes them; these checks confirm it after loading.
# A setting that is missing counts as a problem: after an upstream merge renames one, the gateway stops
# until someone looks, instead of passing a check that no longer checks anything.
RENAMING_ROUTER_SETTINGS: tuple[str, ...] = (
    "context_window_fallbacks", "content_policy_fallbacks", "model_group_alias", "default_deployment",
    "routing_groups", "auto_routers", "complexity_routers", "quality_routers", "adaptive_routers", "routing_plugins",
    "model_group_retry_policy", "team_pattern_routers", "provider_default_deployment_ids",
)
RENAMING_LITELLM_SETTINGS: tuple[str, ...] = (
    "model_alias_map", "context_window_fallbacks", "content_policy_fallbacks", "default_fallbacks",
)
# The proxy's own overrides of every call's model and address (set from WORKER_CONFIG or the command line).
RENAMING_PROXY_SETTINGS: tuple[str, ...] = ("user_model", "user_api_base")
_MISSING = object()


def _empty_or_problem(owner: object, name: str, where: str) -> str | None:
    value = getattr(owner, name, _MISSING)
    if value is _MISSING:
        return f"{where} {name} cannot be found, so it cannot be checked (has an upstream merge renamed it?)."
    if value:
        return f"{where} {name} must be empty: it would call a model other than the one checked."
    return None


def renaming_problems(router: object, litellm_module: object | None, proxy_server: object | None = None) -> list[str]:
    checks = []
    if router is not None:
        checks += [(router, name, "The router's") for name in RENAMING_ROUTER_SETTINGS]
        checks.append((getattr(router, "pattern_router", None), "patterns", "The router's wildcard"))
    if litellm_module is not None:
        checks += [(litellm_module, name, "The engine's") for name in RENAMING_LITELLM_SETTINGS]
    if proxy_server is not None:
        checks += [(proxy_server, name, "The proxy's") for name in RENAMING_PROXY_SETTINGS]
    return [p for p in (_empty_or_problem(*c) for c in checks) if p]


def after_start_up_problems(
    proxy_server: object, environ: Mapping[str, str], expected_models: frozenset[str], litellm_module: object | None = None,
    expected_hosts: Mapping[str, str] | None = None, expected_reader: ReaderPolicy | None = None,
) -> list[str]:
    problems = guard.collect_problems(environ)
    if getattr(proxy_server, "prisma_client", None) is not None:
        problems.append("A database is connected. Step 1 runs without one.")
    if getattr(proxy_server, "redis_usage_cache", None) is not None:
        problems.append("A Redis connection is set up. Step 1 runs without one.")
    if litellm_module is not None:
        if getattr(litellm_module, "cache", None) is not None:
            problems.append("A response cache is set up. Step 1 runs without one.")
        if getattr(litellm_module, "secret_manager_client", None) is not None:
            problems.append("A secret manager is set up. Step 1 reads secrets from its environment only.")
        for list_name in ("_async_success_callback", "_async_failure_callback"):
            in_list = callback_classes(SimpleNamespace(**{list_name: getattr(litellm_module, list_name, None) or []}),
                                       lists=(list_name,))
            missing = sorted(REQUIRED_CALLBACK_CLASSES - in_list)
            if missing:
                problems.append(f"The gateway's own callbacks are missing from {list_name}: {', '.join(missing)}.")
        if getattr(litellm_module, "turn_off_message_logging", False):
            problems.append("The engine's message logging must stay on: without it every fingerprint would be of redacted text.")
        if getattr(litellm_module, "num_retries", None) != 0:
            problems.append("The engine's retries must be off (num_retries 0): a retry is model work it reports as 0 tokens.")
    router_for_retries = getattr(proxy_server, "llm_router", None)
    if router_for_retries is not None:
        if getattr(router_for_retries, "num_retries", None) != 0:  # missing counts as on
            problems.append("The router's retries must be off (num_retries 0).")
        if getattr(router_for_retries, "retry_policy", _MISSING) is not None:
            problems.append("The router must have no retry policy.")
        if getattr(router_for_retries, "disable_cooldowns", False) is not True:
            problems.append("The router's cooldowns must be off: with one model they turn an outage into rate limits.")
        if getattr(router_for_retries, "fallbacks", _MISSING):  # missing counts as set
            problems.append("The router must have no fallbacks: a fallback is another model call.")
        unknown = sorted(callback_classes(litellm_module) - ALLOWED_CALLBACK_CLASSES)
        if unknown:
            # Full module paths: they are what an operator needs to find the cause. The engine's package is
            # written "engine" (engine.integrations.x.Y is litellm/integrations/x.py, class Y), so a refusal
            # names no engine and needs no exception of its own (Fable's verification review, finding 7).
            shown = ", ".join(engine_worded(name) for name in unknown)
            problems.append(f"Callbacks beyond the clean start-up set are present: {shown} "
                            "(\"engine.\" is the engine's package).")
    if getattr(proxy_server, "premium_user", None) is not False:
        problems.append("The engine's paid features are on.")
    if getattr(proxy_server, "user_config_file_path", None) != environ.get("CONFIG_FILE_PATH"):
        problems.append("The engine did not load the settings file the guard checked.")
    if getattr(proxy_server, "open_telemetry_logger", None) is not None:
        problems.append("OpenTelemetry export is set up. Step 1 sends nothing out.")
    logging_obj = getattr(proxy_server, "proxy_logging_obj", None)
    if logging_obj is not None and getattr(logging_obj, "alerting", None):
        problems.append("Alerting to outside services is set up.")
    general = getattr(proxy_server, "general_settings", None) or {}
    problems.extend(guard.general_settings_problems(general, reader=expected_reader is not None))
    from gateway.comptech import signin_hook

    if getattr(proxy_server, "user_custom_auth", None) is not signin_hook.user_api_key_auth:
        problems.append("The engine did not load the gateway's own sign-in hook.")
    router = getattr(proxy_server, "llm_router", None)
    if getattr(getattr(router, "cache", None), "redis_cache", None) is not None:
        problems.append("The router has a Redis cache. Step 1 runs without one.")
    deployments = getattr(router, "model_list", None) or []
    if not deployments:
        problems.append("No model was loaded from the settings file.")
    if expected_reader is not None and len(deployments) != 1:
        problems.append("Reader needs exactly one deployment.")
    loaded = set()
    for deployment in deployments:
        name = deployment.get("model_name")
        loaded.add(name)
        params = deployment.get("litellm_params") or {}
        if expected_reader is not None:
            problems += guard.reader_deployment_problems(params, expected_reader, environ)
        elif reserved_model(name) or reserved_model(params.get("model")):
            problems.append("A private Reader model cannot be loaded without a dedicated release.")
        address = params.get("api_base") or ""
        reason = guard.local_address_problem(address) if address else "it is empty"
        if reason:
            problems.append(f"The model {name!r} has an address that is not on the local network after loading: {reason}.")
        if not str(params.get("model", "")).startswith(guard.LOCAL_PROVIDERS):
            problems.append(f"The model {name!r} does not use a model server on our own machines after loading.")
        if expected_hosts is not None and _host(address) != expected_hosts.get(name):
            problems.append(f"The model {name!r} has an address whose host and port are not the ones the rules file gives, after loading.")
        key_problem = _api_key_problem(params.get("api_key"), environ)
        if key_problem:
            problems.append(f"The model {name!r} has an api_key that cannot be used: {key_problem}.")
    if deployments and loaded != set(expected_models):
        problems.append("The engine loaded different models from the ones the guard checked.")
    problems += renaming_problems(router, litellm_module, proxy_server)
    return problems


def _host(address: object) -> str:
    from gateway.comptech.model_rules import host_of

    if isinstance(address, str) and address.startswith("os.environ/"):
        return ""  # LiteLLM resolves references while loading; an unresolved one matches no host
    return host_of(address) if isinstance(address, str) else ""


def engine_settings_problems(environ: Mapping[str, str], http_headers: Mapping[str, str]) -> list[str]:
    """After start-up: the engine's own settings still have the values engine_settings.py set, and the
    headers its HTTP client made while loading carry the gateway's User-Agent."""
    from gateway.comptech import engine_settings

    problems = [
        f"The engine's setting {name} changed during start-up."
        for name, value in engine_settings.SETTINGS.items()
        if environ.get(name) != value
    ]
    if dict(http_headers) != {"User-Agent": engine_settings.USER_AGENT}:
        problems.append("The engine's HTTP client did not take the gateway's User-Agent.")
    return problems

