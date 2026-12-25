"""Client for the optional language model. Returns None when no credentials are configured."""

from __future__ import annotations

import logging
import os
from functools import lru_cache
from pathlib import Path

from .config import get_settings

log = logging.getLogger(__name__)


def credentials_available() -> bool:
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return True
    # A profile created by `ant auth login` is picked up by the SDK automatically.
    config_home = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return (config_home / "anthropic").is_dir()


@lru_cache
def _client():
    import anthropic

    return anthropic.Anthropic(max_retries=3)


def get_client():
    if not get_settings().llm_enabled or not credentials_available():
        return None
    try:
        return _client()
    except Exception as exc:
        log.warning("Could not create the language model client: %s", exc)
        return None
