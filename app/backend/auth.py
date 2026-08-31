"""Google sign-in and per-endpoint gating for the evidence-graph app.

What sign-in actually protects — and what it cannot
The graph topology cannot be protected while it is rendered client-side. ``/api/graph/full`` is
one request that every visitor's browser MUST make for the landing page to exist — measured
2026-08-07 at 20.1 MB raw / 916 KB gzip / 0.28 s — so it is one devtools copy away. Gating it would
break the landing page and buy nothing; no CDN or bot rule can hide bytes the browser already holds.

What CAN be protected is the PROVENANCE CORPUS and the PAID model calls, and that is measured
rather than assumed: the full-graph payload carries NO sentences (its link keys are edge_type,
hedged, lane, model_systems, primary_support, provenance, provenance_tier, source, strength_tier,
support, target, tier). PMID + verbatim sentence leaves only via ``/api/evidence`` (one edge at a
time) and ``/api/export`` (bulk CSV). Those are where a gate has teeth:

    /api/graph/full   topology, no sentences   open              open
    /api/evidence     one edge's sentences     tight rate limit  generous rate limit
    /api/export       BULK sentences as CSV    BLOCKED           allowed, rate-limited
    /api/ask/nl       costs money per call     BLOCKED           allowed, rate-limited

An edge rate-limiter (Cloudflare or similar) composes with this as a second layer. It is not a
substitute for it, and neither is a substitute for hiding the topology, which is not possible.

Unconfigured is a first-class state, not an error
With ``GOOGLE_CLIENT_ID`` unset, ``configured()`` is False and NOTHING is gated: every endpoint
behaves exactly as it did before this module existed. That is the normal local-development state,
and it mirrors how ``ask_nl`` already handles a missing model key — say so plainly, keep working.

SESSION MODEL
The verified Google ID token IS the session, carried in an HttpOnly cookie and re-verified against
Google's public keys on every request. No user table, no server-side session store, and no signing
secret to manage — there is no per-user state to keep yet, and inventing a store before there is
something to put in it is scope without payload.

The honest consequence, stated rather than hidden: a session lasts as long as the Google token,
about one hour, after which the user signs in again. When per-user state exists, this is the point
to revisit.
"""
from __future__ import annotations

import os
import time
from collections import defaultdict, deque

from fastapi import HTTPException, Request, Response

from . import cf_access, envfile

COOKIE = "evidence_graph_session"
_CLIENT_ID_ENV = "GOOGLE_CLIENT_ID"

# Google tokens live ~1 h; the cookie must not outlive the credential it carries.
_COOKIE_MAX_AGE = 3600


# MOVED to `envfile.py` on its third consumer (auth, ask_nl, cf_access). The name is kept as an
# alias because it is part of this module's tested surface; the behaviour is byte-for-byte the same.
_from_env_file = envfile.from_env_file


def client_id() -> str | None:
    """Resolve the OAuth client id: SHELL first, then `.env`.

     This precedence is the OPPOSITE of `ask_nl._api_key`, deliberately. That function prefers
    `.env` because a specific, measured trap exists there — the shell held a dead 39-char Gemini key
    while `.env` held a working one. No such evidence exists for this key, and inverting precedence
    without that evidence would silently break the ordinary
    `GOOGLE_CLIENT_ID=… uvicorn …` override an operator would reasonably expect to work.

     An explicitly-empty value means "OFF", and is not the same as unset.
    `GOOGLE_CLIENT_ID=""` disables sign-in for that process and does NOT fall through to `.env`.
    Without that distinction there is no way to run the app ungated once a key exists on disk —
    which broke 8 API tests the moment `.env` support landed: they assert endpoint behaviour, got a
    401 from a gate they never asked for, and had no supported way to turn it off.
"""
    raw = os.environ.get(_CLIENT_ID_ENV)
    if raw is not None:                     # present in the environment — honour it, even if empty
        return raw.strip() or None
    return _from_env_file(_CLIENT_ID_ENV) or None


