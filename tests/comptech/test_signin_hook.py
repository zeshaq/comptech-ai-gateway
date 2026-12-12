"""Unit tests for gateway/comptech/signin_hook.py that need no LiteLLM. The full hook is tested in the image."""

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from gateway.comptech.signin import Identity
from gateway.comptech.signin_hook import SCOPE_KEY, identity_from_scope, user_api_key_auth


def test_identity_from_scope():
    identity = Identity("platform-a", "report-writer")
    assert identity_from_scope({"state": {SCOPE_KEY: identity}}) == identity
    for scope in ({}, {"state": None}, {"state": {}}, {"state": {SCOPE_KEY: "platform-a/report-writer"}}):
        assert identity_from_scope(scope) is None


def test_hook_refuses_a_call_that_skipped_the_filter():
    request = SimpleNamespace(scope={"state": {}})
    with pytest.raises(HTTPException) as e:
        asyncio.run(user_api_key_auth(request, "anything"))
    assert e.value.status_code == 401
