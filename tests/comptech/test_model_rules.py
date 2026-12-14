"""Unit tests for gateway/comptech/model_rules.py (plan-step-5.md points 1, 2, 3, 6, 8)."""

import pytest
import yaml

from gateway.comptech import model_rules, signin
from gateway.comptech.model_rules import ModelRules
from tests.comptech.tokens import issuer_entry, models_section


def local(url: str) -> None:
    return None


MODELS = {
    "local-model": {"kind": "own", "host": "vllm:8000"},
    "second-model": {"kind": "own", "host": "vllm:8000"},
    "relay-model": {"kind": "hosted", "host": "relay.models.svc:8000"},
    "b-model": {"kind": "own", "host": "vllm-b:8000"},
}


def two_platforms(a_changes: dict | None = None, b_changes: dict | None = None, models: dict | None = None) -> dict:
    a = issuer_entry("platform-a", "https://idp-a.svc/r", "/x.json", applications=["report-writer", "sql-helper"],
                     models=["local-model", "second-model", "relay-model"])
    b = issuer_entry("platform-b", "https://idp-b.svc/r", "/y.json", applications=["report-writer"], models=["b-model"])
    b["record"] = {**b["record"], "file": "/records/b.jsonl"}
    a.update(a_changes or {})
    b.update(b_changes or {})
    return {"issuers": [a, b], "models": models if models is not None else dict(MODELS)}


def problems_of(settings: dict) -> list[str]:
    return signin.settings_problems(settings, local)


def has(problems: list[str], text: str) -> bool:
    return any(text in p for p in problems)


def test_good_rules_pass():
    assert problems_of(two_platforms()) == []


# ----- the strict loader -----
@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("models:\n  relay-model: {kind: hosted}\n  relay-model: {kind: own}\n", "'relay-model' appears twice"),
        ("application_settings:\n  report-writer: {keep_text: true}\n  report-writer: {model_kinds: []}\n", "appears twice"),
        ("models:\n  1.5: {kind: own}\n", "a key must be text"),
        ("models:\n  on: {kind: own}\n", "a key must be text"),
        ("a: &x {kind: own}\nb:\n  <<: *x\n  kind: own\n", "aliases (*name) are not accepted"),
        ("model_list: &a [*a]\n", "aliases (*name) are not accepted"),
        ("a: &x {kind: own}\nb: *x\n", "aliases (*name) are not accepted"),
    ],
)
def test_strict_loader_refuses_repeated_and_non_text_keys(text, message):
    with pytest.raises(yaml.YAMLError) as e:
        model_rules.loads_strict(text)
    assert message in model_rules.yaml_problem(e.value)


def test_strict_loader_reads_plain_files():
    assert model_rules.loads_strict("models:\n  local-model: {kind: own, host: 'vllm:8000'}\nlist: [own]\n") == {
        "models": {"local-model": {"kind": "own", "host": "vllm:8000"}}, "list": ["own"]}


def test_the_rules_file_and_the_settings_file_are_read_strictly(tmp_path):
    from gateway.comptech import guard

    path = tmp_path / "f.yaml"
    path.write_text("model_list: []\nmodel_list: []\n")
    with pytest.raises(yaml.YAMLError):
        signin.load_settings_file(str(path))
    settings, problems = guard.load_settings(str(path))
    assert settings is None and "appears twice" in problems[0]


