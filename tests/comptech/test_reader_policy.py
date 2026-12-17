from collections.abc import Mapping, Sequence
from hashlib import sha256
from typing import Final

import pytest

from gateway.comptech import guard, signin
from gateway.comptech.model_rules import ModelRules
from tests.comptech.test_guard import good_env, good_settings
from tests.comptech.tokens import issuer_entry

REVISION: Final = "a" * 40
MODEL: Final = f"reader-synthetic-{REVISION}"
HOST: Final = "10.248.1.20:8443"
DIGEST: Final = sha256(b"synthetic fixture").hexdigest()
RELEASE: Final = {"revision": REVISION, "certificate_sha256": "d" * 64, "certificate_pem": "test-certificate"}
PROFILE: Final = {
    "installation": "north", "product": "digidoc", "feature": "AIX-020", "fixtures": {"original-v1": [DIGEST]}
}
APP: Final = "reader-test"
CALLER: Final = f"north/{APP}"


def reader_issuer(
    *, reader: object = PROFILE, grant: Mapping[str, object] | None = None, label: str = "north",
    overrides: Mapping[str, object] | None = None,
) -> Mapping[str, object]:
    app: Final = {"model_kinds": ["own"], "models": [MODEL], "reader": reader, **(grant or {})}
    issuer: Final = issuer_entry(
        label, f"https://idp-{label}.invalid/issuer", f"/signin/{label}.json", applications=[APP, "other"],
        default_model_kinds=[], models=[MODEL], application_settings={APP: app},
        max_token_lifetime_seconds=300, required_claims={"service_account": True, "typ": "Bearer"},
    )
    return {**issuer, **(overrides or {})}


def reader_rules(
    *, host: str = HOST, release: object = RELEASE, issuer: Mapping[str, object] | None = None
) -> Mapping[str, object]:
    return {
        "models": {MODEL: {"kind": "own", "host": host, "reader": release}},
        "issuers": [issuer if issuer is not None else reader_issuer()],
    }


def reader_settings(host: str = HOST, overrides: Mapping[str, object] | None = None) -> Mapping[str, object]:
    params: Final = {
        "model": f"hosted_vllm/{MODEL}",
        "api_base": f"https://{host}/v1",
        **(overrides or {}),
    }
    settings: Final = good_settings(model_list=[{"model_name": MODEL, "litellm_params": params}])
    return {**settings, "general_settings": {**settings["general_settings"], "disable_model_info_refresh": True}}


def test_only_the_pinned_reader_client_may_query_the_model_server() -> None:
    env: Final = good_env(COMPTECH_GW_MODEL_API_KEY="m" * 40, COMPTECH_GW_RECORD_KEY_NORTH="r" * 40)
    settings: Final = reader_settings()
    assert guard.check_settings(settings, env) == []
    base: Final = good_settings()["general_settings"]
    for changes in ({}, {"disable_model_info_refresh": False}, {"disable_model_info_refresh": 1}):
        unsafe: Final = {**settings, "general_settings": {**base, **changes}}
        assert guard.check_settings(unsafe, env)
    assert guard.check_settings(good_settings(general_settings=settings["general_settings"]), env)


def test_single_release_is_visible_only_to_the_registered_feature() -> None:
    settings: Final = reader_rules()
    assert signin.settings_problems(settings, lambda _: None) == []
    rules: Final = ModelRules(settings)
    assert rules.allowed_for(CALLER) == {MODEL}
    assert rules.model_list("north/other")["data"] == []
    assert rules.check("north/other", MODEL) is not None
    assert rules.reader is not None and rules.reader.revision == REVISION
    assert rules.reader.grants[CALLER].fixtures == {"original-v1": frozenset({DIGEST})}
    assert "north/other" not in rules.reader.grants
    start: Final = rules.start_note("north")
    assert start["reader"]["expected_model_revision"] == REVISION
    assert start["reader"]["certificate_sha256"] == RELEASE["certificate_sha256"]
    assert DIGEST not in str(start) and RELEASE["certificate_pem"] not in str(start)


def test_one_issuer_owns_each_installation_product_pair() -> None:
    def configured(installation: str) -> Mapping[str, object]:
        second: Final = reader_issuer(
            label="south", reader={**PROFILE, "installation": installation, "feature": "other-feature"},
        )
        return {**reader_rules(), "issuers": [reader_issuer(), second]}

    assert signin.settings_problems(configured("north"), lambda _: None)
    assert signin.settings_problems(configured("south"), lambda _: None) == []


def test_each_feature_has_one_application_under_its_issuer() -> None:
    def rules(other_profile: Mapping[str, object]) -> Mapping[str, object]:
        def grant(profile: Mapping[str, object]) -> Mapping[str, object]:
            return {"model_kinds": ["own"], "models": [MODEL], "reader": profile}

        settings: Final = {APP: grant(PROFILE), "other": grant(other_profile)}
        return reader_rules(issuer=reader_issuer(overrides={"application_settings": settings}))

    second: Final = {**PROFILE, "feature": "alternate"}
    assert signin.settings_problems(rules(second), lambda _: None) == []
    for invalid in (PROFILE, {**second, "product": "different"}, {**second, "installation": "different"}):
        assert signin.settings_problems(rules(invalid), lambda _: None)


