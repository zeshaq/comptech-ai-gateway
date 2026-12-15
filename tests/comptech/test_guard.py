"""Unit tests for gateway/comptech/guard.py (plan point 2). No LiteLLM needed."""

from pathlib import Path

import pytest

from gateway.comptech import guard
from tests.comptech.tokens import issuer_entry, jwks, models_section, public_jwk, rsa_key, write_signin

GOOD_KEY = "k" * 40
SHIPPED = Path(__file__).resolve().parents[2] / "gateway" / "comptech" / "config.yaml"


def good_env(**changes: str | None) -> dict[str, str]:
    env = {name: "true" for name in guard.REQUIRED_TRUE_ENV}
    env.update(guard.REQUIRED_EXACT_ENV)
    env["COMPTECH_GW_MASTER_KEY"] = GOOD_KEY
    env["CONFIG_FILE_PATH"] = "/app/gateway/comptech/config.yaml"
    env["COMPTECH_GW_MODEL_API_BASE"] = "http://model-server:8000/v1"
    env["COMPTECH_GW_SIGNIN_FILE"] = "/config/signin.yaml"
    for name, value in changes.items():
        if value is None:
            env.pop(name, None)
        else:
            env[name] = value
    return env


def good_settings(**changes: object) -> dict:
    settings: dict = {
        "model_list": [
            {
                "model_name": "local-model",
                "litellm_params": {"model": "hosted_vllm/local-model", "api_base": "os.environ/COMPTECH_GW_MODEL_API_BASE"},
            }
        ],
        "general_settings": {"master_key": "os.environ/COMPTECH_GW_MASTER_KEY", "custom_auth": guard.HOOK_PATH},
        "litellm_settings": {"telemetry": False},
    }
    settings.update(changes)
    return settings


def has(problems: list[str], text: str) -> bool:
    return any(text in p for p in problems)


# ----- environment -----
def test_good_environment_passes():
    assert guard.check_environment(good_env()) == []


@pytest.mark.parametrize("name", ["LITELLM_LICENSE", "LITELLM_SECRET_AWS_KMS_LITELLM_LICENSE", "litellm_license"])
@pytest.mark.parametrize("value", ["", "abc"])
def test_licence_in_environment_refused_under_any_name_even_empty(name, value):
    assert has(guard.check_environment(good_env(**{name: value})), name)


@pytest.mark.parametrize("name", sorted(guard.FORBIDDEN_ENV))
def test_other_forbidden_environment_refused(name):
    assert has(guard.check_environment(good_env(**{name: "x"})), name)


@pytest.mark.parametrize("name", guard.REQUIRED_TRUE_ENV)
@pytest.mark.parametrize("value", [None, "false", "0", "", "1", "yes", "on", "True", "TRUE", " true"])
def test_offline_settings_must_be_exactly_true(name, value):
    assert has(guard.check_environment(good_env(**{name: value})), name)


@pytest.mark.parametrize("value", [None, "DEV", "production", ""])
def test_litellm_mode_must_be_production(value):
    assert has(guard.check_environment(good_env(LITELLM_MODE=value)), "LITELLM_MODE")


@pytest.mark.parametrize("key", [None, "", "short", "os.environ/" + "x" * 40])
def test_master_key_required_and_strong(key):
    assert has(guard.check_environment(good_env(COMPTECH_GW_MASTER_KEY=key)), "COMPTECH_GW_MASTER_KEY")


def test_config_path_required():
    assert has(guard.check_environment(good_env(CONFIG_FILE_PATH=None)), "CONFIG_FILE_PATH")


@pytest.mark.parametrize("path", ["/x/settings.conf", "/x/config.json", "/x/config.yaml.bak", "/x/config"])
def test_config_path_must_be_yaml(path):
    assert has(guard.check_environment(good_env(CONFIG_FILE_PATH=path)), ".yaml or .yml")


@pytest.mark.parametrize("path", ["/x/config.yaml", "/x/config.yml", "/x/CONFIG.YAML"])
def test_yaml_paths_accepted(path):
    assert guard.check_environment(good_env(CONFIG_FILE_PATH=path)) == []


# ----- settings file -----
def test_good_settings_pass():
    assert guard.check_settings(good_settings(), good_env()) == []


