"""Cloudflare Access as an IDENTITY PROVIDER for the app's existing auth layer.

Why this exists — the double-login problem
Cloudflare Access verifies the user's email at the edge, before a single byte of HTML or JS reaches
them. Once that is in front, the app's own Google sign-in becomes a SECOND login for a user the

The fix is not to delete the app's auth layer. `auth.current_user()` is the single seam every gate
reads through (the whole-app middleware, `require_user`, the rate-limiter's per-user key,
`/api/auth/me`), and deleting it would take per-user identity with it: with `configured()` False,
`/api/export` (bulk provenance CSV) and `/api/ask/nl` (a paid call) go fully open, and the
rate-limiter falls back to `request.client.host` — which behind cloudflare is cloudflare's ip, so
every user on earth would share one bucket.

So Access becomes a provider *for* that seam instead. One login at the edge, and the app still holds
a verified email.

The signature is verified. THE `Cf-Access-Authenticated-User-Email` header is not trusted.
Access forwards a signed RS256 JWT (`Cf-Access-Jwt-Assertion`, and the `CF_Authorization` cookie).
It ALSO forwards a plain email header, which is trivially forged by anything that can reach the
origin — so this module never reads it. With a Cloudflare Tunnel there is no inbound port and
uvicorn binds `127.0.0.1`, which makes the practical exposure small; trusting a bare header is
nonetheless the failure that converts one tunnel misconfiguration into a total bypass, and this
project's own rule is that a gate you cannot prove is a gate you do not have.

No new dependency. `google.auth.jwt` is already installed (the Google verifier uses it) and does
RS256-against-certs; `requests` is already present for the JWKS fetch.

Measured against the documented contract, not a live request. As of 2026-08-17 `cloudflared` is
not installed here, so the claim shapes below (`aud` as a LIST, `iss` as the team URL, `public_certs`
carrying PEM) come from Cloudflare's published contract. The first thing to do once the tunnel is up
is capture one real Access-forwarded request and assert against IT — see `tests/test_cf_access.py`,
which pins the shapes so a contract drift fails loudly rather than silently admitting everyone.
"""
from __future__ import annotations

import time

from fastapi import Request

from . import envfile

_TEAM_ENV = "CF_ACCESS_TEAM_DOMAIN"
_AUD_ENV = "CF_ACCESS_AUD"

# Access sends the assertion as a header on every proxied request, and also as a cookie. The header
# is the documented primary; the cookie is the fallback for a direct browser navigation.
_HEADER = "cf-access-jwt-assertion"
_COOKIE = "CF_Authorization"

# Cloudflare rotates signing keys. 10 min is well inside the rotation window and keeps the fetch off
# the hot path — verifying a token must not mean an outbound request per API call.
_CERTS_TTL = 600.0
# Small tolerance for clock drift between Cloudflare's edge and this host.
_SKEW = 60

_certs_cache: tuple[float, dict[str, str]] | None = None


def team_domain() -> str | None:
    """The team's Access domain as a full https origin, or None.

    Accepts every shape an operator would plausibly paste — `myteam`,
    `myteam.cloudflareaccess.com`, or the full URL — because getting this subtly wrong produces a
    404 on the certs fetch, which surfaces as "nobody can sign in" rather than as a config error.
"""
    raw = envfile.resolve(_TEAM_ENV)
    if not raw:
        return None
    v = raw.strip().rstrip("/")
    if v.startswith("http://") or v.startswith("https://"):
        return "https://" + v.split("://", 1)[1]
    if "." not in v:
        v = f"{v}.cloudflareaccess.com"
    return f"https://{v}"


def aud() -> str | None:
    """The Access application's AUD tag. Without it any Access app in the team would be admitted."""
    return envfile.resolve(_AUD_ENV)


def configured() -> bool:
    """BOTH are required, and that is deliberate.

    A team domain alone verifies that Cloudflare signed the token but not WHICH application it was
    issued for, so any other Access app in the same team — including one with a laxer policy —
    would mint tokens this origin accepts. Half a configuration is not a weaker gate, it is a
    different and wrong one, so it does not count as configured.
"""
    return bool(team_domain() and aud())


