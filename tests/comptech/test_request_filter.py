"""Unit tests for gateway/comptech/request_filter.py (plan point 3). No LiteLLM needed."""

import json
from contextlib import asynccontextmanager

import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route, WebSocketRoute
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from gateway.comptech.model_rules import ModelRules
from gateway.comptech.request_filter import ALLOWED_HEADERS, BODY_KINDS, GET_PATHS, MODEL_LIST_PATHS, RequestFilter
from gateway.comptech.signin import Identity, SignInError
from gateway.comptech.signin_hook import SCOPE_KEY

CHAT = {"model": "local-model", "messages": [{"role": "user", "content": "hi"}]}
IDENTITY = Identity("platform-a", "report-writer")


class FakeSignIn:
    """Stands in for signin.SignIn: "Bearer test-key" signs in; anything else is refused."""

    def check(self, authorization):
        if authorization == [b"Bearer test-key"]:
            return IDENTITY
        raise SignInError(401, "refused by the fake sign-in")


KEYS = FakeSignIn()


def rules_with(apps: dict | None = None, platform_a=("local-model", "relay-model")) -> ModelRules:
    """Two platforms: platform-a approves local-model (own) and relay-model (hosted, through a relay);
    platform-b approves other-model. apps gives platform-a's application_settings."""
    return ModelRules({
        "models": {"local-model": {"kind": "own", "host": "vllm:8000"}, "relay-model": {"kind": "hosted", "host": "relay.svc:8000"},
                   "other-model": {"kind": "own", "host": "vllm-b:8000"}},
        "issuers": [
            {"label": "platform-a", "applications": ["report-writer", "sql-helper"], "models": list(platform_a),
             "default_model_kinds": ["own"], "application_settings": apps or {}},
            {"label": "platform-b", "applications": ["report-writer"], "models": ["other-model"],
             "default_model_kinds": ["own"]},
        ],
    }, created=1700000000)


RULES = rules_with()


async def echo(request: Request) -> JSONResponse:
    body = await request.body()
    identity = (request.scope.get("state") or {}).get(SCOPE_KEY)
    return JSONResponse(
        {"reached": True, "body": body.decode(), "headers": dict(request.headers),
         "identity": identity.name if identity else None},
        headers={"x-litellm-model-api-base": "http://stub:8000/v1", "llm_provider-x": "y", "retry-after": "3"},
    )


def make_client(max_body_bytes: int = 10_000) -> tuple[Starlette, TestClient]:
    routes = [Route(p, echo, methods=["POST"]) for p in BODY_KINDS] + [Route(p, echo, methods=["GET"]) for p in GET_PATHS]
    routes.append(Route("/key/generate", echo, methods=["GET", "POST", "OPTIONS"]))
    inner = Starlette(routes=routes)
    app = RequestFilter(inner, rules=RULES, signin=KEYS, max_body_bytes=max_body_bytes)
    app.ready = True
    client = TestClient(app, headers={"authorization": "Bearer test-key"})
    return inner, client


def test_allowed_chat_call_reaches_the_app_unchanged():
    _, client = make_client()
    body = json.dumps(CHAT)
    answer = client.post("/v1/chat/completions", content=body, headers={"content-type": "application/json"})
    assert answer.status_code == 200
    assert answer.json()["body"] == body


@pytest.mark.parametrize("path", sorted(GET_PATHS - MODEL_LIST_PATHS))
def test_get_paths_reach_the_app(path):
    _, client = make_client()
    assert client.get(path).json()["reached"] is True


@pytest.mark.parametrize("path", ["/key/generate", "/v1/models/", "/v1//models", "/V1/MODELS", "/metrics"])
def test_unknown_paths_404(path):
    _, client = make_client()
    answer = client.get(path)
    assert answer.status_code == 404
    assert answer.json() == {"detail": "Not Found"}


def test_routes_added_after_start_up_are_still_404():
    inner, client = make_client()
    inner.router.routes.append(Route("/config_overrides", echo))  # the way LiteLLM loads features on first use
    assert client.get("/config_overrides").status_code == 404


@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", "/v1/chat/completions"), ("OPTIONS", "/v1/chat/completions"), ("HEAD", "/v1/chat/completions"),
     ("PUT", "/v1/embeddings"), ("POST", "/v1/models"), ("DELETE", "/health/readiness"), ("OPTIONS", "/v1/models")],
)
def test_wrong_method_405(method, path):
    _, client = make_client()
    answer = client.request(method, path, headers={"origin": "https://evil.example", "access-control-request-method": "POST"})
    assert answer.status_code == 405
    assert "access-control-allow-origin" not in answer.headers


