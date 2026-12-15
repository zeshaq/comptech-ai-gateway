"""The engine's own settings, set inside the gateway's process, not in the image.

The engine (the LiteLLM code inside the gateway) reads several settings by fixed names that begin
``LITELLM_``: the offline settings in BRANDING.md, its mode, and the ``User-Agent`` it sends to the
model server. They used to be set in the image (``ENV`` in the Dockerfile), where ``docker inspect``
shows them. Now ``apply()`` sets them here, in the first lines of main.py, before the engine is
imported, so it reads exactly these values.

``apply()`` first keeps a copy of the environment as it came from outside (the image, Docker, the
operator). The guard judges that copy: any engine setting given from outside stops the gateway,
even one with the right value, because the engine's settings are this file's to set
(plan-no-litellm-name.md). The guard also keeps checking the live environment's exact values.

This module imports nothing of the engine.
"""

import os
from collections.abc import Mapping, MutableMapping
from types import MappingProxyType
from typing import Final

# What the model server sees as the caller's program (the engine's LITELLM_USER_AGENT setting,
# read by its HTTP client while it loads).
USER_AGENT: Final = "comptech-ai-gateway/1"

# The offline settings (BRANDING.md). The engine ignores "1" or "yes": each must be exactly "true".
OFFLINE: Final[tuple[str, ...]] = (
    "LITELLM_OFFLINE_MODE",
    "LITELLM_LOCAL_MODEL_COST_MAP",
    "LITELLM_LOCAL_BLOG_POSTS",
    "LITELLM_DISABLE_LATEST_RELEASE_CHECK",
    "LITELLM_TELEMETRY_DISABLED",
    "LITELLM_DONT_SHOW_FEEDBACK_BOX",
    "LITELLM_DISABLE_LAZY_ROUTES",
)

SETTINGS: Final[Mapping[str, str]] = MappingProxyType({
    **{name: "true" for name in OFFLINE},
    # Any value but DEV stops the engine reading a .env file (litellm/_process_defaults.py).
    "LITELLM_MODE": "PRODUCTION",
    "LITELLM_USER_AGENT": USER_AGENT,
})

# The engine's setting names all contain this, in some letter case.
ENGINE_MARK: Final = "LITELLM"

_outside: Mapping[str, str] | None = None


def apply(environ: MutableMapping[str, str] | None = None) -> Mapping[str, str]:
    """Keep a copy of the environment as given from outside, then set the engine's settings.
    Only the first call keeps the copy. Returns the copy."""
    global _outside
    env = os.environ if environ is None else environ
    if _outside is None:
        _outside = MappingProxyType(dict(env))
    for name, value in SETTINGS.items():
        env[name] = value
    return _outside


def outside() -> Mapping[str, str] | None:
    """The environment as it came from outside, or None if apply() has not run."""
    return _outside


def outside_problems(given: Mapping[str, str]) -> list[str]:
    """Engine settings given from outside. The sentence names the setting, so the operator can remove it."""
    return [
        f"{name} is set from outside the gateway. Remove it: the engine's own settings are set inside the "
        "gateway (engine_settings.py) and may not be given or changed from outside."
        for name in sorted(given)
        if ENGINE_MARK in name.upper()
    ]