@pytest.mark.parametrize(
    ("section", "key", "value"),
    [
        (None, "include", ["other.yaml"]),
        (None, "environment_variables", {"X": "1"}),
        (None, "router_settings", {"pass_through_all_models": True}),
        (None, "callbacks", ["datadog"]),
        ("general_settings", "litellm_license", "x"),
        ("general_settings", "litellm_license", False),  # LiteLLM checks presence only, then calls home
        ("general_settings", "litellm_license", None),
        ("general_settings", "allow_requests_on_db_unavailable", False),
        ("general_settings", "allow_client_side_credentials", True),
        ("general_settings", "custom_auth", "x.y"),
        ("litellm_settings", "success_callback", ["langsmith"]),
        ("litellm_settings", "callbacks", ["datadog"]),
        ("litellm_settings", "failure_callback", ["sentry"]),
    ],
)
def test_settings_outside_the_allow_list_refused_whatever_the_value(section, key, value):
    settings = good_settings()
    (settings if section is None else settings[section])[key] = value
    assert has(guard.check_settings(settings, good_env()), key)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("configurable_clientside_auth_params", ["api_base"]),
        ("aws_region_name", "eu-west-1"),
        ("vertex_project", "x"),
        ("custom_llm_provider", "openai"),
    ],
)
def test_model_params_outside_the_allow_list_refused(key, value):
    settings = good_settings()
    settings["model_list"][0]["litellm_params"][key] = value
    assert has(guard.check_settings(settings, good_env()), key)


@pytest.mark.parametrize(
    "model",
    ["openai/local-model", "sagemaker/x", "watsonx/ibm/granite", "azure/x", "anthropic/claude", "local-model", "", None],
)
def test_only_local_model_servers(model):
    settings = good_settings()
    settings["model_list"][0]["litellm_params"]["model"] = model
    assert has(guard.check_settings(settings, good_env()), "model server on our own machines")


@pytest.mark.parametrize(
    "address",
    [
        "http://stub:8000/v1", "http://vllm.comptech.svc:8000/v1", "http://gpu.internal/v1", "https://box.lan/v1",
        "http://10.0.0.5:8000/v1", "http://192.168.1.9/v1", "http://172.20.0.3/v1", "http://127.0.0.1:8000/v1",
        "http://[fd00::5]:8000/v1",
    ],
)
def test_local_addresses_accepted(address):
    assert guard.local_address_problem(address) is None


@pytest.mark.parametrize(
    ("address", "reason"),
    [
        ("https://api.openai.com/v1", "not a local one"),
        ("http://example.com/v1", "not a local one"),
        ("http://93.184.216.34/v1", "private address range"),
        ("http://169.254.169.254/latest", "private address range"),
        ("ftp://stub/v1", "not an http or https"),
        ("stub:8000", "not an http or https"),
        ("http://[2606:4700::1111]/v1", "private address range"),
        ("http://8.8.8.8/v1", "private address range"),
        ("http://api\u3002openai\u3002com/v1", "characters other than ASCII"),
        ("http://0xA9FEA9FE/v1", "is a number"),
        ("http://2852039166/v1", "is a number"),
        ("http://metadata.google.internal/", "metadata"),
        ("http://metadata/", "metadata"),
        ("http://instance-data.eu-west-1.compute.internal/", "metadata"),
        ("http://[fd00:ec2::254]/", "metadata"),
        ("http://[fd20:ce::254]/", "metadata"),
        ("http://[2002:808:808::1]/v1", "private address range"),
        ("http://0251.0376.0251.0376/v1", "is a number"),
        ("http://[::ffff:169.254.169.254]/", "private address range"),
        ("http://stub@evil.com/v1", "user name or password"),
        ("http://user:pass@stub:8000/v1", "user name or password"),
        ("http://host.123/v1", "is a number"),
        ("http://b\u00fccher.internal/v1", "characters other than ASCII"),
        ("http://[2001:db8::1]/v1", "private address range"),
        ("http://100.64.0.1/v1", "private address range"),
        ("http://[10.0.0.1]/v1", "well-formed"),
        ("http://stub:99999/v1", "well-formed"),
    ],
)
def test_outside_addresses_refused(address, reason):
    problem = guard.local_address_problem(address)
    assert problem is not None and reason in problem, problem


def test_outside_model_address_refused_in_settings():
    problems = guard.check_settings(good_settings(), good_env(COMPTECH_GW_MODEL_API_BASE="https://api.openai.com/v1"))
    assert has(problems, "not on the local network")