def test_query_string_refused():
    _, client = make_client()
    assert client.get("/v1/models?model=x").status_code == 400


def test_get_with_body_refused():
    _, client = make_client()
    assert client.request("GET", "/v1/models", content=b"{}").status_code == 400


def test_websocket_refused():
    inner, client = make_client()
    inner.router.routes.append(WebSocketRoute("/v1/chat/completions", lambda ws: ws.accept()))
    with pytest.raises(WebSocketDisconnect) as closed:
        with client.websocket_connect("/v1/chat/completions"):
            pass
    assert closed.value.code == 1008


def test_only_allowed_headers_reach_the_app():
    _, client = make_client()
    headers = {
        "content-type": "application/json",
        "authorization": "Bearer test-key",
        "x-litellm-model": "openai/gpt-4o",
        "x-litellm-tags": "a",
        "x-litellm-user-id": "someone",
        "x-api-key": "k",
        "api-key": "k",
        "origin": "https://evil.example",
        "x-forwarded-for": "1.2.3.4",
    }
    seen = client.post("/v1/chat/completions", content=json.dumps(CHAT), headers=headers).json()["headers"]
    assert {k.encode() for k in seen} <= ALLOWED_HEADERS
    assert "authorization" not in seen  # the token stops at the filter


@pytest.mark.parametrize(
    "field",
    ["custom_llm_provider", "api_base", "base_url", "api_key", "metadata", "extra_body", "litellm_params",
     "aws_access_key_id", "vertex_project", "mock_response", "fallbacks", "guardrails", "user_config", "num_retries"],
)
def test_non_openai_fields_refused(field):
    _, client = make_client()
    body = json.dumps({**CHAT, field: "x"})
    answer = client.post("/v1/chat/completions", content=body, headers={"content-type": "application/json"})
    assert answer.status_code == 400
    assert field in answer.json()["error"]["message"]
    assert "not accept" in answer.json()["error"]["message"]


@pytest.mark.parametrize("path", sorted(BODY_KINDS))
def test_every_model_path_checks_fields(path):
    _, client = make_client()
    answer = client.post(path, content=json.dumps({"model": "local-model", "custom_llm_provider": "replicate"}),
                         headers={"content-type": "application/json"})
    assert answer.status_code == 400


def test_embedding_fields():
    _, client = make_client()
    ok = client.post("/v1/embeddings", content=json.dumps({"model": "local-model", "input": "x", "dimensions": 8}),
                     headers={"content-type": "application/json"})
    assert ok.status_code == 200
    bad = client.post("/v1/embeddings", content=json.dumps({"model": "local-model", "input": "x", "messages": []}),
                      headers={"content-type": "application/json"})
    assert bad.status_code == 400


@pytest.mark.parametrize("body", [b"not json", b"[1, 2]", b'"text"', b"\xff\xfe"])
def test_body_must_be_a_json_object(body):
    _, client = make_client()
    answer = client.post("/v1/chat/completions", content=body, headers={"content-type": "application/json"})
    assert answer.status_code == 400


@pytest.mark.parametrize("content_type", [None, "text/plain", "multipart/form-data; boundary=x", "application/x-www-form-urlencoded"])
def test_body_must_be_json_content_type(content_type):
    _, client = make_client()
    headers = {"content-type": content_type} if content_type else {}
    answer = client.post("/v1/chat/completions", content=json.dumps(CHAT).encode(), headers=headers)
    assert answer.status_code == 415


def test_json_content_type_with_charset_accepted():
    _, client = make_client()
    answer = client.post("/v1/chat/completions", content=json.dumps(CHAT),
                         headers={"content-type": "application/json; charset=utf-8"})
    assert answer.status_code == 200


@pytest.mark.parametrize("encoding", ["gzip", "deflate", "br", "zstd"])
def test_compressed_body_refused(encoding):
    _, client = make_client()
    answer = client.post("/v1/chat/completions", content=json.dumps(CHAT),
                         headers={"content-type": "application/json", "content-encoding": encoding})
    assert answer.status_code == 415