# ----- the models section -----
@pytest.mark.parametrize(
    ("models", "text"),
    [
        ("local-model", "needs a models section"),
        ({}, "needs a models section"),
        ({**MODELS, "local-model": {"host": "vllm:8000"}}, "exactly kind and host"),
        ({**MODELS, "local-model": {"kind": "own"}}, "exactly kind and host"),
        ({**MODELS, "local-model": {"kind": "own", "host": "vllm", "extra": 1}}, "exactly kind and host"),
        ({**MODELS, "local-model": {"kind": "remote", "host": "vllm:8000"}}, "kind must be own or hosted"),
        ({**MODELS, "local-model": {"kind": ["own"], "host": "vllm:8000"}}, "kind must be own or hosted"),
        ({**MODELS, "local-model": {"kind": "own", "host": "VLLM:8000"}}, "such as vllm:8000"),
        ({**MODELS, "local-model": {"kind": "own", "host": "http://vllm:8000"}}, "such as vllm:8000"),
        ({**MODELS, "local-model": {"kind": "own", "host": "vllm"}}, "such as vllm:8000"),
        ({**MODELS, "local-model": {"kind": "own", "host": "fd00::5:8000"}}, "such as vllm:8000"),
        ({**MODELS, "local-model": {"kind": "own", "host": "relay.models.svc:9000"}}, "carries both own and hosted"),
        ({**MODELS, "local-model": {"kind": "own", "host": "relay.models.svc:8000"}}, "carries both own and hosted"),
        ({**MODELS, "Local-Model": {"kind": "own", "host": "vllm:8000"}}, "differ only in case"),
        ({**MODELS, "*": {"kind": "own", "host": "vllm:8000"}}, "1 to 64 ASCII"),
        ({**MODELS, "local model": {"kind": "own", "host": "vllm:8000"}}, "1 to 64 ASCII"),
        ({**MODELS, "modèle": {"kind": "own", "host": "vllm:8000"}}, "1 to 64 ASCII"),
    ],
)
def test_models_section_rules(models, text):
    assert has(problems_of(two_platforms(models=models)), text), problems_of(two_platforms(models=models))


def test_the_rules_file_needs_both_sections():
    settings = two_platforms()
    del settings["models"]
    assert problems_of(settings) == ["The rules file must hold exactly two sections, issuers and models."]


# ----- each platform's rules -----
@pytest.mark.parametrize(
    ("changes", "text"),
    [
        ({"models": None}, "must list this platform's approved models"),
        ({"models": []}, "must list this platform's approved models"),
        ({"models": "local-model"}, "must list this platform's approved models"),
        ({"models": ["local-model", "local-model"]}, "must list this platform's approved models"),
        ({"models": ["nowhere-model"]}, "not in the rules file's models section"),
        ({"default_model_kinds": None}, "default_model_kinds must list kinds"),
        ({"default_model_kinds": "own"}, "default_model_kinds must list kinds"),
        ({"default_model_kinds": ["own", "own"]}, "default_model_kinds must list kinds"),
        ({"default_model_kinds": ["remote"]}, "default_model_kinds must list kinds"),
        ({"default_model_kinds": ["own", "hosted"]}, "never a default"),
        ({"application_settings": {"report-writer": {"model_kinds": "own"}}}, "model_kinds must list kinds"),
        ({"application_settings": {"report-writer": {"model_kinds": ["own", "hosted"]}}}, "Hosted models stay switched off"),
        ({"application_settings": {"report-writer": {"model_kinds": ["hosted"]}}}, "Hosted models stay switched off"),
        ({"application_settings": {"report-writer": {"models": []}}}, "at least one model"),
        ({"application_settings": {"report-writer": {"models": "local-model"}}}, "at least one model"),
        ({"application_settings": {"report-writer": {"models": ["b-model"]}}}, "not on this platform's models"),
        ({"application_settings": {"report-writer": {"models": ["relay-model"]}}}, "whose kind is not one"),
        ({"application_settings": {"report-writer": {"model_kinds": [], "models": ["local-model"]}}}, "whose kind is not one"),
        ({"application_settings": {"report-writer": {"surprise": 1}}}, "may give only"),
        ({"application_settings": {"report-writer": {}}}, "may give only"),
        ({"application_settings": {"report-writer": {"keep_text": "yes"}}}, "keep_text"),
        ({"application_settings": {"nobody": {"model_kinds": []}}}, "not a registered application"),
    ],
)
def test_platform_rules(changes, text):
    problems = problems_of(two_platforms(changes))
    assert has(problems, text), problems


@pytest.mark.parametrize("missing", ["models", "default_model_kinds"])
def test_platform_rules_are_required(missing):
    settings = two_platforms()
    del settings["issuers"][0][missing]
    assert problems_of(settings)