@pytest.mark.parametrize("api_key", ["sk-literal", 42])
def test_model_api_key_must_come_from_environment(api_key):
    settings = good_settings()
    settings["model_list"][0]["litellm_params"]["api_key"] = api_key
    assert has(guard.check_settings(settings, good_env()), "api_key")


@pytest.mark.parametrize("name", ["a,b", "openai/x", "", None, "*", "local model", "modèle", "x" * 65, "local-model\n"])
def test_model_names_must_be_plain(name):
    settings = good_settings()
    settings["model_list"][0]["model_name"] = name
    assert has(guard.check_settings(settings, good_env()), "1 to 64 ASCII letters")


def test_model_names_differing_only_in_case_refused():
    settings = good_settings()
    settings["model_list"].append({**settings["model_list"][0], "model_name": "Local-Model"})
    assert has(guard.check_settings(settings, good_env()), "differ only in case")


def test_duplicate_model_names_refused():
    settings = good_settings()
    settings["model_list"].append(settings["model_list"][0])
    assert has(guard.check_settings(settings, good_env()), "its own name")


@pytest.mark.parametrize("models", [[], None])
def test_at_least_one_model(models):
    assert has(guard.check_settings(good_settings(model_list=models), good_env()), "at least one model")


def test_model_names_helper():
    assert guard.model_names(good_settings()) == frozenset({"local-model"})
    assert guard.model_names({"model_list": "x"}) == frozenset()


@pytest.mark.parametrize("name", ["HTTP_PROXY", "https_proxy", "ALL_PROXY", "AIOHTTP_TRUST_ENV", "DISABLE_AIOHTTP_TRANSPORT", "DATABASE_URL"])
def test_routes_through_other_machines_refused(name):
    assert has(guard.check_environment(good_env(**{name: "x"})), name)


@pytest.mark.parametrize("key", ["sk-literal-key", "os.environ/OTHER_KEY", "os.environ/LITELLM_MASTER_KEY", None])
def test_master_key_in_file_refused(key):
    """It must be exactly os.environ/COMPTECH_GW_MASTER_KEY: without the setting, the engine would look for
    a key of its own (LITELLM_MASTER_KEY)."""
    settings = good_settings(general_settings={"master_key": key, "custom_auth": guard.HOOK_PATH})
    assert has(guard.check_settings(settings, good_env()), "master_key")


def test_jwt_switch_refused_because_litellm_gates_it():
    settings = good_settings()
    settings["general_settings"]["enable_jwt_auth"] = True
    assert has(guard.check_settings(settings, good_env()), "enable_jwt_auth")


@pytest.mark.parametrize(
    "name",
    [
        "REDIS_HOST", "REDIS_URL", "DATABASE_HOST", "IAM_TOKEN_DB_AUTH", "AZURE_POSTGRESQL_AUTH",
        "LITELLM_ENABLE_PYROSCOPE", "PYROSCOPE_SERVER_ADDRESS", "USE_DDTRACE", "USE_DDPROFILER", "USE_LITELLM_PROXY",
        "ACTIONS_ID_TOKEN_REQUEST_URL", "OPENAI_API_KEY", "LANGSMITH_API_KEY", "SERVER_ROOT_PATHS", "KUBERNETES_ANYTHING_ELSE",
    ],
)
def test_environment_outside_the_allow_list_refused(name):
    assert has(guard.check_environment(good_env(**{name: "x"})), name)


@pytest.mark.parametrize("name", ["HOSTNAME", "TZ", "LC_CTYPE", "TERM", "COMPTECH_GW_ANYTHING", "KUBERNETES_SERVICE_HOST", "KUBERNETES_PORT_443_TCP_ADDR"])
def test_environment_allow_list(name):
    assert guard.check_environment(good_env(**{name: "x"})) == []


@pytest.mark.parametrize("name", sorted(guard.PINNED_ENV))
def test_pinned_environment_values(name):
    assert guard.check_environment(good_env(**{name: guard.PINNED_ENV[name]})) == []
    assert has(guard.check_environment(good_env(**{name: "/evil:" + guard.PINNED_ENV[name]})), name)


@pytest.mark.parametrize("value", ["os.environ/OTHER", "oidc/google/x", "OIDC/azure/x", " os.environ/X"])
def test_own_environment_values_must_not_be_references(value):
    assert has(guard.check_environment(good_env(COMPTECH_GW_MODEL_API_KEY=value)), "holds a reference")