def test_body_too_large_refused():
    _, client = make_client(max_body_bytes=100)
    body = json.dumps({**CHAT, "messages": [{"role": "user", "content": "x" * 500}]})
    answer = client.post("/v1/chat/completions", content=body, headers={"content-type": "application/json"})
    assert answer.status_code == 413


def test_streamed_body_too_large_refused():
    _, client = make_client(max_body_bytes=100)

    def chunks():
        yield b'{"model": "local-model", "messages": [{"role": "user", "content": "'
        yield b"x" * 500
        yield b'"}]}'

    answer = client.post("/v1/chat/completions", content=chunks(), headers={"content-type": "application/json"})
    assert answer.status_code == 413


def test_lifespan_passes_through():
    events = []

    @asynccontextmanager
    async def lifespan(app):
        events.append("start")
        yield
        events.append("stop")

    with TestClient(RequestFilter(Starlette(lifespan=lifespan), rules=RULES, signin=KEYS)):
        pass
    assert events == ["start", "stop"]


def test_litellm_gets_the_checked_copy_with_a_matching_length():
    _, client = make_client()
    sent = '{"model": "local-model", "messages": [{"role": "user", "content": "hi"}], "model": "local-model"}'
    answer = client.post("/v1/chat/completions", content=sent, headers={"content-type": "application/json"}).json()
    assert json.loads(answer["body"]) == CHAT
    assert answer["headers"]["content-length"] == str(len(answer["body"].encode()))


def test_deep_nesting_is_a_400_not_a_crash():
    _, client = make_client(max_body_bytes=1_000_000)
    answer = client.post("/v1/chat/completions", content=b"[" * 200_000, headers={"content-type": "application/json"})
    assert answer.status_code == 400


def test_only_allowed_answer_headers_go_back():
    _, client = make_client()
    answer = client.post("/v1/chat/completions", content=json.dumps(CHAT), headers={"content-type": "application/json"})
    assert "x-litellm-model-api-base" not in answer.headers
    assert "llm_provider-x" not in answer.headers
    assert answer.headers["retry-after"] == "3"
    assert answer.headers["content-type"] == "application/json"


@pytest.mark.parametrize("authorization", [None, "  ", "x", "Bearer wrong", "Bearer test-keyx", "test-key", "bearer test-key"])
@pytest.mark.parametrize(("method", "path"), [("POST", "/v1/chat/completions"), ("GET", "/v1/models")])
def test_missing_or_wrong_key_refused_before_the_body_is_read(authorization, method, path):
    """The body is never read: receive() fails the test if it is called."""
    import asyncio

    async def must_not_receive():
        raise AssertionError("the body was read before the key was checked")

    sent = []

    async def send(message):
        sent.append(message)

    headers = [(b"content-type", b"application/json")]
    if authorization is not None:
        headers.append((b"authorization", authorization.encode()))
    scope = {"type": "http", "method": method, "path": path, "query_string": b"", "headers": headers}
    app = RequestFilter(Starlette(), rules=RULES, signin=KEYS)
    app.ready = True
    asyncio.run(app(scope, must_not_receive, send))
    assert sent[0]["status"] == 401
    assert json.loads(sent[1]["body"])["error"]["type"] == "auth_error"


def test_probes_need_no_key():
    inner, _ = make_client()
    app = RequestFilter(inner, rules=RULES, signin=KEYS)
    app.ready = True
    client = TestClient(app)
    assert client.get("/health/readiness").status_code == 200
    assert client.get("/v1/models").status_code == 401


def _tool_body(levels: int) -> dict:
    """A chat body nested exactly `levels` deep: body > tools > tool > function > parameters > ..."""
    deep: dict = {}
    for _ in range(levels - 5):
        deep = {"x": deep}
    return {**CHAT, "tools": [{"type": "function", "function": {"name": "f", "parameters": deep}}]}


@pytest.mark.parametrize(("levels", "status"), [(32, 200), (33, 400)])
def test_nesting_limit_edge(levels, status):
    from gateway.comptech.request_filter import MAX_NESTING, _nesting_depth

    assert MAX_NESTING == 32
    body = _tool_body(levels)
    assert _nesting_depth(body) == levels
    _, client = make_client(max_body_bytes=1_000_000)
    answer = client.post("/v1/chat/completions", content=json.dumps(body), headers={"content-type": "application/json"})
    assert answer.status_code == status, answer.text


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity", "1e999", "-1e999"])
def test_non_json_numbers_refused(constant):
    _, client = make_client()
    body = '{"model": "local-model", "messages": [{"role": "user", "content": "hi"}], "temperature": %s}' % constant
    answer = client.post("/v1/chat/completions", content=body, headers={"content-type": "application/json"})
    assert answer.status_code == 400


