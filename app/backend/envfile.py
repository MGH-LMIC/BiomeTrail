"""Read a single key out of the repo-root `.env`.

EXTRACTED 2026-08-17, on the third consumer. The backend is started as a bare `uvicorn` process,
app reports "not configured" while the key sits on disk. `auth.py` and `ask_nl.py` each grew their
own copy of this reader for exactly that reason; `cf_access.py` would have been the third, which is
where duplication stops being cheaper than a shared function.

`ask_nl._api_key` is deliberately NOT migrated here, and that is not an oversight. It prefers
`.env` OVER the shell because a specific measured trap exists there — the shell held a dead 39-char
Gemini key while `.env` held a working one. Its precedence is the opposite of every other consumer's,
so folding it in would either break it or force a flag onto this function. One caller with a
different rule is not the same concern.
"""
from __future__ import annotations

import pathlib
import re

_ENV_PATH = pathlib.Path(__file__).resolve().parents[2] / ".env"


def from_env_file(name: str) -> str:
    """The value for `name`, or "" when the file or the key is absent. Never raises."""
    if not _ENV_PATH.exists():
        return ""
    try:
        for ln in _ENV_PATH.read_text().splitlines():
            m = re.match(rf"\s*(?:export\s+)?{re.escape(name)}\s*=\s*(.*?)\s*$", ln)
            if m:
                return m.group(1).strip().strip('"').strip("'")
    except OSError:
        return ""
    return ""


def resolve(name: str) -> str | None:
    """SHELL first, then `.env`. `None` when unset anywhere.

     An explicitly-empty shell value means "OFF" and does not fall through to `.env`.
    Without that distinction there is no way to run the app ungated once a key exists on disk —
    which broke 8 API tests the moment `.env` support landed for `GOOGLE_CLIENT_ID`. Every consumer
    of this function inherits that semantics, so `FOO= uvicorn …` disables `FOO` uniformly.
"""
    import os
    raw = os.environ.get(name)
    if raw is not None:                     # present in the environment — honour it, even if empty
        return raw.strip() or None
    return from_env_file(name) or None