def test_hosted_stays_off_whatever_else_is_set(monkeypatch):
    # No environment setting or other key turns hosted on in this step: the check reads only the rules file.
    for name in ("COMPTECH_GW_ALLOW_HOSTED", "COMPTECH_GW_HOSTED_DECISION"):
        monkeypatch.setenv(name, "true")
    settings = two_platforms({"application_settings": {"report-writer": {"model_kinds": ["own", "hosted"]}}})
    assert has(problems_of(settings), "Hosted models stay switched off")
    settings = two_platforms({"application_settings": {"report-writer": {"model_kinds": ["own", "hosted"],
                                                                         "hosted_decision": "D-1"}}})
    assert problems_of(settings)


def test_a_declared_hosted_model_no_application_may_use_is_accepted():
    assert problems_of(two_platforms()) == []  # relay-model is hosted and on platform-a's list


def test_valid_application_rules_pass():
    settings = two_platforms({"application_settings": {
        "report-writer": {"keep_text": True, "model_kinds": ["own"], "models": ["local-model"]},
        "sql-helper": {"model_kinds": []},
    }})
    assert problems_of(settings) == []


# ----- against config.yaml -----
def test_config_cross_check():
    models = {"local-model": {"kind": "own", "host": "vllm:8000"}, "relay-model": {"kind": "hosted", "host": "relay.svc:8000"}}
    assert model_rules.config_problems(models, {"local-model": "vllm:8000", "relay-model": "relay.svc:8000"}) == []
    problems = model_rules.config_problems(models, {"local-model": "relay.svc:8000", "extra-model": "vllm:8000"})
    assert has(problems, "'extra-model' in the settings file has no kind")
    assert has(problems, "names 'relay-model', which is not in the settings file")
    assert has(problems, "The model 'local-model' has an address whose host and port are not the ones the rules file gives")
    # The same host on another port is another address: a re-pointed model is caught.
    assert model_rules.config_problems(models, {"local-model": "vllm:9000", "relay-model": "relay.svc:8000"})


def test_host_of():
    assert model_rules.host_of("http://VLLM.svc.:8000/v1") == "vllm.svc:8000"
    assert model_rules.host_of("http://10.0.0.5:8000/v1") == "10.0.0.5:8000"
    assert model_rules.host_of("https://vllm/v1") == "vllm:443" and model_rules.host_of("http://vllm/v1") == "vllm:80"
    assert model_rules.host_of("http://[FD00::5]:8000/v1") == "[fd00::5]:8000"
    assert model_rules.HOST.fullmatch(model_rules.host_of("http://[FD00::5]:8000/v1"))
    for bad in ("", "http://[bad", "vllm:8000", None, 5):
        assert model_rules.host_of(bad) == ""


def test_guard_cross_checks_names_and_hosts(monkeypatch, tmp_path):
    from gateway.comptech import guard

    settings = {"model_list": [{"model_name": "local-model", "litellm_params": {
        "model": "hosted_vllm/local-model", "api_base": "os.environ/COMPTECH_GW_MODEL_API_BASE"}}]}
    rules = {"models": models_section("vllm:8000")}
    env = {"COMPTECH_GW_MODEL_API_BASE": "http://vllm:8000/v1"}
    assert guard.check_models_match(settings, rules, env) == []
    env = {"COMPTECH_GW_MODEL_API_BASE": "http://relay.svc:8000/v1"}  # re-pointed in the environment only
    assert has(guard.check_models_match(settings, rules, env), "Change both together")


# ----- the rules at run time -----
def built(a_changes: dict | None = None) -> ModelRules:
    settings = two_platforms(a_changes)
    assert problems_of(settings) == []
    return ModelRules(settings, created=1)


def test_allowed_sets():
    rules = built({"application_settings": {"sql-helper": {"models": ["second-model"]}}})
    assert rules.allowed_for("platform-a/report-writer") == {"local-model", "second-model"}  # not the hosted one
    assert rules.allowed_for("platform-a/sql-helper") == {"second-model"}
    assert rules.allowed_for("platform-b/report-writer") == {"b-model"}
    assert rules.allowed_for("platform-c/nobody") == frozenset()
    assert isinstance(rules.allowed_for("platform-a/report-writer"), frozenset)