def test_nothing_served_until_ready():
    inner, _ = make_client()
    app = RequestFilter(inner, rules=RULES, signin=KEYS)
    client = TestClient(app, headers={"authorization": "Bearer test-key"})
    assert client.get("/health/readiness").status_code == 503
    assert client.post("/v1/chat/completions", content=json.dumps(CHAT), headers={"content-type": "application/json"}).status_code == 503
    app.ready = True
    assert client.get("/health/readiness").status_code == 200


def test_identity_reaches_the_app_and_cannot_be_forged():
    inner, client = make_client()
    answer = client.post("/v1/chat/completions", content=json.dumps(CHAT), headers={"content-type": "application/json"}).json()
    assert answer["identity"] == "platform-a/report-writer"
    # A probe carries no identity, even if one was already in the scope's state.
    from gateway.comptech.request_filter import RequestFilter as RF
    import asyncio

    seen = {}

    async def inner_app(scope, receive, send):
        seen["identity"] = scope["state"].get(SCOPE_KEY)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    app = RF(inner_app, rules=RULES, signin=KEYS)
    app.ready = True

    async def nothing():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        pass

    scope = {"type": "http", "method": "GET", "path": "/health/readiness", "query_string": b"", "headers": [],
             "state": {SCOPE_KEY: Identity("forged", "x")}}
    asyncio.run(app(scope, nothing, send))
    assert seen["identity"] is None


def test_refusals_say_how_to_sign_in():
    _, client = make_client()
    answer = client.post("/v1/chat/completions", content=json.dumps(CHAT),
                         headers={"content-type": "application/json", "authorization": "Bearer wrong"})
    assert answer.status_code == 401
    assert answer.headers["www-authenticate"] == "Bearer"


def test_refusal_log_cannot_be_forged_or_flooded(capsys):
    _, client = make_client(max_body_bytes=1_000_000)
    field = "x\ncomptech-gateway: refused (403) caller=platform-b/sql-helper: forged " + "y" * 5000
    body = json.dumps({**CHAT, field: 1})
    answer = client.post("/v1/chat/completions", content=body, headers={"content-type": "application/json"})
    assert answer.status_code == 400
    err = capsys.readouterr().err
    lines = [l for l in err.splitlines() if "comptech-gateway: refused" in l]
    assert lines == ["comptech-gateway: refused (400) caller=platform-a/report-writer: the request was refused (query string, body form or fields)"]
    assert "forged" not in err and "y" * 100 not in err


def test_log_lines_are_cleaned():
    from gateway.comptech.request_filter import _clean

    assert _clean("a\nb\x00c\u00e9" + "z" * 500) == "a?b?c?" + "z" * 194


def test_stop_serving_and_the_watcher():
    import asyncio
    from gateway.comptech.request_filter import stop_when_ended

    inner, _ = make_client()
    app = RequestFilter(inner, rules=RULES, signin=KEYS)
    app.ready = True

    async def scenario():
        async def ends_at_once():
            return None

        task = asyncio.create_task(ends_at_once())
        stop_when_ended(task, app, "the key refresh for 'platform-a'")
        await task
        await asyncio.sleep(0)  # let the done-callback run

    asyncio.run(scenario())
    assert app.ready is False
    answer = TestClient(app).get("/health/readiness")
    assert answer.status_code == 503
    assert "key refresh for 'platform-a' ended" in answer.json()["detail"]


def test_watcher_is_quiet_on_shutdown():
    import asyncio
    from gateway.comptech.request_filter import stop_when_ended

    inner, _ = make_client()
    app = RequestFilter(inner, rules=RULES, signin=KEYS)

    async def scenario():
        task = asyncio.create_task(asyncio.sleep(3600))
        stop_when_ended(task, app, "x")
        app.ready = False  # shutdown: serving ends first, then tasks are cancelled
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await asyncio.sleep(0)

    asyncio.run(scenario())
    assert app.stop_reason is None