def _pem_from_jwk(jwk: dict) -> str | None:
    """RSA JWK -> PEM public key. Fallback for a certs payload without `public_certs`."""
    try:
        import base64
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import rsa

        def b64u(v: str) -> int:
            pad = "=" * (-len(v) % 4)
            return int.from_bytes(base64.urlsafe_b64decode(v + pad), "big")

        pub = rsa.RSAPublicNumbers(e=b64u(jwk["e"]), n=b64u(jwk["n"])).public_key()
        return pub.public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        ).decode()
    except Exception:
        return None


def _fetch_certs() -> dict[str, str]:
    """{kid: PEM} from the team's certs endpoint. `{}` on any failure — never raises."""
    team = team_domain()
    if not team:
        return {}
    try:
        import requests
        r = requests.get(f"{team}/cdn-cgi/access/certs", timeout=5)
        r.raise_for_status()
        doc = r.json()
    except Exception:
        return {}
    out: dict[str, str] = {}
    # Preferred: Cloudflare ships ready-made PEM x509 certs keyed by kid.
    for c in doc.get("public_certs") or []:
        if c.get("kid") and c.get("cert"):
            out[c["kid"]] = c["cert"]
    # Fallback: derive from the standard JWK set, so a payload shape change does not lock everyone
    # out while still refusing to accept anything unsigned.
    if not out:
        for k in doc.get("keys") or []:
            pem = _pem_from_jwk(k) if k.get("kty") == "RSA" else None
            if k.get("kid") and pem:
                out[k["kid"]] = pem
    return out


def certs(force: bool = False) -> dict[str, str]:
    """Cached signing certs.

     A failed refresh serves the stale set rather than emptying the cache. Returning `{}` on a
    transient network blip would fail EVERY request closed — a five-second Cloudflare hiccup would
    log the whole team out. Keys rotate slowly and an old key stays valid across a rotation, so
    serving stale is both safe and the difference between a blip and an outage.
"""
    global _certs_cache
    now = time.time()
    if not force and _certs_cache and now - _certs_cache[0] < _CERTS_TTL:
        return _certs_cache[1]
    fresh = _fetch_certs()
    if fresh:
        _certs_cache = (now, fresh)
        return fresh
    return _certs_cache[1] if _certs_cache else {}


def reset_cache() -> None:
    """Test hook — the certs cache is process-global."""
    global _certs_cache
    _certs_cache = None


def _token(request: Request) -> str:
    return (request.headers.get(_HEADER) or request.cookies.get(_COOKIE) or "").strip()


def verify(token: str) -> dict | None:
    """Verify an Access JWT and return its identity. None on ANY failure — never raises.

     `audience=None` is passed to the decoder on purpose, and the aud is checked here instead.
    Cloudflare's `aud` claim is a LIST; `google.auth.jwt.decode` compares the claim by membership
    against the expected audience, so a list-valued claim never matches and every valid token would
    be rejected. Verifying it explicitly below handles both the list and string forms.
"""
    if not configured() or not token:
        return None
    try:
        from google.auth import jwt as g_jwt
    except ImportError:
        return None

    ks = certs()
    if not ks:
        return None
    try:
        payload = g_jwt.decode(token, certs=ks, verify=True, audience=None,
                               clock_skew_in_seconds=_SKEW)
    except Exception:
        # Bad signature, unknown kid, or expired. All of these are "not signed in", not a 500.
        return None

    want_aud = aud()
    claim_aud = payload.get("aud")
    auds = claim_aud if isinstance(claim_aud, (list, tuple)) else [claim_aud]
    if want_aud not in [a for a in auds if a]:
        return None

    if payload.get("iss") != team_domain():
        return None

    email = (payload.get("email") or "").strip()
    if not email:
        return None

    return {
        "email": email,
        # Access does not forward a display name or an avatar in the standard claim set, so these
        # are None rather than invented. `AuthButton` already renders an email-only chip.
        "name": None,
        "picture": None,
        # Access will not issue a token for an unverified address, and the edge policy is what
        # admitted this user in the first place.
        "email_verified": True,
    }


def identity(request: Request) -> dict | None:
    """The Access-verified user for this request, or None."""
    return verify(_token(request))


def logout_url() -> str:
    """Where the frontend sends a user to end the EDGE session.

    Origin-relative on purpose: served by Cloudflare for the Access-protected hostname, so it works
    without the frontend knowing the team domain, and it is inert when Access is not in front.
"""
    return "/cdn-cgi/access/logout"