def test_check_reasons():
    rules = built({"application_settings": {"sql-helper": {"models": ["second-model"]}}})
    caller = "platform-a/sql-helper"
    assert rules.check(caller, "second-model") is None
    r = rules.check(caller, "relay-model")
    assert (r.reason, r.model, r.model_kind) == ("model_kind_not_allowed", "relay-model", "hosted")
    assert "relay-model" in r.message and "hosted" in r.message and "second-model" not in r.message
    r = rules.check(caller, "local-model")
    assert (r.reason, r.model, r.model_kind) == ("model_not_approved", "local-model", "own")
    for name in ("b-model", "made-up", "LOCAL-MODEL", None, 5):
        r = rules.check(caller, name)
        assert (r.reason, r.model, r.model_kind, r.message) == ("model_not_approved", None, None, model_rules.NOT_APPROVED)


def test_an_application_feeding_no_model():
    rules = built({"application_settings": {"report-writer": {"model_kinds": []}}})
    assert rules.nothing_allowed("platform-a/report-writer").reason == "no_models_allowed"
    assert rules.check("platform-a/report-writer", "local-model").reason == "no_models_allowed"
    assert rules.nothing_allowed("platform-a/sql-helper") is None
    assert rules.model_list("platform-a/report-writer") == {"object": "list", "data": []}


def test_model_list():
    assert built().model_list("platform-a/report-writer") == {"object": "list", "data": [
        {"id": "local-model", "object": "model", "created": 1, "owned_by": "comptech-gateway"},
        {"id": "second-model", "object": "model", "created": 1, "owned_by": "comptech-gateway"},
    ]}


def test_start_notes_hold_only_their_own_platform():
    rules = built({"application_settings": {"sql-helper": {"model_kinds": []}}})
    a = rules.start_note("platform-a")
    assert a == {
        "models": {"local-model": {"kind": "own", "host": "vllm:8000"}, "relay-model": {"kind": "hosted", "host": "relay.models.svc:8000"},
                   "second-model": {"kind": "own", "host": "vllm:8000"}},
        "model_rules": {"default_model_kinds": ["own"], "applications": {
            "report-writer": {"model_kinds": ["own"], "models": ["local-model", "second-model"]},
            "sql-helper": {"model_kinds": [], "models": []},
        }},
    }
    assert "b-model" not in str(a) and "vllm-b" not in str(a)
    b = rules.start_note("platform-b")
    assert list(b["models"]) == ["b-model"] and list(b["model_rules"]["applications"]) == ["report-writer"]
    assert "local-model" not in str(b) and "sql-helper" not in str(b)


def test_rules_are_never_built_with_hosted_kinds_or_unknown_models():
    """A last line behind the guard: rules built from settings that skipped its checks refuse to build."""
    settings = two_platforms({"application_settings": {"report-writer": {"model_kinds": ["own", "hosted"]}}})
    with pytest.raises(ValueError, match="hosted"):
        ModelRules(settings)
    settings = two_platforms({"default_model_kinds": ["hosted"]})
    with pytest.raises(ValueError, match="hosted"):
        ModelRules(settings)
    settings = two_platforms({"application_settings": {"report-writer": {"models": ["b-model"]}}})
    with pytest.raises(ValueError, match="outside its platform"):
        ModelRules(settings)