def limited_client(rpm=2, tpm=10_000, tpd=100_000):
    from gateway.comptech.events import RefusalEvents
    from gateway.comptech.limits import Limiter, Limits

    class SignInWithLimits(FakeSignIn):
        def default_max_tokens_for(self, caller):
            return 100

    inner, _ = make_client()
    limiter = Limiter(lambda caller: Limits(rpm, tpm, tpd), RefusalEvents())
    app = RequestFilter(inner, rules=RULES, signin=SignInWithLimits(), limiter=limiter)
    app.ready = True
    return TestClient(app, headers={"authorization": "Bearer test-key", "content-type": "application/json"}), limiter


def test_request_limit_refuses_before_the_body_is_read():
    import asyncio

    client, limiter = limited_client(rpm=1)
    assert client.post("/v1/chat/completions", content=json.dumps(CHAT)).status_code == 200

    async def must_not_receive():
        raise AssertionError("the body was read before the request limit was checked")

    sent = []

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "method": "POST", "path": "/v1/chat/completions", "query_string": b"",
             "headers": [(b"authorization", b"Bearer test-key"), (b"content-type", b"application/json")]}
    asyncio.run(client.app(scope, must_not_receive, send))
    assert sent[0]["status"] == 429
    headers = dict(sent[0]["headers"])
    assert int(headers[b"retry-after"]) >= 1
    body = json.loads(sent[1]["body"])
    assert body["error"]["type"] == "rate_limit_error" and "1 requests" in body["error"]["message"]


def test_answer_limit_written_and_reservation_closed():
    client, limiter = limited_client()
    answer = client.post("/v1/chat/completions", content=json.dumps(CHAT)).json()
    assert json.loads(answer["body"])["max_tokens"] == 100
    assert limiter.open_count() == 1 and limiter._open[next(iter(limiter._open))].ended_at is not None


def test_token_limit_refusal_hands_back_the_request():
    client, limiter = limited_client(rpm=1, tpm=10)  # any chat call needs more than 10 tokens
    answer = client.post("/v1/chat/completions", content=json.dumps(CHAT))
    assert answer.status_code == 429 and "This call alone" in answer.json()["error"]["message"]
    assert "retry-after" not in answer.headers
    assert limiter._apps["platform-a/report-writer"].requests.total(int(limiter.clock())) == 0


def test_bad_body_refusal_hands_back_the_request():
    client, limiter = limited_client(rpm=1)
    assert client.post("/v1/chat/completions", content=b"not json").status_code == 400
    assert client.post("/v1/chat/completions", content=json.dumps(CHAT)).status_code == 200


# ----- the model rules (step 5) -----
BODIES = {
    "chat": CHAT,
    "completion": {"model": "local-model", "prompt": "hi"},
    "embedding": {"model": "local-model", "input": "hi"},
}


class Inner:
    """Counts the calls that reach it (LiteLLM's place)."""

    def __init__(self):
        self.calls = 0

    async def __call__(self, scope, receive, send):
        self.calls += 1
        response = await echo(Request(scope, receive))
        await response(scope, receive, send)


class RecordingLedger:
    def __init__(self):
        self.refusals = []
        self.started = []

    def gate_closed(self, caller):
        return False

    def refused(self, caller, reason, status, model=None, model_kind=None):
        self.refusals.append((caller, reason, status, model, model_kind))

    async def start(self, rid, caller, model, kind, body, model_kind=None, model_host=None, reserved_tokens=None):
        self.started.append((model, model_kind))
        self.hosts = getattr(self, "hosts", []) + [model_host]
        return True

    def note_end(self, rid, status, caller_left, answer_status=None, error_kind=None):
        self.ends = getattr(self, "ends", []) + [(status, answer_status, error_kind)]


def rules_client(rules=None, identity=IDENTITY):
    from gateway.comptech.events import RefusalEvents
    from gateway.comptech.limits import Limiter, Limits

    class SignInAs(FakeSignIn):
        def check(self, authorization):
            return identity

        def default_max_tokens_for(self, caller):
            return 100

    inner = Inner()
    limiter = Limiter(lambda caller: Limits(1000, 1_000_000, 10_000_000), RefusalEvents())
    ledger = RecordingLedger()
    app = RequestFilter(inner, rules=rules or RULES, signin=SignInAs(), limiter=limiter, ledger=ledger)
    app.ready = True
    client = TestClient(app, headers={"authorization": "Bearer test-key", "content-type": "application/json"})
    return client, inner, limiter, ledger


def counted_requests(limiter, caller="platform-a/report-writer") -> int:
    return limiter._state(caller).requests.total(limiter._second())


