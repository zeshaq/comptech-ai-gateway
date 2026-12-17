"""Unit tests for gateway/comptech/signin.py (step 2). The tests act as their own issuers."""

import asyncio
import base64
import json
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Final

import jwt
import pytest

from gateway.comptech import signin
from gateway.comptech.signin import Identity, KeyFetcher, KeyStore, SignIn, SignInError, load_jwks
from tests.comptech.tokens import AUDIENCE, ec_key, issuer_entry, jwks, make_token, models_section, public_jwk, rsa_key, write_signin

ISS_A = "https://idp.platform-a.svc/realms/main"
ISS_B = "https://idp.platform-b.svc/realms/main"
MASTER = "m" * 40


def local(url: str) -> str | None:
    return None


@pytest.fixture()
def gateway(tmp_path):
    """Two issuers with their own keys. platform-a registers report-writer; platform-b registers sql-helper."""
    path = write_signin(
        tmp_path,
        [
            issuer_entry("platform-a", ISS_A, str(tmp_path / "a.json"), applications=["report-writer", "shared-name"]),
            issuer_entry("platform-b", ISS_B, str(tmp_path / "b.json"), applications=["sql-helper", "shared-name"]),
        ],
        {
            "a.json": jwks(public_jwk(rsa_key("a"), "key-1"), public_jwk(ec_key("a"), "key-ec", "ES256")),
            "b.json": jwks(public_jwk(rsa_key("b"), "key-1")),  # the same key id under both issuers
        },
    )
    settings = signin.load_settings_file(str(path))
    assert signin.settings_problems(settings, local) == []
    return SignIn(signin.build_issuers(settings), master_key=MASTER)


def raw_token(header: dict, payload: dict) -> str:
    """A token built by hand, for values PyJWT refuses to encode. Its signature is junk."""
    def b64(obj: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).rstrip(b"=").decode()

    return f"{b64(header)}.{b64(payload)}.c2ln"


def bearer(token: str) -> list[bytes]:
    return [f"Bearer {token}".encode()]


def refused(gateway: SignIn, authorization: list[bytes], status: int = 401) -> str:
    with pytest.raises(SignInError) as e:
        gateway.check(authorization)
    assert e.value.status == status, e.value.message
    return e.value.message


# ----- good tokens -----
def test_good_token_gives_the_identity(gateway):
    assert gateway.check(bearer(make_token(rsa_key("a"), "key-1", ISS_A))) == Identity("platform-a", "report-writer")


def test_ec_key_works(gateway):
    token = make_token(ec_key("a"), "key-ec", ISS_A, alg="ES256")
    assert gateway.check(bearer(token)).application == "report-writer"


@pytest.mark.parametrize("aud", [AUDIENCE, [AUDIENCE, "other"]])
def test_audience_as_text_or_list(gateway, aud):
    gateway.check(bearer(make_token(rsa_key("a"), "key-1", ISS_A, claims={"aud": aud})))


# ----- refusals -----
@pytest.mark.parametrize("authorization", [[], [b"Basic abc"], [b"Bearer "], [b"bearer x.y.z"]])
def test_no_bearer_token(gateway, authorization):
    refused(gateway, authorization)


def test_two_authorization_headers(gateway):
    token = make_token(rsa_key("a"), "key-1", ISS_A)
    assert "exactly one" in refused(gateway, bearer(token) * 2)


def test_master_key_refused_without_confirming_it(gateway):
    with pytest.raises(SignInError) as e:
        gateway.check(bearer(MASTER))
    assert e.value.status == 401
    assert "master key" in e.value.log  # only the gateway's log says why
    # Exactly the answer any unreadable guess gets, so the answer cannot confirm a guess.
    for guess in ("m" * 39, "not-the-key", "x" * 40):
        with pytest.raises(SignInError) as other:
            gateway.check(bearer(guess))
        assert (other.value.status, other.value.message) == (e.value.status, e.value.message)


def test_oversized_token(gateway):
    token = make_token(rsa_key("a"), "key-1", ISS_A, claims={"pad": "x" * 9000})
    assert "8 KB" in refused(gateway, bearer(token))