@pytest.mark.parametrize("value", [GOOD_KEY, "Bearer " + GOOD_KEY, GOOD_KEY + "x"])
def test_model_api_key_must_not_hold_the_master_key(value):
    settings = good_settings()
    settings["model_list"][0]["litellm_params"]["api_key"] = "os.environ/COMPTECH_GW_MODEL_API_KEY"
    problems = guard.check_settings(settings, good_env(COMPTECH_GW_MODEL_API_KEY=value))
    assert has(problems, "master key")


def test_master_key_must_not_be_a_reference():
    assert has(guard.check_environment(good_env(COMPTECH_GW_MASTER_KEY="oidc/google/" + "x" * 40)), "holds a reference")


def test_model_host_names_are_judged_by_what_they_resolve_to():
    settings = good_settings()
    env = good_env(COMPTECH_GW_MODEL_API_BASE="http://ws:8000/v1")
    assert has(guard.check_settings(settings, env, lambda host: ["64.70.19.33"]), "resolves to addresses outside")
    assert has(guard.check_settings(settings, env, lambda host: []), "does not resolve")
    assert has(guard.check_settings(settings, env, lambda host: ["10.0.0.5", "8.8.8.8"]), "8.8.8.8")
    assert guard.check_settings(settings, env, lambda host: ["10.0.0.5"]) == []


def test_address_literals_are_not_resolved():
    settings = good_settings()
    env = good_env(COMPTECH_GW_MODEL_API_BASE="http://10.0.0.5:8000/v1")

    def never(host):
        raise AssertionError("should not resolve an address literal")

    assert guard.check_settings(settings, env, never) == []


@pytest.mark.parametrize(
    "value",
    [
        "os.environ/oidc/google/x", "os.environ/oidc/github/x", "os.environ/oidc/azure/x",
        "os.environ/LITELLM_MASTER_KEY", "os.environ/OPENAI_API_KEY", "os.environ/comptech_gw_lower",
        "os.environ/COMPTECH_GW_MASTER_KEY",
    ],
)
def test_model_api_key_reference_must_be_our_own_name(value):
    settings = good_settings()
    settings["model_list"][0]["litellm_params"]["api_key"] = value
    assert guard.check_settings(settings, good_env()) != []


def test_environment_references_anywhere_must_be_our_own_names():
    settings = good_settings()
    settings["model_list"][0]["litellm_params"]["api_base"] = "os.environ/oidc/google/x"
    assert has(guard.check_settings(settings, good_env()), "os.environ/oidc/google/x")


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("timeout", "os.environ/oidc/x"), ("timeout", "30"), ("timeout", True), ("stream_timeout", -1),
        ("timeout", float("inf")), ("timeout", float("nan")), ("max_retries", 2),
        ("timeout", 3601), ("timeout", 10**400), ("stream_timeout", -10**400),
    ],
)
def test_timing_settings_must_be_numbers(key, value):
    settings = good_settings()
    settings["model_list"][0]["litellm_params"][key] = value
    assert guard.check_settings(settings, good_env()) != []


def test_timing_settings_accepted():
    settings = good_settings()
    settings["model_list"][0]["litellm_params"].update({"timeout": 30, "stream_timeout": 60.5})
    assert guard.check_settings(settings, good_env()) == []


@pytest.mark.parametrize("telemetry", [True, None])
def test_telemetry_must_be_false(telemetry):
    settings = good_settings(litellm_settings={"telemetry": telemetry})
    assert has(guard.check_settings(settings, good_env()), "telemetry")


def test_settings_must_be_mapping():
    assert guard.check_settings(["x"], good_env()) != []


@pytest.mark.parametrize("env_value", [None, "", "   "])
def test_model_address_from_environment_must_be_set(env_value):
    problems = guard.check_settings(good_settings(), good_env(COMPTECH_GW_MODEL_API_BASE=env_value))
    assert has(problems, "'local-model' has no address")


@pytest.mark.parametrize("api_base", [None, "", "model-server:8000", 42])
def test_model_address_must_be_a_url(api_base):
    settings = good_settings()
    settings["model_list"][0]["litellm_params"]["api_base"] = api_base
    assert guard.check_settings(settings, good_env()) != []


def test_literal_model_address_accepted():
    settings = good_settings()
    settings["model_list"][0]["litellm_params"]["api_base"] = "http://10.0.0.5:8000/v1"
    assert guard.check_settings(settings, good_env(COMPTECH_GW_MODEL_API_BASE=None)) == []


