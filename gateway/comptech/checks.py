"""Checks run once LiteLLM has started, against what it actually loaded.

Kept apart from main.py so tests can run them on a stand-in for LiteLLM's
proxy_server module, without starting LiteLLM.
"""

from collections.abc import Mapping

from gateway.comptech import guard


def after_start_up_problems(proxy_server: object, environ: Mapping[str, str], expected_models: frozenset[str]) -> list[str]:
    problems = guard.collect_problems(environ)
    if getattr(proxy_server, "premium_user", None) is not False:
        problems.append("LiteLLM's paid features are on.")
    if getattr(proxy_server, "user_config_file_path", None) != environ.get("CONFIG_FILE_PATH"):
        problems.append("LiteLLM did not load the settings file the guard checked.")
    router = getattr(proxy_server, "llm_router", None)
    deployments = getattr(router, "model_list", None) or []
    if not deployments:
        problems.append("No model was loaded from the settings file.")
    loaded = set()
    for deployment in deployments:
        name = deployment.get("model_name")
        loaded.add(name)
        params = deployment.get("litellm_params") or {}
        address = params.get("api_base") or ""
        reason = guard.local_address_problem(address) if address else "it is empty"
        if reason:
            problems.append(f"The model {name!r} has an address that is not on the local network after loading: {reason}.")
        if not str(params.get("model", "")).startswith(guard.LOCAL_PROVIDERS):
            problems.append(f"The model {name!r} does not use a model server on our own machines after loading.")
    if deployments and loaded != set(expected_models):
        problems.append("LiteLLM loaded different models from the ones the guard checked.")
    return problems