def test_line_fixtures_must_be_bound_to_a_prepared_version_and_valid_index() -> None:
    def problems(fixture: str) -> Sequence[str]:
        reader: Final = {**PROFILE, "fixtures": {fixture: [DIGEST]}}
        return signin.settings_problems(reader_rules(issuer=reader_issuer(reader=reader)), lambda _: None)

    assert problems("contrast-v1-cw90-line-v1-31") == []
    assert problems("contrast-v1-cw90-line-v1-32")
    assert problems("original-v1-line-v1-0")


@pytest.mark.parametrize("served", [MODEL, MODEL.upper()])
def test_text_alias_cannot_select_a_synthetic_model(served: str) -> None:
    entry: Final = {
        "model_name": "local-model",
        "litellm_params": {"model": f"hosted_vllm/{served}", "api_base": f"https://{HOST}/v1"},
    }
    assert guard.check_settings(good_settings(model_list=[entry]), good_env())


@pytest.mark.parametrize("issuer", [
    {**reader_issuer(), "default_model_kinds": ["own"]},
    {**reader_issuer(), "application_settings": {APP: {"model_kinds": ["own"]}}},
    {**reader_issuer(), "application_settings": {APP: {"model_kinds": ["own"], "models": [MODEL]}}},
    reader_issuer(grant={"keep_text": True}),
    {**reader_issuer(), "required_claims": {}},
    {**reader_issuer(), "required_claims": {"service_account": 1, "typ": "Bearer"}},
    {**reader_issuer(), "max_token_lifetime_seconds": 86400},
    {**reader_issuer(), "record": {
        "file": "/records/test", "key_env": "COMPTECH_GW_FINGERPRINT", "key_id": "one", "on_keeper_failure": "allow"
    }},
    reader_issuer(reader={**PROFILE, "other": True}),
    reader_issuer(reader={**PROFILE, "product": "unsafe text"}),
    reader_issuer(reader={**PROFILE, "fixtures": {}}),
    reader_issuer(reader={**PROFILE, "fixtures": {"unknown": [DIGEST]}}),
    reader_issuer(reader={**PROFILE, "fixtures": {"original-v1": [DIGEST, DIGEST]}}),
    reader_issuer(reader={**PROFILE, "fixtures": {"original-v1": [None]}}),
])
def test_unsafe_profiles_fail_before_serving(issuer: Mapping[str, object]) -> None:
    assert signin.settings_problems(reader_rules(issuer=issuer), lambda _: None)


@pytest.mark.parametrize("release", [
    {}, None, {**RELEASE, "revision": "b" * 40}, {**RELEASE, "certificate_sha256": "?" * 64},
    {**RELEASE, "unreviewed": "x"},
])
def test_release_binding_is_mandatory(release: object) -> None:
    assert signin.settings_problems(reader_rules(release=release), lambda _: None)


@pytest.mark.parametrize("host", ["model-server:8443", "203.0.113.7:8443", "10.2.3.4:0", "10.2.3.4:99999"])
def test_trial_needs_a_private_literal_address(host: str) -> None:
    assert signin.settings_problems(reader_rules(host=host), lambda _: None)


def test_ordinary_model_cannot_be_used_as_a_reader() -> None:
    model: Final = {"local-model": {"kind": "own", "host": HOST}}
    issuer: Final = reader_issuer(overrides={"models": ["local-model"]}, grant={"models": ["local-model"]})
    assert signin.settings_problems({"models": model, "issuers": [issuer]}, lambda _: None)


@pytest.mark.parametrize("overrides", [
    {"api_base": f"http://{HOST}/v1"},
    {"api_base": f"https://{HOST}/another/v1"},
    {"api_base": f"https://{HOST}/v1?query"},
    {"model": "hosted_vllm/other"},
    {"api_key": "os.environ/COMPTECH_GW_RECORD_KEY_NORTH"},
    {"api_key": "os.environ/COMPTECH_GW_MODEL_API_KEY"},
])
def test_wrong_deployment_cannot_inherit_an_approved_host(overrides: Mapping[str, str]) -> None:
    env: Final = good_env(COMPTECH_GW_MODEL_API_KEY="m" * 40, COMPTECH_GW_RECORD_KEY_NORTH="r" * 40)
    assert guard.check_models_match(reader_settings(), reader_rules(), env) == []
    assert guard.check_models_match(reader_settings(overrides=overrides), reader_rules(), env)


def test_model_credential_must_be_distinct_from_gateway_and_record_keys() -> None:
    env: Final = good_env(COMPTECH_GW_RECORD_KEY_NORTH="r" * 40)
    for invalid in ("", "short", env["COMPTECH_GW_MASTER_KEY"], env["COMPTECH_GW_RECORD_KEY_NORTH"], "z" * 32 + "\n"):
        bad_env: Final = {**env, "COMPTECH_GW_MODEL_API_KEY": invalid}
        assert guard.check_models_match(reader_settings(), reader_rules(), bad_env)


def test_revocation_leaves_a_closed_gateway_with_an_empty_model_list() -> None:
    closed: Final = {**reader_issuer(), "application_settings": {APP: {"model_kinds": []}}}
    settings: Final = reader_rules(issuer=closed)
    assert signin.settings_problems(settings, lambda _: None) == []
    rules: Final = ModelRules(settings)
    assert rules.model_list(CALLER)["data"] == []
    assert rules.reader is not None and CALLER not in rules.reader.grants
    assert rules.check(CALLER, MODEL) is not None