def provider() -> str | None:
    """Which identity provider is active: `"cloudflare"`, `"google"`, or None.

     Cloudflare wins when both are set, and that order is the whole point. If Access is in front
    it has ALREADY verified this user's email before any byte reached them; offering a Google button
    as well is the double-login the provider split exists to remove. Google stays configured
    underneath as the fallback for local development and for any deployment not behind Access —
    keeping it costs one branch and it is already tested.

    The frontend reads this from `/api/auth/config` and renders the sign-in affordance for the
    ACTIVE provider only, rather than inferring it from `client_id` being null — which is what made
    "just hide the button" a locked-out app: `configured()` stays true, the whole-app middleware
    keeps default-denying, and `App.tsx` skips its sign-in gate because `clientId` is falsy.
"""
    if cf_access.configured():
        return "cloudflare"
    if client_id() is not None:
        return "google"
    return None


def configured() -> bool:
    """False -> auth is a NO-OP and nothing anywhere is gated.

    True if EITHER provider is configured. `provider()` says which one.
"""
    return provider() is not None


# Unprefixed on purpose. `tests/test_hyperparams_flag_registry.py` hard-fails on any
# project-prefixed flag name read in code that is not registered in
# `src/hyperparams_config.FLAG_DEFAULTS`, because that registry is the anti-scatter home for
# PIPELINE hyperparameters. An app-layer auth setting is not one, and registering it there would put
# a web-server concern in the extraction pipeline's config surface. Same reasoning `_is_https` below
# already records; same pattern as `ALLOWED_ORIGINS` in main.py, which is unprefixed for this reason.
#
# And the comment must not spell the prefixed name either. The registry scanner reads SOURCE
# TEXT, not just live reads, so naming the rejected variant in prose re-trips the gate — which is
# how this was caught twice on 2026-08-09: once for the flag, once for the comment explaining it.
_ALLOWLIST_ENV = "ALLOWED_EMAILS"


def allowlist() -> frozenset[str]:
    """Emails permitted to hold a session. Empty set means no restriction.

     The default is deliberately unrestricted, and that is not an oversight. Whether this
    ships here is the MECHANISM, off until someone turns it on — so the decision stays available
    instead of being made silently by whoever wrote the code.

     With this unset, any google account on earth that reaches the origin can sign in. That was
    measured on 2026-08-08: `verify_google_token` checked signature, issuer and the PRESENCE of an
    email, and never which email. Before any public deployment, either set this or put an
    edge-level gate (Cloudflare Access) in front — see `app/README.md` "Deploying securely".

    Format: comma- or whitespace-separated. Entries beginning with '@' are DOMAIN rules
    (`@mgh.harvard.edu` admits every address in that domain). Matching is case-insensitive because
    Google addresses are.
"""
    raw = os.environ.get(_ALLOWLIST_ENV)
    if raw is None:
        raw = _from_env_file(_ALLOWLIST_ENV) or ""
    return frozenset(t.strip().lower() for t in raw.replace(",", " ").split() if t.strip())


def _email_allowed(email: str) -> bool:
    allowed = allowlist()
    if not allowed:                      # unset -> unrestricted, by operator default
        return True
    e = (email or "").strip().lower()
    if e in allowed:
        return True
    # '@domain' entries admit the whole domain. Split on the LAST '@' so a local part containing
    # '@' (legal, though rare) cannot smuggle a domain past the check.
    _, _, domain = e.rpartition("@")
    return bool(domain) and f"@{domain}" in allowed


def verify_google_token(token: str) -> dict | None:
    """Verify a Google ID token against Google's public keys. None on any failure.

    Import is deferred so the app still starts when ``google-auth`` is absent — an unconfigured
    deployment must not fail to boot over a dependency it never uses.
"""
    cid = client_id()
    if not cid or not token:
        return None
    try:
        from google.auth.transport import requests as g_requests
        from google.oauth2 import id_token as g_id_token
    except ImportError:
        return None
    try:
        info = g_id_token.verify_oauth2_token(token, g_requests.Request(), cid)
    except Exception:
        # A bad, expired or wrong-audience token is a SIGNED-OUT user, not a server error.
        return None
    if info.get("iss") not in ("accounts.google.com", "https://accounts.google.com"):
        return None
    if not info.get("email"):
        return None
    if not _email_allowed(info["email"]):
        return None
    return {
        "email": info["email"],
        "name": info.get("name"),
        "picture": info.get("picture"),
        "email_verified": bool(info.get("email_verified")),
    }


