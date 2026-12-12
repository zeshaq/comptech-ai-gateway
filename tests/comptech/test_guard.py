"""Unit tests for gateway/comptech/guard.py (plan point 2). No LiteLLM needed."""

from pathlib import Path

import pytest

from gateway.comptech import guard

GOOD_KEY = "k" * 40


def good_env(**changes: str | None) -> dict[str, str]:
    env = {name: "true" for name in guard.REQUIRED_TRUE_ENV}
    env["LITELLM_MASTER_KEY"] = GOOD_KEY
    env["CONFIG_FILE_PATH"] = "/app/gateway/comptech/config.yaml"
    for name, value in changes.items():
        if value is None:
            env.pop(name, None)
        else:
            env[name] = value
    return env


GOOD_SETTINGS = {
    "model_list": [],
    "general_settings": {"master_key": "os.environ/LITELLM_MASTER_KEY"},
    "litellm_settings": {"telemetry": False},
}


def test_good_environment_passes():
    assert guard.check_environment(good_env()) == []


@pytest.mark.parametrize("value", ["", "abc", "  "])
def test_licence_in_environment_refused_even_empty(value):
    problems = guard.check_environment(good_env(LITELLM_LICENSE=value))
    assert any("LITELLM_LICENSE" in p for p in problems)


@pytest.mark.parametrize("name", ["WORKER_CONFIG", "LITELLM_CONFIG_BUCKET_NAME", "SERVER_ROOT_PATH"])
def test_other_forbidden_environment_refused(name):
    problems = guard.check_environment(good_env(**{name: "x"}))
    assert any(name in p for p in problems)


@pytest.mark.parametrize("name", guard.REQUIRED_TRUE_ENV)
@pytest.mark.parametrize("value", [None, "false", "0", ""])
def test_offline_settings_must_be_true(name, value):
    problems = guard.check_environment(good_env(**{name: value}))
    assert any(name in p for p in problems)


@pytest.mark.parametrize("key", [None, "", "short", "os.environ/" + "x" * 40])
def test_master_key_required_and_strong(key):
    problems = guard.check_environment(good_env(LITELLM_MASTER_KEY=key))
    assert any("LITELLM_MASTER_KEY" in p for p in problems)


def test_config_path_required():
    assert any("CONFIG_FILE_PATH" in p for p in guard.check_environment(good_env(CONFIG_FILE_PATH=None)))


def test_good_settings_pass():
    assert guard.check_settings(GOOD_SETTINGS) == []


def test_licence_in_settings_refused():
    settings = {**GOOD_SETTINGS, "general_settings": {"litellm_license": "x"}}
    assert any("litellm_license" in p for p in guard.check_settings(settings))


def test_environment_section_refused():
    settings = {**GOOD_SETTINGS, "environment_variables": {"LITELLM_LICENSE": ""}}
    assert any("environment_variables" in p for p in guard.check_settings(settings))


def test_include_refused():
    settings = {**GOOD_SETTINGS, "include": ["other.yaml"]}
    assert any("include" in p for p in guard.check_settings(settings))


@pytest.mark.parametrize("key", ["sk-literal-key", "os.environ/OTHER_KEY"])
def test_master_key_in_file_refused(key):
    settings = {**GOOD_SETTINGS, "general_settings": {"master_key": key}}
    assert any("master_key" in p for p in guard.check_settings(settings))


@pytest.mark.parametrize("telemetry", [True, None])
def test_telemetry_must_be_false(telemetry):
    settings = {**GOOD_SETTINGS, "litellm_settings": {"telemetry": telemetry}}
    assert any("telemetry" in p for p in guard.check_settings(settings))


def test_settings_must_be_mapping():
    assert guard.check_settings(["x"]) != []


@pytest.mark.parametrize("name", ["litellm_enterprise", "enterprise"])
def test_enterprise_module_refused(name):
    problems = guard.check_enterprise_absent(find_spec=lambda n: object() if n == name else None)
    assert any(name in p for p in problems)


def test_enterprise_link_refused(tmp_path: Path):
    (tmp_path / "proxy").mkdir()
    (tmp_path / "proxy" / "enterprise").symlink_to("../../does-not-exist")  # a dangling link counts too
    problems = guard.check_enterprise_absent(find_spec=lambda n: None, litellm_dir=tmp_path)
    assert any("litellm/proxy/enterprise" in p for p in problems)


def test_no_enterprise_passes(tmp_path: Path):
    (tmp_path / "proxy").mkdir()
    assert guard.check_enterprise_absent(find_spec=lambda n: None, litellm_dir=tmp_path) == []


def test_enforce_stops_with_plain_message(tmp_path: Path, capsys):
    config = tmp_path / "config.yaml"
    config.write_text("general_settings:\n  litellm_license: x\nlitellm_settings:\n  telemetry: false\n")
    with pytest.raises(SystemExit) as stop:
        guard.enforce(good_env(CONFIG_FILE_PATH=str(config), LITELLM_LICENSE=""))
    assert stop.value.code == 2
    err = capsys.readouterr().err
    assert err.startswith("Comptech AI Gateway will not start:")
    assert "LITELLM_LICENSE is set" in err
    assert "general_settings.litellm_license" in err


def test_enforce_reports_unreadable_settings(tmp_path: Path, capsys):
    with pytest.raises(SystemExit):
        guard.enforce(good_env(CONFIG_FILE_PATH=str(tmp_path / "missing.yaml")))
    assert "cannot be read" in capsys.readouterr().err


def test_enforce_passes_with_shipped_settings(monkeypatch):
    shipped = Path(__file__).resolve().parents[2] / "gateway" / "comptech" / "config.yaml"
    monkeypatch.setattr(guard, "_litellm_dir", lambda: None)
    monkeypatch.setattr(guard.importlib.util, "find_spec", lambda name: None)
    guard.enforce(good_env(CONFIG_FILE_PATH=str(shipped)))


@pytest.mark.parametrize("value", [True, "true", "True", "yes"])
def test_db_unavailable_bypass_refused(value):
    settings = {**GOOD_SETTINGS, "general_settings": {"allow_requests_on_db_unavailable": value}}
    assert any("allow_requests_on_db_unavailable" in p for p in guard.check_settings(settings))