def test_alg_none(gateway):
    header = base64.urlsafe_b64encode(json.dumps({"alg": "none", "kid": "key-1"}).encode()).rstrip(b"=").decode()
    body = base64.urlsafe_b64encode(json.dumps({"iss": ISS_A, "aud": AUDIENCE, "azp": "report-writer"}).encode()).rstrip(b"=").decode()
    assert "algorithm" in refused(gateway, bearer(f"{header}.{body}."))


def test_hs256_with_the_public_key_as_secret(gateway):
    """The classic confusion: sign with HMAC using the public key's text as the shared secret."""
    from cryptography.hazmat.primitives import serialization

    public_pem = rsa_key("a").public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    payload = {"iss": ISS_A, "aud": AUDIENCE, "azp": "report-writer", "iat": int(time.time()), "exp": int(time.time()) + 60}
    import hmac, hashlib

    def b64(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

    signing_input = b64(json.dumps({"alg": "HS256", "kid": "key-1"}).encode()) + "." + b64(json.dumps(payload).encode())
    signature = b64(hmac.new(public_pem, signing_input.encode(), hashlib.sha256).digest())
    assert "algorithm" in refused(gateway, bearer(f"{signing_input}.{signature}"))


@pytest.mark.parametrize("member", ["jwk", "jku", "x5u", "x5c"])
def test_token_carrying_its_own_key(gateway, member):
    token = make_token(rsa_key("a"), "key-1", ISS_A, headers={member: "x"})
    assert "own key" in refused(gateway, bearer(token))


def test_non_text_kid(gateway):
    token = raw_token({"alg": "RS256", "kid": 5}, {"iss": ISS_A, "aud": AUDIENCE, "azp": "report-writer"})
    refused(gateway, bearer(token))


@pytest.mark.parametrize("iss", ["https://idp.elsewhere/realms/x", 5, None])
def test_unknown_or_odd_issuer(gateway, iss):
    payload = {"aud": AUDIENCE, "azp": "report-writer"}
    if iss is not None:
        payload["iss"] = iss
    refused(gateway, bearer(raw_token({"alg": "RS256", "kid": "key-1"}, payload)))


def test_unknown_key_id(gateway):
    assert "current keys" in refused(gateway, bearer(make_token(rsa_key("a"), "key-unknown", ISS_A)))


def test_bad_signature(gateway):
    token = make_token(rsa_key("other"), "key-1", ISS_A)
    assert "signature" in refused(gateway, bearer(token))


def test_key_algorithm_must_match_token_algorithm(gateway):
    token = make_token(rsa_key("a"), "key-1", ISS_A, alg="PS256")
    assert "does not match its key" in refused(gateway, bearer(token))


@pytest.mark.parametrize("aud", ["someone-else", ["someone-else"], None])
def test_wrong_or_missing_audience(gateway, aud):
    token = make_token(rsa_key("a"), "key-1", ISS_A, claims={} if aud is None else {"aud": aud}, drop=("aud",) if aud is None else ())
    refused(gateway, bearer(token))


def test_expired(gateway):
    token = make_token(rsa_key("a"), "key-1", ISS_A, now=time.time() - 4000)
    assert "expired" in refused(gateway, bearer(token))


def test_not_valid_yet(gateway):
    token = make_token(rsa_key("a"), "key-1", ISS_A, claims={"nbf": int(time.time()) + 600})
    assert "not valid yet" in refused(gateway, bearer(token))


@pytest.mark.parametrize("claim", ["exp", "iat"])
def test_required_times(gateway, claim):
    token = make_token(rsa_key("a"), "key-1", ISS_A, drop=(claim,))
    refused(gateway, bearer(token))


def test_lifetime_too_long(gateway):
    now = int(time.time())
    token = make_token(rsa_key("a"), "key-1", ISS_A, claims={"iat": now, "exp": now + 7200})
    assert "longer than" in refused(gateway, bearer(token))


def test_issued_in_the_future(gateway):
    now = int(time.time())
    token = make_token(rsa_key("a"), "key-1", ISS_A, claims={"iat": now + 600, "exp": now + 900})
    refused(gateway, bearer(token))


@pytest.mark.parametrize("value", [None, 5, ""])
def test_application_claim_missing_or_not_text(gateway, value):
    token = make_token(rsa_key("a"), "key-1", ISS_A, claims={} if value is None else {"azp": value}, drop=("azp",) if value is None else ())
    assert "application claim" in refused(gateway, bearer(token))


def test_unregistered_application(gateway):
    token = make_token(rsa_key("a"), "key-1", ISS_A, app="sql-helper")  # registered only under platform-b
    assert "not registered" in refused(gateway, bearer(token), status=403)


def test_required_claims(tmp_path):
    path = write_signin(
        tmp_path,
        [issuer_entry("platform-a", ISS_A, str(tmp_path / "a.json"), required_claims={"typ": "service", "svc": True})],
        {"a.json": jwks(public_jwk(rsa_key("a"), "key-1"))},
    )
    gw = SignIn(signin.build_issuers(signin.load_settings_file(str(path))), master_key=MASTER)
    gw.check(bearer(make_token(rsa_key("a"), "key-1", ISS_A, claims={"typ": "service", "svc": True})))
    for claims in ({"typ": "person", "svc": True}, {"svc": True}, {"typ": "service", "svc": 1}, {"typ": "service"}):
        assert "required value" in refused(gw, bearer(make_token(rsa_key("a"), "key-1", ISS_A, claims=claims)))


@pytest.mark.parametrize("value", [None, [True], {"x": True}, 1.5])
def test_required_claims_hold_simple_values_only(value):
    entry = issuer_entry("platform-a", ISS_A, "/x.json", required_claims={"role": value})
    assert any("required_claims values" in p for p in signin.settings_problems(rules_of(entry), local))


@pytest.mark.parametrize("case", ["expired", "not valid yet", "wrong audience"])
def test_claim_refusals_after_a_good_signature_name_the_caller(gateway, case):
    now = time.time()  # taken when the test runs, not when the suite is collected
    token_args = {
        "expired": {"now": now - 4000},
        "not valid yet": {"claims": {"nbf": int(now) + 600}},
        "wrong audience": {"claims": {"aud": "someone-else"}},
    }[case]
    with pytest.raises(SignInError) as e:
        gateway.check(bearer(make_token(rsa_key("a"), "key-1", ISS_A, **token_args)))
    assert e.value.identity == Identity("platform-a", "report-writer")


@pytest.mark.parametrize("app", ["report-writer\ncomptech-gateway: refused (403) caller=platform-b/x", "x" * 65, "a b"])
def test_malformed_application_claim_is_refused_and_never_named(gateway, app):
    with pytest.raises(SignInError) as e:
        gateway.check(bearer(make_token(rsa_key("a"), "key-1", ISS_A, app=app)))
    assert e.value.identity is None
    assert "well-formed" in e.value.message


def test_refusals_after_the_signature_name_the_caller(gateway):
    with pytest.raises(SignInError) as e:
        gateway.check(bearer(make_token(rsa_key("a"), "key-1", ISS_A, app="sql-helper")))
    assert e.value.identity == Identity("platform-a", "sql-helper")
    with pytest.raises(SignInError) as e:
        gateway.check(bearer(make_token(rsa_key("other"), "key-1", ISS_A)))
    assert e.value.identity is None  # a bad signature names nobody


def test_garbage_is_a_401_not_a_crash(gateway):
    for value in (b"Bearer not-a-token", b"Bearer a.b.c", b"Bearer \xff\xfe", b"Bearer " + b"." * 50):
        refused(gateway, [value])


# ----- issuers kept apart -----
def test_token_signed_by_one_issuer_claiming_the_other(gateway):
    token = make_token(rsa_key("b"), "key-1", ISS_A)  # platform-b's key, platform-a's name
    assert "signature" in refused(gateway, bearer(token))


def test_same_application_id_under_two_issuers_is_two_identities(gateway):
    a = gateway.check(bearer(make_token(rsa_key("a"), "key-1", ISS_A, app="shared-name")))
    b = gateway.check(bearer(make_token(rsa_key("b"), "key-1", ISS_B, app="shared-name")))
    assert a != b and a.name == "platform-a/shared-name" and b.name == "platform-b/shared-name"


# ----- key sets -----
@pytest.mark.parametrize(
    ("change", "text"),
    [
        (lambda k: k.pop("kid"), "key id"),
        (lambda k: k.pop("alg"), "algorithm"),
        (lambda k: k.update(alg="HS256"), "algorithm"),
        (lambda k: k.update(d="private"), "private"),
        (lambda k: k.update(k="secret"), "private"),
        (lambda k: k.update(use="enc"), "no signing keys"),
        (lambda k: k.update(alg="ES256"), "not an EC key"),
    ],
)
def test_key_rules(change, text):
    key = public_jwk(rsa_key("a"), "key-1")
    change(key)
    with pytest.raises(ValueError) as e:
        load_jwks(jwks(key))
    assert text in str(e.value)


def test_keycloak_shaped_set_keeps_its_signing_key():
    """Keycloak publishes an encryption key (use: enc, alg: RSA-OAEP) beside its signing key."""
    encryption = public_jwk(rsa_key("enc"), "enc-1") | {"use": "enc", "alg": "RSA-OAEP"}
    keys = load_jwks(jwks(encryption, public_jwk(rsa_key("a"), "sig-1")))
    assert set(keys) == {"sig-1"}


def test_private_parts_refused_even_in_an_encryption_key():
    encryption = public_jwk(rsa_key("enc"), "enc-1") | {"use": "enc", "alg": "RSA-OAEP", "d": "secret"}
    with pytest.raises(ValueError):
        load_jwks(jwks(encryption, public_jwk(rsa_key("a"), "sig-1")))


def test_short_rsa_key_refused():
    with pytest.raises(ValueError) as e:
        load_jwks(jwks(public_jwk(rsa_key("short", 1024), "key-1")))
    assert "2048" in str(e.value)


def test_duplicate_key_ids_refused():
    with pytest.raises(ValueError):
        load_jwks(jwks(public_jwk(rsa_key("a"), "k"), public_jwk(rsa_key("b"), "k")))


@pytest.mark.parametrize("document", [b"not json", {"keys": []}, {"keys": "x"}, [], {"keys": ["x"]}])
def test_bad_key_set_documents(document):
    with pytest.raises(ValueError):
        load_jwks(document)


# ----- the fetcher, with a clock the test controls -----
class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def run(coro):
    return asyncio.run(coro)


def test_fetch_replaces_the_whole_set_so_a_withdrawn_key_stops_working():
    clock = Clock()
    served = {"doc": jwks(public_jwk(rsa_key("a"), "old"))}

    async def get(url):
        return 200, json.dumps(served["doc"]).encode()

    store = KeyStore(max_age=signin.MAX_KEY_AGE_SECONDS)
    fetcher = KeyFetcher("platform-a", "http://idp/jwks", store, get, clock)
    assert run(fetcher.fetch())
    assert set(store.current(clock())) == {"old"}
    served["doc"] = jwks(public_jwk(rsa_key("b"), "new"))
    clock.now += 400
    assert run(fetcher.fetch())
    assert set(store.current(clock())) == {"new"}


def test_failed_fetch_keeps_last_good_keys_for_at_most_an_hour():
    clock = Clock()
    answers = [(200, json.dumps(jwks(public_jwk(rsa_key("a"), "k"))).encode())]

    async def get(url):
        if answers:
            return answers.pop()
        return 500, b""

    store = KeyStore(max_age=signin.MAX_KEY_AGE_SECONDS)
    fetcher = KeyFetcher("platform-a", "http://idp/jwks", store, get, clock)
    assert run(fetcher.fetch())
    clock.now += 1800
    assert not run(fetcher.fetch())
    assert set(store.current(clock())) == {"k"}
    clock.now += 1801
    with pytest.raises(SignInError) as e:
        store.current(clock())
    assert e.value.status == 503


@pytest.mark.parametrize(("status", "body"), [(404, b""), (200, b"not json"), (200, json.dumps(jwks(public_jwk(rsa_key("a"), "k") | {"d": "x"})).encode())])
def test_bad_fetches_do_not_replace_keys(status, body):
    clock = Clock()
    store = KeyStore()
    store.replace({"keep": object()}, clock())

    async def get(url):
        return status, body

    assert not run(KeyFetcher("p", "http://idp/jwks", store, get, clock).fetch())
    assert set(store.keys) == {"keep"}


def test_early_fetch_at_most_once_a_minute_counting_failures():
    clock = Clock()

    async def get(url):
        return 500, b""

    fetcher = KeyFetcher("p", "http://idp/jwks", KeyStore(), get, clock)
    assert fetcher.early_fetch_allowed()
    run(fetcher.fetch())  # fails, but counts as an attempt
    assert not fetcher.early_fetch_allowed()
    clock.now += 59
    assert not fetcher.early_fetch_allowed()
    clock.now += 1
    assert fetcher.early_fetch_allowed()


def test_unknown_key_id_schedules_an_early_fetch_and_does_not_wait(tmp_path):
    clock = Clock()
    calls = []

    async def get(url):
        calls.append(url)
        return 200, json.dumps(jwks(public_jwk(rsa_key("a"), "key-1"))).encode()

    store = KeyStore(max_age=signin.MAX_KEY_AGE_SECONDS)
    fetcher = KeyFetcher("platform-a", "http://idp/jwks", store, get, clock)
    issuer = signin.Issuer("platform-a", ISS_A, AUDIENCE, "azp", {}, 3600, frozenset({"report-writer"}), store, fetcher, "http://idp/jwks")
    gw = SignIn({ISS_A: issuer}, master_key=MASTER, clock=clock)
    run(fetcher.fetch())
    clock.now += 120
    with pytest.raises(SignInError):
        gw.check(bearer(make_token(rsa_key("a"), "key-new", ISS_A)))
    assert fetcher._early.is_set()  # scheduled, not fetched in the request
    assert len(calls) == 1


def test_no_keys_yet_is_a_503():
    store = KeyStore(max_age=signin.MAX_KEY_AGE_SECONDS)
    with pytest.raises(SignInError) as e:
        store.current(0.0)
    assert e.value.status == 503


# ----- settings rules -----
def rules_of(*issuers) -> dict:
    """A whole rules file: these issuers and the models section."""
    return {"issuers": list(issuers), "models": models_section()}


def good_issuer(**changes) -> dict:
    entry = issuer_entry("platform-a", ISS_A, "/config/a.json")
    entry.update(changes)
    return entry


@pytest.mark.parametrize(
    ("changes", "text"),
    [
        ({"label": "Platform A"}, "label"),
        ({"issuer": "http://idp/realms/x"}, "https"),
        ({"issuer": "http://idp/realms/x", "allow_plain_http": "yes"}, "allow_plain_http"),
        ({"jwks_url": "https://idp.svc/jwks"}, "exactly one"),
        ({"application_claim": "sub"}, "application_claim"),
        ({"max_token_lifetime_seconds": 10}, "max_token_lifetime_seconds"),
        ({"max_token_lifetime_seconds": True}, "max_token_lifetime_seconds"),
        ({"applications": []}, "at least one application"),
        ({"applications": ["has space"]}, "application ids"),
        ({"applications": ["a", "a"]}, "twice"),
        ({"jwks_ca_file": "/x.pem"}, "only goes with jwks_url"),
        ({"surprise": 1}, "does not accept"),
        ({"required_claims": ["x"]}, "required_claims"),
    ],
)
def test_issuer_rules(changes, text):
    problems = signin.settings_problems(rules_of(good_issuer(**changes)), local)
    assert any(text in p for p in problems), problems


def test_plain_http_is_a_recorded_choice():
    entry = good_issuer(issuer="http://idp/realms/x", allow_plain_http=True)
    entry.pop("jwks_file")
    entry["jwks_url"] = "http://idp.svc/jwks"
    assert signin.settings_problems(rules_of(entry), local) == []


def test_jwks_url_judged_by_the_address_rule():
    entry = good_issuer()
    entry.pop("jwks_file")
    entry["jwks_url"] = "https://keys.example.com/jwks"
    problems = signin.settings_problems(rules_of(entry), lambda url: "it is public")
    assert any("not on the local network" in p for p in problems)


def test_labels_and_issuers_unique():
    problems = signin.settings_problems(rules_of(good_issuer(), good_issuer()), local)
    assert any("own label" in p for p in problems) and any("only once" in p for p in problems)


@pytest.mark.parametrize("settings", [None, {}, {"issuers": []}, {"issuers": [good_issuer()], "extra": 1}])
def test_file_shape(settings):
    assert signin.settings_problems(settings, local) != []


def test_refresh_loop_fetches_on_an_early_request_and_survives_errors():
    async def scenario():
        calls = []

        async def get(url):
            calls.append(url)
            if len(calls) == 2:
                raise RuntimeError("a surprise inside the getter")
            return 200, json.dumps(jwks(public_jwk(rsa_key("a"), "k"))).encode()

        clock = Clock()
        fetcher = KeyFetcher("p", "http://idp/jwks", KeyStore(), get, clock, early_gap=0, refresh_seconds=3600)
        task = asyncio.create_task(fetcher.run())
        for expected in (1, 2, 3):
            fetcher.request_early()
            for _ in range(200):
                if len(calls) >= expected:
                    break
                await asyncio.sleep(0.01)
            assert len(calls) >= expected
        assert not task.done()  # the error in round two did not end the loop
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


def test_refresh_loop_fetches_on_its_timer():
    async def scenario():
        calls = []

        async def get(url):
            calls.append(url)
            return 200, json.dumps(jwks(public_jwk(rsa_key("a"), "k"))).encode()

        fetcher = KeyFetcher("p", "http://idp/jwks", KeyStore(), get, Clock(), refresh_seconds=0.05)
        task = asyncio.create_task(fetcher.run())
        for _ in range(200):
            if len(calls) >= 2:
                break
            await asyncio.sleep(0.01)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert len(calls) >= 2

    asyncio.run(scenario())


# ----- the getter, against a real local HTTP server -----
@pytest.fixture()
def key_server():
    """A local HTTP server answering by path: /ok, /big, /redirect, /slow."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    good = json.dumps(jwks(public_jwk(rsa_key("a"), "k"))).encode()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("location", "/ok")
                self.end_headers()
                return
            if self.path == "/slow":
                import time as t
                self.send_response(200)
                self.end_headers()
                for _ in range(40):
                    self.wfile.write(b" ")
                    self.wfile.flush()
                    t.sleep(0.1)
                return
            body = good if self.path == "/ok" else b"x" * (70 * 1024)
            self.send_response(200)
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def test_getter_reads_a_good_key_set(key_server):
    status, body = asyncio.run(signin.https_getter(None)(key_server + "/ok"))
    assert status == 200 and load_jwks(body)


def test_getter_does_not_follow_redirects(key_server):
    status, _ = asyncio.run(signin.https_getter(None)(key_server + "/redirect"))
    assert status == 302


def test_getter_caps_the_size(key_server):
    with pytest.raises(ValueError):
        asyncio.run(signin.https_getter(None)(key_server + "/big"))


def test_getter_times_out(key_server):
    import httpx

    with pytest.raises(httpx.TimeoutException):
        asyncio.run(signin.https_getter(None, timeout=0.05)(key_server + "/slow"))


def test_getter_refuses_a_file_that_is_not_a_certificate(tmp_path):
    bad = tmp_path / "ca.pem"
    bad.write_text("not a certificate")
    with pytest.raises(Exception):
        signin.https_getter(str(bad))


def test_bad_addresses_are_plain_refusals():
    entry = issuer_entry("platform-a", "https://[bad", "/x.json")
    problems = signin.settings_problems(rules_of(entry), local)
    assert any("https address" in p for p in problems)


def test_refresh_loop_survives_an_error_outside_fetch():
    """A clock that fails once breaks fetch() before its own error handling; the loop must go on."""
    async def scenario():
        calls = []

        class FlakyClock:
            n = 0

            def __call__(self):
                FlakyClock.n += 1
                if FlakyClock.n == 2:
                    raise RuntimeError("clock broke once")
                return 1000.0 + FlakyClock.n

        async def get(url):
            calls.append(url)
            return 200, json.dumps(jwks(public_jwk(rsa_key("a"), "k"))).encode()

        fetcher = KeyFetcher("p", "http://idp/jwks", KeyStore(), get, FlakyClock(), early_gap=0, refresh_seconds=0.05)
        task = asyncio.create_task(fetcher.run())
        for _ in range(400):
            if len(calls) >= 2:
                break
            await asyncio.sleep(0.01)
        alive = not task.done()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert alive and len(calls) >= 2

    asyncio.run(scenario())


def test_getter_refuses_compressed_key_sets():
    import gzip
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    packed = gzip.compress(json.dumps(jwks(public_jwk(rsa_key("a"), "k"))).encode())

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("content-encoding", "gzip")
            self.send_header("content-length", str(len(packed)))
            self.end_headers()
            self.wfile.write(packed)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with pytest.raises(ValueError) as e:
            asyncio.run(signin.https_getter(None)(f"http://127.0.0.1:{server.server_address[1]}/"))
        assert "compressed" in str(e.value)
    finally:
        server.shutdown()


@pytest.mark.parametrize(
    ("changes", "text"),
    [
        ({"default_limits": None}, "default_limits"),
        ({"default_limits": {"requests_per_minute": 1, "tokens_per_minute": 1}}, "default_limits"),
        ({"default_limits": {"requests_per_minute": 0, "tokens_per_minute": 1, "tokens_per_day": 1}}, "whole number"),
        ({"default_limits": {"requests_per_minute": True, "tokens_per_minute": 1, "tokens_per_day": 1}}, "whole number"),
        ({"application_limits": {"stranger": {"tokens_per_day": 5}}}, "not a registered application"),
        ({"application_limits": {"report-writer": {"other": 5}}}, "may give only"),
        ({"application_limits": {"report-writer": {"tokens_per_day": 10**10}}}, "whole number"),
        ({"default_max_tokens": 0}, "default_max_tokens"),
    ],
)
def test_limit_settings_rules(changes, text):
    entry = good_issuer(**changes)
    if changes.get("default_limits", "x") is None:
        entry.pop("default_limits")
    problems = signin.settings_problems(rules_of(entry), local)
    assert any(text in p for p in problems), problems


def test_limits_for_a_caller(tmp_path):
    path = write_signin(
        tmp_path,
        [issuer_entry("platform-a", ISS_A, str(tmp_path / "a.json"), applications=["report-writer", "sql-helper"],
                      application_limits={"sql-helper": {"tokens_per_day": 7}}, default_max_tokens=99)],
        {"a.json": jwks(public_jwk(rsa_key("a"), "key-1"))},
    )
    gw = SignIn(signin.build_issuers(signin.load_settings_file(str(path))), master_key=MASTER)
    assert gw.limits_for("platform-a/report-writer").tokens_per_day == 100_000_000
    assert gw.limits_for("platform-a/sql-helper").tokens_per_day == 7
    assert gw.limits_for("platform-a/sql-helper").requests_per_minute == 1000
    assert gw.default_max_tokens_for("platform-a/sql-helper") == 99


@pytest.mark.parametrize("field,alternative", [("azp", "client_id"), ("client_id", "azp")])
def test_reader_auth_rejects_conflicting_claims_and_empty_validity(
    tmp_path: Path, field: str, alternative: str
) -> None:
    from tests.comptech.test_reader_policy import APP, PROFILE, reader_issuer, reader_rules

    key: Final = ec_key("reader-claims")
    public: Final = tmp_path / "issuer.json"
    public.write_text(json.dumps(jwks(public_jwk(key, "one", "ES256"))))
    now: Final = int(time.time())

    issuer: Final = reader_issuer(overrides={"jwks_file": str(public), "application_claim": field})
    rules: Final = reader_rules(issuer=issuer)
    auth: Final = SignIn(signin.build_issuers(rules), master_key=MASTER)

    def token(changes: Mapping[str, object]) -> str:
        claims: Final = {
            "service_account": True, "typ": "Bearer", "iat": now, "exp": now + 120,
            "client_id": APP, **changes,
        }
        return make_token(key, "one", str(issuer["issuer"]), app=APP, alg="ES256", claims=claims)

    valid: Final = token({"feature": PROFILE["feature"]})
    assert auth.check(bearer(valid)) == Identity("north", APP)
    payload: Final = jwt.utils.base64url_decode(valid.split(".")[1].encode())
    duplicate: Final = jwt.api_jws.encode(
        b'{"feature":"conflicting",' + payload[1:], key, algorithm="ES256", headers={"kid": "one"}
    )
    refused(auth, bearer(duplicate))
    refused(auth, bearer(token({"exp": now})))
    refused(auth, bearer(token({"exp": now - 1})))
    refused(auth, bearer(token({"nbf": now + 1, "exp": now + 1})))
    for claim in (alternative, "installation", "feature", "product"):
        refused(auth, bearer(token({claim: "other"})), status=403)


def test_reader_issuer_keys_cannot_be_reused_under_another_id(tmp_path: Path) -> None:
    from tests.comptech.test_reader_policy import PROFILE, reader_issuer, reader_rules

    first, second = tmp_path / "first.json", tmp_path / "second.json"
    a, b = ec_key("reader-a"), ec_key("reader-b")
    first.write_text(json.dumps(jwks(public_jwk(a, "key", "ES256"))))
    second.write_text(json.dumps(jwks(public_jwk(b, "key", "ES256"))))
    issuers: Final = [
        reader_issuer(overrides={"jwks_file": str(first)}),
        reader_issuer(label="south", overrides={"jwks_file": str(second)}, reader={**PROFILE, "installation": "south"}),
    ]
    rules: Final = {**reader_rules(), "issuers": issuers}
    assert len(signin.build_issuers(rules)) == 2
    second.write_text(json.dumps(jwks(public_jwk(a, "renamed", "ES256"))))
    with pytest.raises(ValueError, match="signing key"):
        signin.build_issuers(rules)


def test_reader_rejects_ambiguous_public_key_files(tmp_path: Path) -> None:
    from gateway.comptech import guard
    from tests.comptech.test_reader_policy import reader_issuer, reader_rules

    path: Final = tmp_path / "issuer.json"
    key: Final = json.dumps(public_jwk(ec_key("reader-profile"), "one", "ES256"))
    rules: Final = reader_rules(issuer=reader_issuer(overrides={"jwks_file": str(path)}))
    valid: Final = '{"keys":[' + key + ']}'
    path.write_text(valid)
    assert guard.check_signin_data(rules) == []
    assert len(signin.build_issuers(rules)) == 1
    for ambiguous in ('{"keys":[],' + valid[1:], '{"keys":[{"kid":"other",' + key[1:] + ']}'):
        path.write_text(ambiguous)
        assert guard.check_signin_data(rules)
        with pytest.raises(ValueError, match="key set"):
            signin.build_issuers(rules)


@pytest.mark.parametrize("invalid", [
    {"key_ops": []}, {"key_ops": ["deriveKey"]}, {"key_ops": ["sign", "verify"]},
    {"key_ops": ["verify", "verify"]}, {"key_ops": "verify"}, {"alg": []},
])
def test_reader_signing_keys_must_permit_verification_only(tmp_path: Path, invalid: Mapping[str, object]) -> None:
    from gateway.comptech import guard
    from tests.comptech.test_reader_policy import reader_issuer, reader_rules

    path: Final = tmp_path / "issuer.json"
    key: Final = public_jwk(ec_key("reader-profile"), "one", "ES256")
    rules: Final = reader_rules(issuer=reader_issuer(overrides={"jwks_file": str(path)}))
    path.write_text(json.dumps(jwks({**key, "key_ops": ["verify"]})))
    assert guard.check_signin_data(rules) == []
    assert len(signin.build_issuers(rules)) == 1
    path.write_text(json.dumps(jwks({**key, **invalid})))
    assert guard.check_signin_data(rules)
    with pytest.raises(ValueError, match="key"):
        signin.build_issuers(rules)