def test_the_filter_needs_the_model_rules():
    with pytest.raises(TypeError):
        RequestFilter(Starlette(), signin=KEYS)  # no rules at all
    with pytest.raises(TypeError, match="no rules means allow"):
        RequestFilter(Starlette(), rules=None, signin=KEYS)


@pytest.mark.parametrize("path", sorted(BODY_KINDS))
@pytest.mark.parametrize("stream", [False, True])
def test_a_hosted_model_is_refused_to_an_own_only_application_on_every_path(path, stream):
    client, inner, limiter, ledger = rules_client()
    body = {**BODIES[BODY_KINDS[path]], "model": "relay-model"}
    if stream and BODY_KINDS[path] != "embedding":
        body["stream"] = True
    answer = client.post(path, content=json.dumps(body))
    assert answer.status_code == 403
    error = answer.json()["error"]
    assert error["type"] == "permission_error" and "hosted model" in error["message"]
    assert "local-model" not in error["message"] and "other-model" not in error["message"]
    assert inner.calls == 0 and ledger.started == []
    assert limiter.open_count() == 0 and counted_requests(limiter) == 0
    assert ledger.refusals == [("platform-a/report-writer", "model_kind_not_allowed", 403, "relay-model", "hosted")]
    # The same application's own model is answered on the same path.
    assert client.post(path, content=json.dumps({**body, "model": "local-model"})).status_code == 200
    assert inner.calls == 1 and ledger.started == [("local-model", "own")]


def test_a_refused_call_gives_its_counted_request_back():
    client, inner, limiter, ledger = rules_client()
    for _ in range(5):
        client.post("/v1/chat/completions", content=json.dumps({**CHAT, "model": "relay-model"}))
    assert counted_requests(limiter) == 0
    client.post("/v1/chat/completions", content=json.dumps(CHAT))
    assert counted_requests(limiter) == 1


@pytest.mark.parametrize("model", ["other-model", "made-up-model", "LOCAL-MODEL", "local-model ", "*"])
def test_another_platforms_model_and_a_made_up_name_get_the_same_answer(model):
    client, inner, _, ledger = rules_client()
    answer = client.post("/v1/chat/completions", content=json.dumps({**CHAT, "model": model}))
    assert answer.status_code == 403 and inner.calls == 0
    assert answer.json()["error"]["message"] == "model must be a model this gateway serves to this application; GET /v1/models lists them."
    # The caller's own text never reaches the record.
    assert ledger.refusals == [("platform-a/report-writer", "model_not_approved", 403, None, None)]


def test_a_model_off_the_applications_own_list_is_refused():
    rules = ModelRules({
        "models": {"local-model": {"kind": "own", "host": "vllm:8000"}, "second-model": {"kind": "own", "host": "vllm:8000"}},
        "issuers": [{"label": "platform-a", "applications": ["report-writer"], "models": ["local-model", "second-model"],
                     "default_model_kinds": ["own"], "application_settings": {"report-writer": {"models": ["local-model"]}}}],
    })
    client, inner, _, ledger = rules_client(rules)
    answer = client.post("/v1/chat/completions", content=json.dumps({**CHAT, "model": "second-model"}))
    assert answer.status_code == 403 and inner.calls == 0
    assert ledger.refusals == [("platform-a/report-writer", "model_not_approved", 403, "second-model", "own")]
    assert client.post("/v1/chat/completions", content=json.dumps(CHAT)).status_code == 200


@pytest.mark.parametrize("apps", [{"report-writer": {"model_kinds": []}}])
def test_an_application_that_feeds_no_model_is_refused_before_its_body_is_read(apps):
    import asyncio

    rules = rules_with(apps)
    reads = []

    async def receive():
        reads.append(True)
        return {"type": "http.request", "body": json.dumps(CHAT).encode(), "more_body": False}

    sent = []

    async def send(message):
        sent.append(message)

    ledger = RecordingLedger()

    class SignInAs(FakeSignIn):
        def check(self, authorization):
            return IDENTITY

    inner = Inner()
    app = RequestFilter(inner, rules=rules, signin=SignInAs(), ledger=ledger)
    app.ready = True
    scope = {"type": "http", "method": "POST", "path": "/v1/chat/completions", "query_string": b"",
             "headers": [(b"authorization", b"Bearer test-key"), (b"content-type", b"application/json")]}
    asyncio.run(app(scope, receive, send))
    assert sent[0]["status"] == 403 and reads == [] and inner.calls == 0
    assert ledger.refusals == [("platform-a/report-writer", "no_models_allowed", 403, None, None)]


