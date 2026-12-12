"""LiteLLM's custom sign-in hook (the MIT ``custom_auth`` setting): the second of two layers.

The request filter (request_filter.py) has already checked the caller's token and
put the identity in the request's ASGI scope (the record of one request passed
between layers). This hook only reads it and hands LiteLLM an ordinary,
non-admin identity named ``label/application``. With no identity there, the
call did not come through the filter, and it is refused.

The settings file names this function exactly:
    general_settings:
      custom_auth: gateway.comptech.signin_hook.user_api_key_auth
"""

from typing import Final

from fastapi import HTTPException, Request

from gateway.comptech.signin import Identity

SCOPE_KEY: Final = "comptech_identity"
RESERVATION_SCOPE_KEY: Final = "comptech_reservation"  # the limiter's number for this call (step 3)
HOOK_PATH: Final = "gateway.comptech.signin_hook.user_api_key_auth"


def identity_from_scope(scope: dict) -> Identity | None:
    state = scope.get("state")
    identity = state.get(SCOPE_KEY) if isinstance(state, dict) else None
    return identity if isinstance(identity, Identity) else None


async def user_api_key_auth(request: Request, api_key: str) -> object:
    identity = identity_from_scope(request.scope)
    if identity is None:
        raise HTTPException(status_code=401, detail="Sign in through the gateway.")
    from litellm.proxy._types import LitellmUserRoles, UserAPIKeyAuth

    return UserAPIKeyAuth(
        api_key=f"comptech-app:{identity.name}",
        token=f"comptech-app:{identity.name}",
        key_alias=identity.name,
        key_name=identity.name,
        user_id=identity.name,
        user_role=LitellmUserRoles.INTERNAL_USER,
        metadata={
            "comptech_issuer": identity.issuer_label,
            "comptech_application": identity.application,
            # LiteLLM copies this into its record of the call, where the usage recorder reads it.
            "comptech_reservation": (request.scope.get("state") or {}).get(RESERVATION_SCOPE_KEY),
        },
    )