def current_user(request: Request) -> dict | None:
    """The signed-in user, or None. Never raises — callers decide whether absence matters.

     The one identity seam. The whole-app middleware, `require_user`, the rate-limiter's per-user
    key and `/api/auth/me` all read through here, which is why adding a provider is a change to this
    function and not a rewrite of the gate.

     A missing or invalid access assertion is "not signed in", and it does not fall back to google.
    Under Access the only way to hold no valid assertion is to have reached the origin WITHOUT going
    through the edge — precisely the request that must not be admitted. Falling through to the Google
    cookie there would let anyone who can reach the origin directly re-open the door Access closed,
    which is the whole gate defeated by a convenience branch.
"""
    if not configured():
        return None
    if provider() == "cloudflare":
        user = cf_access.identity(request)
        # The edge policy already decided who may enter; `ALLOWED_EMAILS` is applied on top as a
        # second, independent list so a mis-scoped Access policy is not the only thing standing
        # between a stranger and the provenance corpus. Unset -> unrestricted, as everywhere else.
        if user and not _email_allowed(user["email"]):
            return None
        return user
    return verify_google_token(request.cookies.get(COOKIE) or "")


def _is_https(request: Request) -> bool:
    """Whether THIS request arrived over TLS.

    Derived from the request rather than an environment flag, for two reasons. It is correct by
    construction — the connection already knows — so a deployment cannot be misconfigured into
    marking cookies Secure over plain http (where the browser would silently refuse to store them)
    or failing to mark them Secure in production. And it avoids minting a `EVIDENCE_GRAPH_*` flag: this
    repo requires every such flag to be registered in `src/hyperparams_config.FLAG_DEFAULTS`
, and an app-layer transport
    detail is not a pipeline hyperparameter.

    `X-Forwarded-Proto` is honoured because behind a TLS-terminating proxy (Cloudflare, a load
    balancer) the origin connection is plain http and `url.scheme` alone would under-report.
"""
    fwd = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    return fwd == "https" or request.url.scheme == "https"


def set_session(response: Response, request: Request, token: str) -> None:
    response.set_cookie(
        COOKIE, token,
        max_age=_COOKIE_MAX_AGE,
        httponly=True,            # unreadable from JS, so an XSS cannot lift the session
        samesite="lax",
        secure=_is_https(request),
        path="/",
    )


def clear_session(response: Response) -> None:
    response.delete_cookie(COOKIE, path="/")


def require_user(request: Request) -> dict | None:
    """Gate an endpoint. A no-op when unconfigured; 401 with a usable reason otherwise."""
    if not configured():
        return None
    user = current_user(request)
    if user is None:
        raise HTTPException(
            status_code=401,
            detail="Sign in to use this. Bulk evidence export and the plain-language ask are "
                   "limited to signed-in users; the graph itself stays open.",
        )
    return user


# ── RATE LIMITING ──────────────────────────────────────────────────────────────────────────────
# In-process sliding window. Deliberately simple and deliberately NOT a security boundary: it
# bounds casual bulk harvesting of the provenance corpus, and it resets when the process does.
# A serious limiter belongs at the edge, where it can see the whole fleet.
#
# Exceeding it returns 429 with a reason. It never truncates a response silently — a short
# answer that looks complete is worse than a refusal, because the caller cannot tell it happened.
_HITS: dict[str, deque[float]] = defaultdict(deque)

# (window seconds, max requests) — signed-out is tight, signed-in is generous.
LIMITS = {
    "evidence_anon": (60, 60),
    "evidence_user": (60, 600),
    "export_user": (3600, 20),
    "nl_user": (3600, 60),
}


def _key(request: Request, user: dict | None, bucket: str) -> str:
    who = user["email"] if user else (request.client.host if request.client else "anon")
    return f"{bucket}:{who}"


def rate_limit(request: Request, user: dict | None, bucket: str) -> None:
    window, cap = LIMITS[bucket]
    now = time.time()
    q = _HITS[_key(request, user, bucket)]
    while q and now - q[0] > window:
        q.popleft()
    if len(q) >= cap:
        retry = int(window - (now - q[0])) + 1
        raise HTTPException(
            status_code=429,
            detail=f"Rate limit: {cap} requests per {window}s on this endpoint. "
                   f"Retry in ~{retry}s."
                   + ("" if user else " Signing in raises this limit substantially."),
            headers={"Retry-After": str(retry)},
        )
    q.append(now)


def reset_limits() -> None:
    """Test hook — the sliding windows are process-global."""
    _HITS.clear()