# ----- enterprise and .env files -----
@pytest.mark.parametrize("name", ["litellm_enterprise", "enterprise"])
def test_enterprise_module_refused(name):
    problems = guard.check_enterprise_absent(find_spec=lambda n: object() if n == name else None)
    assert has(problems, name)


def test_enterprise_link_refused(tmp_path: Path):
    (tmp_path / "proxy").mkdir()
    (tmp_path / "proxy" / "enterprise").symlink_to("../../does-not-exist")  # a dangling link counts too
    problems = guard.check_enterprise_absent(find_spec=lambda n: None, litellm_dir=tmp_path)
    assert has(problems, "link to the enterprise folder (proxy/enterprise)")


def test_no_enterprise_passes(tmp_path: Path):
    (tmp_path / "proxy").mkdir()
    assert guard.check_enterprise_absent(find_spec=lambda n: None, litellm_dir=tmp_path) == []


def test_dotenv_above_litellm_refused(tmp_path: Path):
    litellm_dir = tmp_path / "app" / "litellm"
    litellm_dir.mkdir(parents=True)
    (tmp_path / "app" / ".env").write_text("LITELLM_LICENSE=\n")
    elsewhere = tmp_path / "work"
    elsewhere.mkdir()
    assert has(guard.check_no_dotenv(litellm_dir, elsewhere), str(tmp_path / "app" / ".env"))


def test_dotenv_in_working_folder_refused(tmp_path: Path):
    (tmp_path / ".env").write_text("X=1\n")
    assert has(guard.check_no_dotenv(None, tmp_path), ".env")


def test_no_dotenv_passes(tmp_path: Path):
    litellm_dir = tmp_path / "app" / "litellm"
    litellm_dir.mkdir(parents=True)
    assert guard.check_no_dotenv(litellm_dir, tmp_path / "app") == []


# ----- enforce -----
def test_enforce_stops_with_plain_message(tmp_path: Path, capsys):
    config = tmp_path / "config.yaml"
    config.write_text("general_settings:\n  litellm_license: x\nlitellm_settings:\n  telemetry: false\n")
    with pytest.raises(SystemExit) as stop:
        guard.enforce(good_env(CONFIG_FILE_PATH=str(config), LITELLM_LICENSE=""))
    assert stop.value.code == 2
    err = capsys.readouterr().err
    assert err.startswith("Comptech AI Gateway will not start:")
    assert "LITELLM_LICENSE is set" in err
    assert "litellm_license" in err


def test_enforce_reports_unreadable_settings(tmp_path: Path, capsys):
    with pytest.raises(SystemExit):
        guard.enforce(good_env(CONFIG_FILE_PATH=str(tmp_path / "missing.yaml")))
    assert "cannot be read" in capsys.readouterr().err