def test_guard_checks_the_objects_in_use(monkeypatch):
    """main.py checks the very objects it builds from (guard.check_loaded), not another read of the files."""
    from gateway.comptech import guard

    monkeypatch.setattr(guard, "check_settings", lambda settings, environ, resolve=None: [])
    monkeypatch.setattr(guard, "resolve_host", lambda host: ["10.0.0.5"])
    settings = {"model_list": [{"model_name": "local-model", "litellm_params": {
        "model": "hosted_vllm/local-model", "api_base": "http://vllm:8000/v1"}}]}
    good = two_platforms(models=models_section("vllm:8000"))
    for entry in good["issuers"]:
        entry["models"] = ["local-model"]
    env = {"COMPTECH_GW_RECORD_KEY_PLATFORM_A": "a" * 40, "COMPTECH_GW_RECORD_KEY_PLATFORM_B": "b" * 40}
    monkeypatch.setattr(guard, "_record_environment_problems", lambda entry, environ: [])
    monkeypatch.setattr(guard.os.path, "isfile", lambda path: True)
    monkeypatch.setattr(guard.signin, "load_jwks", lambda data: {})
    monkeypatch.setattr("builtins.open", lambda *a, **k: __import__("io").BytesIO(b"{}"))
    assert guard.check_loaded(settings, good, env) == []
    cut = two_platforms({"application_settings": {"report-writer": {"model_kinds": ["own", "hosted"]}}})
    assert has(guard.check_loaded(settings, cut, env), "Hosted models stay switched off")
    moved = {"model_list": [{**settings["model_list"][0], "litellm_params": {
        **settings["model_list"][0]["litellm_params"], "api_base": "http://vllm:9000/v1"}}]}
    assert has(guard.check_loaded(moved, good, env), "Change both together")


@pytest.mark.parametrize(("content", "text"), [(b"\xff\xfe models: x", "not UTF-8 text"), (b"[" * 5000, "nested too deeply")])
def test_unreadable_files_give_a_sentence_not_a_traceback(tmp_path, content, text):
    from gateway.comptech import guard

    path = tmp_path / "f.yaml"
    path.write_bytes(content)
    assert text in guard.load_settings(str(path))[1][0]
    assert text in guard.load_signin_file(str(path))[1][0]
    assert text in guard.check_signin_file(str(path))[0]


def test_collect_problems_cross_checks_the_two_files(monkeypatch, tmp_path):
    from gateway.comptech import guard

    config = tmp_path / "config.yaml"
    config.write_text("model_list: []\n")
    rules = tmp_path / "rules.yaml"
    rules.write_text("x: 1\n")
    monkeypatch.setattr(guard, "check_environment", lambda environ: [])
    monkeypatch.setattr(guard, "check_enterprise_absent", lambda litellm_dir=None: [])
    monkeypatch.setattr(guard, "check_no_dotenv", lambda *a: [])
    monkeypatch.setattr(guard, "_litellm_dir", lambda: None)
    monkeypatch.setattr(guard, "check_settings", lambda *a: [])
    monkeypatch.setattr(guard, "check_signin_data", lambda *a: [])
    seen = []
    monkeypatch.setattr(guard, "check_models_match", lambda settings, rules_data, environ: seen.append((settings, rules_data)) or ["x"])
    problems = guard.collect_problems({"CONFIG_FILE_PATH": str(config), guard.SIGNIN_FILE_ENV: str(rules)})
    assert problems == ["x"] and seen == [({"model_list": []}, {"x": 1})]


@pytest.mark.parametrize("value", ["2026-99-99", "!!int abc-secret", "!!float abc-secret", "!!timestamp abc-secret", "1" * 5000])
def test_values_yaml_cannot_make_give_a_sentence(tmp_path, value):
    from gateway.comptech import guard

    path = tmp_path / "f.yaml"
    path.write_text(f"x: {value}\n")
    for problems in (guard.load_settings(str(path))[1], guard.load_signin_file(str(path))[1]):
        assert problems and "holds a value that cannot be read" in problems[0]
        assert "secret" not in problems[0]


def test_one_spelling_per_address():
    assert model_rules.host_of("http://[FD00:0:0::5]:8000/") == "[fd00::5]:8000"
    assert model_rules.host_of("http://[::ffff:10.0.0.5]:8000/") == "10.0.0.5:8000"
    assert model_rules.host_of("http://vllm:0/") == "vllm:0"
    problems = problems_of(two_platforms(models={**MODELS, "local-model": {"kind": "own", "host": "[fd00:0::5]:8000"}}))
    assert has(problems, "write its host as '[fd00::5]:8000'")
    both = {**MODELS, "local-model": {"kind": "own", "host": "10.0.0.5:8000"},
            "relay-model": {"kind": "hosted", "host": "10.0.0.5:9000"}}
    assert has(problems_of(two_platforms(models=both)), "carries both own and hosted")