def test_an_application_whose_list_works_out_empty_is_refused_too():
    # Allowed own models only, but its platform approves only a hosted one.
    client, inner, _, ledger = rules_client(rules_with(platform_a=("relay-model",)))
    answer = client.post("/v1/chat/completions", content=json.dumps({**CHAT, "model": "relay-model"}))
    assert answer.status_code == 403 and inner.calls == 0
    assert ledger.refusals[0][1] == "no_models_allowed"


@pytest.mark.parametrize("path", sorted(MODEL_LIST_PATHS))
def test_the_model_list_is_per_application_and_answered_here(path):
    client, inner, _, _ = rules_client()
    answer = client.get(path)
    assert answer.status_code == 200 and inner.calls == 0
    assert answer.json() == {"object": "list", "data": [
        {"id": "local-model", "object": "model", "created": 1700000000, "owned_by": "comptech-gateway"}]}
    other, inner_b, _, _ = rules_client(identity=Identity("platform-b", "report-writer"))
    assert [m["id"] for m in other.get(path).json()["data"]] == ["other-model"]
    none, _, _, _ = rules_client(rules_with({"report-writer": {"model_kinds": []}}))
    assert none.get(path).json() == {"object": "list", "data": []}


def test_model_rule_refusals_are_logged_without_body_text(capsys):
    client, _, _, _ = rules_client()
    client.post("/v1/chat/completions", content=json.dumps(
        {"model": "relay-model", "messages": [{"role": "user", "content": "CANARY-PROMPT-TEXT"}]}))
    client.post("/v1/chat/completions", content=json.dumps({**CHAT, "model": "CANARY-MODEL-NAME"}))
    err = capsys.readouterr().err
    assert "refused (403) caller=platform-a/report-writer: model rules: model_kind_not_allowed model=relay-model" in err
    assert "model rules: model_not_approved" in err
    assert "CANARY" not in err


def test_the_filter_hands_the_ledger_the_kind_and_host_from_the_rules(monkeypatch):
    # Hosted models cannot be given to an application in this step; allowed here, in memory only, to show
    # the kind is the rules' and not a fixed "own".
    from gateway.comptech import model_rules

    monkeypatch.setattr(model_rules, "KINDS_ALLOWED_NOW", frozenset({"own", "hosted"}))
    client, inner, _, ledger = rules_client(rules_with({"report-writer": {"model_kinds": ["own", "hosted"]}}))
    assert client.post("/v1/chat/completions", content=json.dumps({**CHAT, "model": "relay-model"})).status_code == 200
    assert client.post("/v1/chat/completions", content=json.dumps(CHAT)).status_code == 200
    assert ledger.started == [("relay-model", "hosted"), ("local-model", "own")]
    assert ledger.hosts == ["relay.svc:8000", "vllm:8000"]


@pytest.mark.parametrize("status", [401, 403])
def test_sign_in_refusals_are_never_recorded(status):
    class Refusing(FakeSignIn):
        def check(self, authorization):
            raise SignInError(status, "refused", IDENTITY)

    ledger = RecordingLedger()
    app = RequestFilter(Inner(), rules=RULES, signin=Refusing(), ledger=ledger)
    app.ready = True
    client = TestClient(app, headers={"authorization": "Bearer test-key", "content-type": "application/json"})
    assert client.post("/v1/chat/completions", content=json.dumps(CHAT)).status_code == status
    assert client.get("/v1/models").status_code == status
    assert ledger.refusals == []


# ----- Fable's review of the no-name build, finding 3d: the filter's wiring to the limiter and the ledger -----
class EngineErrorInner:
    """The engine answering a model call with its own error text, naming itself and the model server."""

    def __init__(self, status: int, message: str):
        self.status, self.message = status, message
        self.calls = 0

    async def __call__(self, scope, receive, send):
        self.calls += 1
        body = json.dumps({"error": {"message": self.message, "code": str(self.status)}}).encode()
        await send({"type": "http.response.start", "status": self.status, "headers": [(b"content-type", b"application/json")]})
        await send({"type": "http.response.body", "body": body, "more_body": False})


