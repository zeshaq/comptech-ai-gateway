"""Unit tests for gateway/comptech/guard.py (plan point 2). No LiteLLM needed."""

from pathlib import Path

import pytest

from gateway.comptech import guard

GOOD_KEY = "k" * 40
SHIPPED = Path(__file__).resolve().parents[2] / "gateway" / "comptech" / "config.yaml"


def good_env(**changes: str | None) -> dict[str, str]:
    env = {name: "true" for name in guard.REQUIRED_TRUE_ENV}
    env.update(guard.REQUIRED_EXACT_ENV)
    env["LITELLM_MASTER_KEY"] = GOOD_KEY
    env["CONFIG_FILE_PATH"] = "/app/gateway/comptech/config.yaml"
    env["COMPTECH_GW_MODEL_API_BASE"] = "http://model-server:8000/v1"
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
        "general_settings": {"master_key": "os.environ/LITELLM_MASTER_KEY"},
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
    assert has(guard.check_environment(good_env(LITELLM_MASTER_KEY=key)), "LITELLM_MASTER_KEY")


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


@pytest.mark.parametrize("key", sorted(guard.FORBIDDEN_SETTINGS))
def test_forbidden_settings_refused_at_top(key):
    assert has(guard.check_settings(good_settings(**{key: True}), good_env()), key)


@pytest.mark.parametrize("key", sorted(guard.FORBIDDEN_SETTINGS))
def test_forbidden_settings_refused_when_nested(key):
    settings = good_settings()
    settings["general_settings"][key] = "x"
    settings["router_settings"] = {"deep": [{key: ["anything"]}]}
    problems = guard.check_settings(settings, good_env())
    assert sum(key in p for p in problems) == 1


@pytest.mark.parametrize("value", [False, "false", None])
def test_forbidden_settings_switched_off_are_fine(value):
    settings = good_settings()
    settings["general_settings"]["allow_requests_on_db_unavailable"] = value
    assert guard.check_settings(settings, good_env()) == []


@pytest.mark.parametrize("key", ["sk-literal-key", "os.environ/OTHER_KEY"])
def test_master_key_in_file_refused(key):
    settings = good_settings(general_settings={"master_key": key})
    assert has(guard.check_settings(settings, good_env()), "master_key")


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
    assert has(guard.check_settings(settings, good_env()), "has no address")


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
    assert has(problems, "litellm/proxy/enterprise")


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
    monkeypatch.setattr(guard.importlib.util, "find_spec", lambda name: None)
    monkeypatch.chdir(tmp_path)
    guard.enforce(good_env(CONFIG_FILE_PATH=str(SHIPPED), COMPTECH_GW_MODEL_API_KEY="none"))
