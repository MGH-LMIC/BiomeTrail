"""Minimal OpenAI-compatible chat client for the visitor's own Gemini key.

`ask_nl.route`/`narrate` call `client.chat.completions.create(model=, temperature=, messages=)` and
read `choices[0].message.content`; this provides exactly that over the standard library, so the
worker image needs no SDK. `urllib` honours `HTTPS_PROXY`, which the controller points at the
one-host egress proxy. The key travels only in the Authorization header of the provider request.
Errors never carry the provider's response text or the key: a rejected request may quote itself.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from types import SimpleNamespace

# The protected backend's default and only narration-measured Gemini model
# (`src.hyperparams_config.FLAG_DEFAULTS["EVIDENCE_GRAPH_ASK_MODEL"]`); a test pins the two equal.
ASK_MODEL = "gemini-3.1-flash-lite"
GEMINI_OPENAI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
MAX_RESPONSE_BYTES = 512 * 1024
MAX_OUTPUT_TOKENS = 4096   # bounds how long one question can hold a worker slot


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect would carry the Authorization header to wherever it points; refuse instead."""
    def redirect_request(self, *args, **kwargs):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)   # still honours HTTPS_PROXY


class ProviderError(Exception):
    """The provider refused or failed; `status` is the HTTP status (0 for transport errors)."""

    def __init__(self, status):
        super().__init__(f"provider request failed ({status})")
        self.status = status


class _Completions:
    def __init__(self, key, base_url, timeout, opener):
        self._key, self._url, self._timeout, self._open = key, base_url.rstrip("/") + "/chat/completions", timeout, opener

    def create(self, *, model, messages, temperature=0.0, **_ignored):
        body = json.dumps({"model": model, "messages": messages, "temperature": temperature,
                           "max_tokens": MAX_OUTPUT_TOKENS}).encode()
        request = urllib.request.Request(self._url, data=body, method="POST", headers={
            "Authorization": "Bearer " + self._key, "Content-Type": "application/json"})
        try:
            with self._open(request, timeout=self._timeout) as response:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as error:
            raise ProviderError(error.code) from None
        except (urllib.error.URLError, OSError, ValueError):
            raise ProviderError(0) from None
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ProviderError(0)
        try:
            content = json.loads(raw)["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError):
            raise ProviderError(0) from None
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])


class GeminiClient:
    def __init__(self, key, *, base_url=GEMINI_OPENAI_BASE_URL, timeout=25, opener=_OPENER.open):
        self.chat = SimpleNamespace(completions=_Completions(key, base_url, timeout, opener))