def test_enforce_passes_with_shipped_settings(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(guard, "_litellm_dir", lambda: None)
    monkeypatch.setattr(guard, "resolve_host", lambda host: ["10.0.0.5"])
    monkeypatch.setattr(guard.importlib.util, "find_spec", lambda name: None)
    monkeypatch.chdir(tmp_path)
    signin_file = write_signin(tmp_path / "signin", [issuer_entry("platform-a", "https://idp.svc/r", str(tmp_path / "signin" / "a.json"))],
                               {"a.json": jwks(public_jwk(rsa_key("a"), "k"))}, models=models_section("model-server:8000"))
    real_isdir, real_access = guard.os.path.isdir, guard.os.access
    monkeypatch.setattr(guard.os.path, "isdir", lambda p: p == "/records" or real_isdir(p))
    monkeypatch.setattr(guard.os, "access", lambda p, mode: p == "/records" or real_access(p, mode))
    monkeypatch.setattr(guard, "_separate_volume", lambda folder: True)
    guard.enforce(good_env(CONFIG_FILE_PATH=str(SHIPPED), COMPTECH_GW_MODEL_API_KEY="none", COMPTECH_GW_SIGNIN_FILE=str(signin_file),
                           COMPTECH_GW_RECORD_KEY_PLATFORM_A="r" * 40))


def test_hook_path_matches_the_hook():
    from gateway.comptech import signin_hook

    assert guard.HOOK_PATH == signin_hook.HOOK_PATH


@pytest.mark.parametrize("value", [None, "other.module.fn", "gateway.comptech.signin_hook.other"])
def test_custom_auth_must_be_our_hook(value):
    settings = good_settings()
    if value is None:
        settings["general_settings"].pop("custom_auth")
    else:
        settings["general_settings"]["custom_auth"] = value
    assert has(guard.check_settings(settings, good_env()), "custom_auth must be exactly")


def test_signin_file_required():
    assert has(guard.check_environment(good_env(COMPTECH_GW_SIGNIN_FILE=None)), "COMPTECH_GW_SIGNIN_FILE")


def test_hook_shadow_file_refused(tmp_path: Path):
    config = tmp_path / "config.yaml"
    assert guard.check_hook_not_shadowed(str(config)) == []
    shadow = tmp_path / "gateway" / "comptech" / "signin_hook.py"
    shadow.parent.mkdir(parents=True)
    shadow.write_text("x = 1\n")
    assert has(guard.check_hook_not_shadowed(str(config)), "in place of the gateway's own sign-in hook")


def test_signin_file_checks(tmp_path: Path):
    good = write_signin(tmp_path / "good", [issuer_entry("platform-a", "https://idp.svc/r", str(tmp_path / "good" / "a.json"))],
                        {"a.json": jwks(public_jwk(rsa_key("a"), "k"))})
    assert guard.check_signin_file(str(good)) == []
    missing = write_signin(tmp_path / "missing", [issuer_entry("platform-a", "https://idp.svc/r", str(tmp_path / "nowhere.json"))], {})
    assert has(guard.check_signin_file(str(missing)), "cannot be found")
    private = public_jwk(rsa_key("a"), "k") | {"d": "secret"}
    bad = write_signin(tmp_path / "bad", [issuer_entry("platform-a", "https://idp.svc/r", str(tmp_path / "bad" / "a.json"))],
                       {"a.json": jwks(private)})
    assert has(guard.check_signin_file(str(bad)), "private")
    assert has(guard.check_signin_file(str(tmp_path / "none.yaml")), "cannot be read")


def test_signin_key_address_judged_like_model_addresses(tmp_path: Path):
    entry = issuer_entry("platform-a", "https://idp.svc/r", "x")
    entry.pop("jwks_file")
    entry["jwks_url"] = "https://ws/jwks"
    path = write_signin(tmp_path, [entry], {})
    assert has(guard.check_signin_file(str(path), lambda host: ["64.70.19.33"]), "not on the local network")
    entry["jwks_url"] = "https://keys.example.com/jwks"
    path = write_signin(tmp_path, [entry], {})
    assert has(guard.check_signin_file(str(path)), "not on the local network")


@pytest.mark.parametrize("value", ["0", "3601", "x", "1.5", "", "\u00b2", "\u0661"])
def test_early_fetch_setting_bounds(value):
    assert has(guard.check_environment(good_env(COMPTECH_GW_SIGNIN_EARLY_FETCH_SECONDS=value)), "COMPTECH_GW_SIGNIN_EARLY_FETCH_SECONDS")


def test_early_fetch_setting_accepted():
    assert guard.check_environment(good_env(COMPTECH_GW_SIGNIN_EARLY_FETCH_SECONDS="1")) == []


def test_ca_file_must_hold_a_certificate(tmp_path: Path):
    bad_ca = tmp_path / "ca.pem"
    bad_ca.write_text("not a certificate")
    entry = issuer_entry("platform-a", "https://idp.svc/r", "x")
    entry.pop("jwks_file")
    entry.update(jwks_url="https://idp.svc/jwks", jwks_ca_file=str(bad_ca))
    path = write_signin(tmp_path / "s", [entry], {})
    assert has(guard.check_signin_file(str(path), lambda host: ["10.0.0.5"]), "no usable certificate")


def test_settings_file_beside_the_real_hook_gets_the_right_advice():
    real_dir = Path(guard.__file__).resolve().parents[2]  # the folder holding gateway/
    assert has(guard.check_hook_not_shadowed(str(real_dir / "config.yaml")), "Move the settings file")


def test_record_values_must_differ_between_platforms(tmp_path: Path):
    a = issuer_entry("platform-a", "https://idp-a.svc/r", str(tmp_path / "a.json"))
    b = issuer_entry("platform-b", "https://idp-b.svc/r", str(tmp_path / "a.json"))
    a["record"] = {"url": "https://records.svc/v1/entries", "token_env": "COMPTECH_GW_TOKEN_A", "key_env": "COMPTECH_GW_KEY_A", "key_id": "k1"}
    b["record"] = {"url": "https://RECORDS.svc/v1/entries/", "token_env": "COMPTECH_GW_TOKEN_B", "key_env": "COMPTECH_GW_KEY_B", "key_id": "k1"}
    env = {"COMPTECH_GW_TOKEN_A": "t" * 20, "COMPTECH_GW_TOKEN_B": "t" * 20, "COMPTECH_GW_KEY_A": "k" * 40, "COMPTECH_GW_KEY_B": "k" * 40}
    problems = guard._record_values_differ([a, b], env)
    assert {p.split("share a record ")[1].split(":")[0] for p in problems} == {"url", "key", "token"}


def test_records_need_a_mounted_volume(monkeypatch):
    entry = issuer_entry("platform-a", "https://idp.svc/r", "x")
    monkeypatch.setattr(guard.os.path, "isdir", lambda p: True)
    monkeypatch.setattr(guard.os, "access", lambda p, mode: True)
    monkeypatch.setattr(guard, "_separate_volume", lambda folder: False)
    env = {"COMPTECH_GW_RECORD_KEY_PLATFORM_A": "r" * 40}
    assert has(guard._record_environment_problems(entry, env), "no volume is mounted")


# ----- step 6: where the gateway may connect, and no forwarding -----
def test_outgoing_endpoints_from_both_files():
    settings = {"model_list": [
        {"model_name": "local-model", "litellm_params": {"api_base": "os.environ/COMPTECH_GW_MODEL_API_BASE"}},
        {"model_name": "other", "litellm_params": {"api_base": "https://Relay.svc/v1"}},
    ]}
    rules = {"issuers": [
        {"jwks_url": "https://keycloak:8443/realms/a/certs", "record": {"url": "http://keeper.svc/records"}},
        {"jwks_file": "/signin/b.json", "record": {"file": "/records/b.jsonl"}},
    ], "models": {}}
    endpoints = guard.outgoing_endpoints(settings, rules, {"COMPTECH_GW_MODEL_API_BASE": "http://10.248.1.20:8000/v1"})
    assert endpoints == {("10.248.1.20", 8000), ("relay.svc", 443), ("keycloak", 8443), ("keeper.svc", 80)}


def test_outgoing_endpoints_ignore_odd_values():
    assert guard.outgoing_endpoints({"model_list": [{"litellm_params": {"api_base": 5}}, "x"]}, {"issuers": ["x", {"record": "x"}]}, {}) == set()


TWO = ["eth0", "eth1"]


def test_forwarding_must_be_off():
    values = {"/proc/sys/net/ipv4/ip_forward": "0\n", "/proc/sys/net/ipv6/conf/all/forwarding": "0\n"}
    assert guard.forwarding_problems(values.__getitem__, TWO) == []
    problems = guard.forwarding_problems({**values, "/proc/sys/net/ipv4/ip_forward": "1\n"}.__getitem__, TWO)
    assert problems == ["Traffic forwarding must be off inside the gateway (/proc/sys/net/ipv4/ip_forward is '1'): "
                        "start it with --sysctl net.ipv4.ip_forward=0."]


def test_forwarding_unreadable_is_a_problem_but_no_ipv6_is_not():
    def read(path):
        if "ipv6" in path:
            raise FileNotFoundError(path)
        raise PermissionError(path)

    assert guard.forwarding_problems(read, TWO) == [
        "Traffic forwarding must be off inside the gateway (/proc/sys/net/ipv4/ip_forward is 'unreadable'): "
        "start it with --sysctl net.ipv4.ip_forward=0."]


def test_forwarding_does_not_matter_on_one_network():
    """Kubernetes and OpenShift treat net.ipv4.ip_forward as an unsafe setting; with one network there is nothing
    to pass traffic to."""
    on = {"/proc/sys/net/ipv4/ip_forward": "1\n", "/proc/sys/net/ipv6/conf/all/forwarding": "1\n"}.__getitem__
    assert guard.forwarding_problems(on, ["eth0"]) == []
    assert guard.forwarding_problems(on, []) == []
    assert len(guard.forwarding_problems(on, ["eth0", "eth1"])) == 2


def test_network_interfaces_leave_out_loopback(monkeypatch):
    monkeypatch.setattr(guard.os, "listdir", lambda path: ["lo", "eth1", "eth0"])
    assert guard.network_interfaces() == ["eth0", "eth1"]

    def fail(path):
        raise OSError(path)

    monkeypatch.setattr(guard.os, "listdir", fail)
    assert guard.network_interfaces() is None
    on = {"/proc/sys/net/ipv4/ip_forward": "1\n", "/proc/sys/net/ipv6/conf/all/forwarding": "0\n"}.__getitem__
    assert len(guard.forwarding_problems(on)) == 1  # cannot tell how many networks: forwarding must be off


# ----- the engine's settings, set inside the gateway (plan-no-litellm-name.md) -----
def test_engine_settings_are_set_inside_and_the_outside_copy_is_kept():
    from gateway.comptech import engine_settings

    env = {"PATH": "/x", "LITELLM_OFFLINE_MODE": "true"}
    engine_settings._outside = None
    try:
        outside = engine_settings.apply(env)
        assert dict(outside) == {"PATH": "/x", "LITELLM_OFFLINE_MODE": "true"}
        assert all(env[name] == value for name, value in engine_settings.SETTINGS.items())
        assert env["LITELLM_USER_AGENT"] == "comptech-ai-gateway/1"
        env["NEW"] = "1"
        assert engine_settings.apply(env) is outside  # only the first copy counts
    finally:
        engine_settings._outside = None


@pytest.mark.parametrize("name", ["LITELLM_OFFLINE_MODE", "LITELLM_LOG", "litellm_anything", "X_LITELLM_Y", "LITELLM_USER_AGENT"])
def test_engine_settings_given_from_outside_are_refused(name):
    """Even with the right value: the engine's settings are the gateway's to set. The sentence names the setting."""
    from gateway.comptech import engine_settings

    problems = engine_settings.outside_problems({name: "true", "PATH": "/x"})
    assert len(problems) == 1 and problems[0].startswith(f"{name} is set from outside the gateway")
    assert engine_settings.outside_problems({"PATH": "/x", "COMPTECH_GW_MASTER_KEY": "k"}) == []


def test_enforce_judges_the_outside_copy(capsys):
    outside = {"LITELLM_OFFLINE_MODE": "true"}
    with pytest.raises(SystemExit):
        guard.enforce(good_env(CONFIG_FILE_PATH="/nowhere/config.yaml"), outside=outside)
    assert "LITELLM_OFFLINE_MODE is set from outside the gateway" in capsys.readouterr().err


def test_only_general_settings_may_read_the_master_key():
    settings = good_settings()
    settings["model_list"][0]["litellm_params"]["api_key"] = "os.environ/COMPTECH_GW_MASTER_KEY"
    assert has(guard.check_settings(settings, good_env()), "Only general_settings.master_key may read COMPTECH_GW_MASTER_KEY")


def test_guard_sentences_never_name_the_engine():
    """Our own refusals call it "the engine". The only names allowed are settings an operator must remove
    (LITELLM_..., in capitals)."""
    import ast
    import re

    from gateway.comptech import checks

    texts = []
    for module in (guard, checks):
        for node in ast.walk(ast.parse(Path(module.__file__).read_text())):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "append"
                    and getattr(node.func.value, "id", None) == "problems"):
                texts += [c.value for c in ast.walk(node) if isinstance(c, ast.Constant) and isinstance(c.value, str)]
    assert len(texts) > 60
    for text in texts:
        assert "litellm" not in re.sub(r"LITELLM_[A-Z_]+", "", text).lower(), text


# ----- Fable's verification review, finding 2 -----
def test_enforce_stops_when_the_outside_copy_was_never_kept(monkeypatch, capsys):
    """In the live process (no arguments), engine_settings.apply() must have kept the environment as it came
    from outside; without it the outside check would be skipped, so the gateway stops instead."""
    from gateway.comptech import engine_settings

    monkeypatch.setattr(engine_settings, "_outside", None)
    with pytest.raises(SystemExit) as stopped:
        guard.enforce()
    assert stopped.value.code == 2
    assert "engine_settings.apply() must run first" in capsys.readouterr().err


def test_enforce_judges_the_outside_copy_when_it_was_kept(monkeypatch, capsys):
    from gateway.comptech import engine_settings

    monkeypatch.setattr(engine_settings, "_outside", {"LITELLM_OFFLINE_MODE": "true"})
    with pytest.raises(SystemExit):
        guard.enforce()
    err = capsys.readouterr().err
    assert "LITELLM_OFFLINE_MODE" in err and "engine_settings.apply() must run first" not in err