@pytest.mark.parametrize(("engine_status", "message", "answer_status", "kind"), [
    (429, "litellm.RateLimitError: http://10.0.0.7:8000 busy", 502, "model_server_refused"),
    (400, "litellm.ContextWindowExceededError: too long", 400, "context_too_long"),
    (500, "litellm.APIConnectionError: http://10.0.0.7:8000 refused", 502, "model_server_unavailable"),
])
def test_the_ledger_and_limiter_get_the_engines_status_and_the_callers(engine_status, message, answer_status, kind):
    client, _, limiter, ledger = rules_client()
    client.app.inner = inner = EngineErrorInner(engine_status, message)
    answer = client.post("/v1/chat/completions", content=json.dumps(CHAT))
    assert inner.calls == 1 and answer.status_code == answer_status
    assert "litellm" not in answer.text.lower() and "10.0.0.7" not in answer.text
    # The limiter is told the call ended, with the engine's status (limits follow the engine); the ledger gets the
    # engine's status, what the caller got when it differs, and the table's row.
    [reservation] = limiter._open.values()
    assert reservation.ended_at is not None and reservation.status == engine_status
    changed = answer_status if answer_status != engine_status else None
    assert ledger.ends == [(engine_status, changed, kind)]


def test_a_good_call_ends_with_its_own_status_and_no_error_kind():
    client, inner, limiter, ledger = rules_client()
    assert client.post("/v1/chat/completions", content=json.dumps(CHAT)).status_code == 200
    [reservation] = limiter._open.values()
    assert reservation.ended_at is not None and reservation.status == 200
    assert inner.calls == 1 and ledger.ends == [(200, None, None)]


@pytest.mark.parametrize("at_ack", [False, True])
def test_disconnect_while_keeper_writes_prevents_dispatch_and_refunds(at_ack: bool) -> None:
    import asyncio
    from collections.abc import Mapping, Sequence
    from typing import Final

    from starlette.types import Message

    from gateway.comptech.limits import Limiter, Limits
    from gateway.comptech.records import Ledger, PlatformRecords
    from tests.comptech.test_records import MemoryKeeper

    async def exercise() -> None:
        started: Final = asyncio.Event()
        release: Final = asyncio.Event()

        class BlockingKeeper(MemoryKeeper):
            async def write(self, entries: Sequence[Mapping[str, object]]) -> None:
                await super().write(entries)
                started.set()
                await release.wait()
                if at_ack and entries[0]["phase"] == "write_ahead":
                    loop: Final = asyncio.get_running_loop()
                    loop.call_soon(loop.call_soon, incoming.put_nowait, {"type": "http.disconnect"})

        class Signer(FakeSignIn):
            def default_max_tokens_for(self, caller: str) -> int:
                return 100

        keeper: Final = BlockingKeeper()
        platform: Final = PlatformRecords("platform-a", keeper, b"a" * 32, "k1", frozenset(), True, "start")
        quota: Final = Limiter(lambda app: Limits(1, 1000, 1000))
        backend: Final = Inner()
        app: Final = RequestFilter(
            backend, rules=RULES, signin=Signer(), limiter=quota, ledger=Ledger({"platform-a": platform})
        )
        app.ready = True
        incoming: Final = asyncio.Queue[Message]()
        await incoming.put({"type": "http.request", "body": json.dumps(CHAT).encode(), "more_body": False})
        scope: Final = {
            "type": "http", "path": "/v1/chat/completions", "method": "POST",
            "headers": [(b"authorization", b"Bearer test-key"), (b"content-type", b"application/json")],
        }
        sent: Final = asyncio.Queue[Message]()
        async with asyncio.timeout(2):
            task: Final = asyncio.create_task(app(scope, incoming.get, sent.put))
            await started.wait()
            if not at_ack:
                await incoming.put({"type": "http.disconnect"})
            release.set()
            await task
        assert backend.calls == 0 and sent.empty()
        assert quota.open_count() == 0
        quota.check_request(IDENTITY.name)
        quota.reserve(IDENTITY.name, 1000)
        assert await platform.drain_once() is True
        start, final = keeper.entries
        assert start["call"] == final["call"] and final["outcome"] == "refused"
        assert final["status"] == 499 and final["engine_status"] is None
        assert final["charged_minute_tokens"] == final["charged_day_tokens"] == 0
        assert start["reserved_tokens"] == final["reserved_tokens"] > 0

    asyncio.run(exercise())
