"""Evidence-graph Spine Explorer — FastAPI backend over live Neo4j.

Deliverable #1's API layer: the 6 canonical spine traversals + node search + evidence drill-down
(PMID -> verbatim sentence) + TWO orthogonal, deliberately-separated filters on /api/graph:
  - ``model_systems=`` — DESCRIPTIVE study-type tags (human/mouse/in-vitro), src/evidence_level.py;
  - ``evidence=`` — the CREDIBILITY axis: strength_tier (src/study_quality.py, prestige-free) and/or
    citation provenance (``primary``), exposed via GET /api/evidence-levels. This is NOT the old
    descriptive-tag ranking (removed in b6c1db6 for conflating model-system with reliability); it
    keys on the real strength score + the P2 primary/secondary tag, so a clinician can ask for
    e.g. moderate+ strength or primary-evidence-only without inflating credibility.
Wraps the read-only Cypher in src/spine_graph_queries.py; every relationship carries
ev_pmids[]/ev_sentences[] so the drill-down returns the cited source span, never an LLM paraphrase.

Run:  NEO4J_PASSWORD=… uvicorn app.backend.main:app --reload --port 8000
Env:  NEO4J_URI (default neo4j://localhost:7688), NEO4J_USER (neo4j), NEO4J_PASSWORD
       7688, NOT 7687 — this line said 7687 until 2026-08-13 while the code below has defaulted to
      7688 since 2026-08-06. Two containers existed: `neo4j` on 7687 held a 2,314-paper DEMO
      graph, `neo4j` on 7688 holds the real one. A stale default in the module header is
      exactly how someone points the app at the demo graph and reads it as the product (§2a-bis).
"""
from __future__ import annotations
import os
import re
import sys
from pathlib import Path

from collections import Counter

from fastapi import Body, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from src import spine_graph_queries as q  # noqa: E402  (read-only Cypher builders)
from src.evidence_level import MODEL_SYSTEM_TAGS  # noqa: E402
from src.study_quality import STRENGTH_TIERS  # noqa: E402
from src.evidence_conflict import NEGATIVE_EDGE, POSITIVE_EDGE  # noqa: E402
from src import class_resolution as cls_res  # noqa: E402  (multi-label node class resolution)
from app.backend import auth  # noqa: E402  (sign-in + per-endpoint gating; no-op when unconfigured)
from app.backend import envfile  # noqa: E402  (shell-first, then repo `.env`; see driver())
from app.backend import cf_access  # noqa: E402  (edge identity; only for `logout_url` + the CSP)
from app.backend import entity_resolution  # noqa: E402  (instrumented, disclosing name resolution)

# T8 (domino C-4): default-OFF switch (same env var as the loader) that surfaces cross-paper
# contradictions on the signed Outcome lanes — both signs of a contradicted (src,dst) pair are
# co-returned (LIMIT aggregates per pair, never splits one) and each link carries `contradicted` +
# `net_support`. Off by default -> the /api/graph output is the pre-T8 legacy shape.
_CONFLICT_SURFACING_ENV = "EVIDENCE_GRAPH_CONFLICT_SURFACING"
_TRUTHY = {"1", "true", "on", "yes"}


def _conflict_surfacing_enabled() -> bool:
    return os.environ.get(_CONFLICT_SURFACING_ENV, "").strip().lower() in _TRUTHY


def _support_of(link: dict) -> int:
    try:
        return int(link.get("support") or 1)
    except (TypeError, ValueError):
        return 1


def _surface_contradictions(links: list[dict]) -> list[dict]:
    """Aggregate the returned signed links per (source, target) and stamp each one's ``contradicted``
    flag + ``net_support`` (this sign's support minus the opposing sign's). A loader-stamped
    ``net_support`` (graph-global distinct-PMID basis) is PREFERRED when present on the link; otherwise
    it is computed from the returned rows' support counts (so the app surfaces contradictions even on a
    graph built before the loader flag was flipped). Descriptive only — never drops a link. Mutates
    and returns ``links``."""
    buckets: dict[tuple, dict[str, list]] = {}
    for lk in links:
        et = lk.get("edge_type")
        if et in (POSITIVE_EDGE, NEGATIVE_EDGE):
            buckets.setdefault((lk.get("source"), lk.get("target")),
                               {POSITIVE_EDGE: [], NEGATIVE_EDGE: []})[et].append(lk)
    for (_src, _dst), signs in buckets.items():
        pos, neg = signs[POSITIVE_EDGE], signs[NEGATIVE_EDGE]
        contradicted = bool(pos) and bool(neg)
        pos_support = sum(_support_of(lk) for lk in pos)
        neg_support = sum(_support_of(lk) for lk in neg)
        for lk in pos:
            lk["contradicted"] = contradicted or bool(lk.get("contradicted"))
            if lk.get("net_support") is None:
                lk["net_support"] = pos_support - neg_support
        for lk in neg:
            lk["contradicted"] = contradicted or bool(lk.get("contradicted"))
            if lk.get("net_support") is None:
                lk["net_support"] = neg_support - pos_support
    return links


app = FastAPI(title="BiomeTrail Spine Explorer API", version="0.1.0")
# GZIP FIRST. `/api/graph/full` is 24.3 MB after the enzyme merge — 81,570 links —
# and profiling shows the payload is ENTIRELY short repeated strings (lane 15.4%, source+target
# 23%, edge_type 13.5%, model_systems/tier/provenance_tier/strength_tier the rest; no sentences).
# That is the best case for gzip and the wrong case for trimming fields: dropping a field loses
# information, compressing it loses nothing. Added when the merged graph made the browser lag.
app.add_middleware(GZipMiddleware, minimum_size=1024)
# ── CORS ───────────────────────────────────────────────────────────────────────────────────────
# `allow_origins=["*"]` was wrong on two counts once sign-in landed.
#
#   1. It let ANY website script the API from a visitor's browser.
#   2. The CORS spec forbids wildcard origins together with credentials, so a cookie-authenticated
#      app CANNOT use `*` — the browser rejects the combination. It was silently incorrect the
#      moment the session cookie existed.
#
# An explicit list, default-deny. In both dev and production the frontend is SAME-ORIGIN (Vite
# proxies /api in dev; a reverse proxy serves both in production), so this list exists for
# development conveniences and should stay short. `ALLOWED_ORIGINS` is deliberately NOT a
# `EVIDENCE_GRAPH_*` name — that namespace is the pipeline hyperparameter registry
# , and this is app-layer deployment config, like
# NEO4J_URI and GOOGLE_CLIENT_ID.
_DEFAULT_ORIGINS = "http://localhost:5273,http://127.0.0.1:5273"
_ALLOWED_ORIGINS = [
    o.strip() for o in os.environ.get("ALLOWED_ORIGINS", _DEFAULT_ORIGINS).split(",") if o.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_ALLOWED_ORIGINS,
    allow_credentials=True,          # the session cookie must survive a cross-origin XHR
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type"],
)


# ── content security policy ────────────────────────────────────────────────────────────────────
#
# What this actually defends. The app renders three kinds of text it did not author: verbatim
# SENTENCES lifted from published papers, entity names from the mirror, and a NARRATION written by
# Gemini. The first is the real threat surface — an adversarial or simply malformed paper is
# attacker-influenced input that we quote by design, and quoting it verbatim is the product.
#
# The first line of defence is already structural: `Markdown.tsx` builds React elements and there is
# NO `dangerouslySetInnerHTML` anywhere in `app/frontend/src` (verified 2026-08-15), so injected
# markup is displayed as text rather than parsed. This header is the SECOND line — it assumes that
# defence could one day fail and makes the payoff worthless: with `default-src`/`connect-src` pinned
# to 'self', injected script cannot POST the graph, the session, or anything else to an origin we do
# not control. Exfiltration, not execution, is the thing worth blocking, because the session cookie
# is already HttpOnly and cannot be read by script at all.
#
# Every external origin here is earned, and there is exactly one: Google Identity Services.
# `accounts.google.com` serves the GSI script, and signs-in through an iframe + popup, so it needs
# script-src / frame-src / connect-src. `*.googleusercontent.com` is the avatar `AuthButton` renders
# from `me.user.picture`. `identifiers.org` and `pubmed.ncbi.nlm.nih.gov` are NOT listed and must not
# be: they are `<a href>` targets, and CSP does not govern navigation — adding them would widen the
# policy for nothing. `resolver.api.identifiers.org` appears only in a comment; nothing fetches it.
#
# `style-src 'unsafe-inline'` is required and is not the hole it looks like. `index.html` carries
# the whole design-token block as an inline <style>. React's `style={{...}}` prop is NOT the reason —
# that writes through CSSOM, which style-src does not govern. Script stays strictly allow-listed,
# which is where injection would actually pay.
#
# And the google origins are dropped when google is not the provider. Under
# Cloudflare Access the GSI script is never loaded and no avatar is ever fetched, so those four
# entries stop being earned — and a CSP that permits an origin nothing uses is exactly the widening
# the comment above forbids. It is computed per request rather than pinned at import because
# `provider()` reads the environment, which tests monkeypatch; a module-level constant would freeze
# whichever provider happened to be configured when the module was first imported.
_GOOGLE_CSP = {
    "script-src": " https://accounts.google.com",
    "img-src": " https://*.googleusercontent.com https://accounts.google.com",
    "connect-src": " https://accounts.google.com",
    "frame-src": " https://accounts.google.com",
}


def _csp() -> str:
    google = auth.provider() != "cloudflare"

    def g(directive: str) -> str:
        return _GOOGLE_CSP[directive] if google else ""

    return "; ".join([
        "default-src 'self'",
        f"script-src 'self'{g('script-src')}",
        "style-src 'self' 'unsafe-inline'",
        f"img-src 'self' data:{g('img-src')}",
        "font-src 'self' data:",
        f"connect-src 'self'{g('connect-src')}",
        # With no Google flow there is no third-party frame at all, so the directive collapses to a
        # deny rather than being omitted — omitting it would fall back to `default-src 'self'`,
        # which still ALLOWS a same-origin frame. `'none'` is strictly tighter.
        "frame-src" + (_GOOGLE_CSP["frame-src"] if google else " 'none'"),
        "frame-ancestors 'none'",     # belt-and-braces with X-Frame-Options: DENY
        "base-uri 'none'",            # blocks <base> injection re-pointing every relative URL
        "object-src 'none'",
        "form-action 'self'",         # an injected <form> cannot post the page anywhere else
    ])


def _require_https() -> bool:
    """Is this process serving a TLS-terminated origin?

     UNPREFIXED, for the reason `auth.py` already records for `ALLOWED_EMAILS`: this is a
    web-server concern, and `src/hyperparams_config.FLAG_DEFAULTS` is the anti-scatter home for
    PIPELINE hyperparameters. Registering a deployment flag there would put a serving concern in the
    extraction pipeline's config surface, and `tests/test_hyperparams_flag_registry.py` exists to
    keep those apart.
"""
    return os.environ.get("REQUIRE_HTTPS", "").strip().lower() in {"1", "true", "yes", "on"}


@app.middleware("http")
async def _security_headers(request: Request, call_next):
    """Response hardening. Cheap, and none of it was present before.

    `Strict-Transport-Security` is sent ONLY over TLS: emitting it over plain http is ignored by
    browsers by spec, and emitting it from a localhost dev server would pin the developer's browser
    to https://localhost for a year — a self-inflicted outage that is tedious to undo.

     `Cross-Origin-Opener-Policy` is set to `same-origin-allow-popups`, NOT `same-origin`.
    Google Identity Services opens its consent flow in a popup and needs the opener handle back;
    the stricter value silently breaks sign-in.
"""
    # ── HTTPS ENFORCEMENT ──────────────────────────────────────────────────────────────────────
    #
    # Off by default and on in production, because those are genuinely different environments and
    # a single setting cannot serve both. Local development speaks plain http on loopback, where
    # there is no path to sniff; a deployed origin speaks https or it leaks the session cookie —
    # which is a Google ID token an interceptor can replay to impersonate the user. Encryption in
    # transit is the only thing that stops that; nothing at the application layer substitutes.
    #
    # Set `REQUIRE_HTTPS=1` on the deployed origin. Every plain-http request is then answered with a
    # 308 to the https URL instead of being served.
    #
    # 308, NOT 301/302. A 308 preserves the METHOD and BODY, so a POST to `/api/auth/session`
    # redirects as a POST. A 302 would silently downgrade it to GET, the sign-in would fail with no
    # error that names the cause, and the redirect would look innocent in the logs.
    #
    # `_is_https` READS `X-Forwarded-Proto`, which is what makes this work behind the Cloudflare
    # Tunnel the deploy checklist recommends: TLS terminates at the edge and the origin sees plain
    # http with the header set. Without honouring the header this would redirect-loop forever behind
    # any terminating proxy — the standard way this control gets shipped broken.
    #
    # Health is exempt. An orchestrator probing `/api/health` over loopback must not be answered
    # with a redirect to a hostname it cannot resolve.
    if _require_https() and not auth._is_https(request) and request.url.path != "/api/health":
        return RedirectResponse(
            str(request.url.replace(scheme="https")), status_code=308)

    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin-allow-popups")
    response.headers.setdefault("Content-Security-Policy", _csp())
    # HSTS is emitted over TLS, and ALSO whenever enforcement is on — under `REQUIRE_HTTPS` the
    # only responses that reach here are already https (the redirect above returns early), so the
    # header is never sent over plain http, which browsers ignore by spec anyway.
    if auth._is_https(request) or _require_https():
        response.headers.setdefault(
            "Strict-Transport-Security", "max-age=63072000; includeSubDomains")
    _set_cache_control(request, response)
    return response


# ── SPA cache policy ───────────────────────────────────────────────────────────────────────────
# OPERATOR-REPORTED 2026-08-18: the deployment origin rendered the graph only after cmd+shift+r; a plain
# cmd+r showed nothing. That reads as "the app is broken", which is worse than being slow.
#
# ROOT CAUSE — a MISSING header, not a bug in any code path. Starlette's StaticFiles emits `etag`
# and `last-modified` and NO `Cache-Control`. A response with validators but no explicit freshness
# is subject to HEURISTIC caching (RFC 9111 §4.2.2): the browser may reuse it WITHOUT revalidating,
# commonly for ~10% of its age since Last-Modified. So a soft reload served `index.html` from cache,
# and that stale document names the PREVIOUS content-hashed bundle. `scripts/deploy_dist.sh` syncs
# with `--delete` (added deliberately, to stop orphaned bundles accumulating), so the bundle the
# cached HTML asks for is gone -> 404 -> the SPA never boots. A hard reload sends
# `Cache-Control: no-cache` on the REQUEST, revalidates, gets the current HTML, and works. That
# asymmetry is the whole symptom, and it is exactly what the two rules below remove.
#
# RULE SHAPE — POSITIVE SYSTEM, named before choosing it. Long-lived caching is ALLOWED ONLY for
# filenames carrying a content hash; everything else must revalidate. Default-deny is right here
# because the errors are asymmetric in the same way this project's gate rulings are: a wrongly
# long-cached document is invisible, persistent, and looks like a broken site, while a wrongly
# revalidated one costs a 304 round-trip. `/api/` is left untouched — it is not part of the
# reported defect and its caching has not been measured.
_HASHED_ASSET = re.compile(
    r"/assets/[^/]+-[A-Za-z0-9_-]{8,}\.(?:js|mjs|css|woff2?|ttf|png|svg|jpe?g|gif|webp|map)$")


def _set_cache_control(request, response) -> None:
    """`no-cache` means "you may store it, but revalidate before use" — with the ETag StaticFiles
    already sends, a normal reload costs one 304 and never a stale boot. It is NOT `no-store`,
    which would forbid storing and re-download the document every time."""
    if request.url.path.startswith("/api/"):
        # Identity is never cacheable, and it was leaving here with no directives at all.
        # `/api/auth/me` and `/api/auth/config` returned 200 with no `Cache-Control`, no `ETag` and
        # no `Last-Modified`. A browser will usually decline to cache that, but an intermediary is
        # under no such obligation — and this app is served through Cloudflare Access, where a
        # cached `signed_in:false` would raise the sign-in gate over a live session, and a cached
        # `signed_in:true` would render a full UI whose every data call then 401s. Both clear on a
        # reload, which is what makes the class so hard to report: it looks random.
        #
        # `no-store` rather than `no-cache`: there is no validator to revalidate against, so
        # "revalidate before use" would have nothing to ask about.
        #
        # DATA endpoints are deliberately NOT given a directive here. `/api/graph/full` is ~6.7 MB
        # and a browser reusing it across a soft reload is the behaviour we want; forbidding it
        # would make every reload re-download the payload and would make the app FEEL like the
        # thing this comment is about.
        if request.url.path.startswith("/api/auth/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return
    if _HASHED_ASSET.search(request.url.path):
        # Safe precisely BECAUSE the name changes when the bytes change: a new build is a new URL,
        # so an immutable entry can never shadow it.
        response.headers.setdefault("Cache-Control", "public, max-age=31536000, immutable")
    else:
        response.headers.setdefault("Cache-Control", "no-cache")

# ── whole-app sign-in gate ─────────────────────────────────────────────────────────────────────
#
# This SUPERSEDES the earlier additive-sign-in design, in which the topology stayed open because a
# client-rendered graph cannot be hidden from the person rendering it. That reasoning still holds
# for an AUTHENTICATED user — anyone signed in can copy what their browser receives — but it never
# argued the graph should be reachable ANONYMOUSLY. Gating every route collapses the exposed
# surface from "the whole internet" to "accounts you allow", which is the decision that was
# actually available.
#
# Enforced as MIDDLEWARE, not per-route, deliberately: a per-route decorator protects exactly the
# routes someone remembered to decorate, and the next endpoint added is unprotected by default.
# This is a default-DENY positive system — the allow-list below is the complete set of routes
# reachable signed-out, and anything new is gated until it is consciously added here.
_PUBLIC_PATHS = frozenset({
    "/api/health",          # liveness for a load balancer
    "/api/auth/config",     # the client must learn whether sign-in is even configured
    "/api/auth/me",         # "am I signed in?" must be answerable while signed out
    "/api/auth/session",    # the sign-in / sign-out endpoint itself
})


@app.middleware("http")
async def _require_sign_in(request: Request, call_next):
    path = request.url.path
    if (auth.configured()
            and path.startswith("/api/")
            and path not in _PUBLIC_PATHS
            and request.method != "OPTIONS"          # never gate the CORS preflight
            and auth.current_user(request) is None):
        return JSONResponse(
            status_code=401,
            content={"detail": "Sign in to view this graph.", "reason": "auth_required"},
        )
    return await call_next(request)

# --- The 6 canonical traversals (mirror scripts/spine_traversals.cypher) ------------------------
TRAVERSALS = [
    {"id": "scfa_chain", "name": "SCFA spine — short-chain fatty acid → receptor → pathway",
     "desc": "Spines whose metabolite is a short-chain fatty acid (SCFAs, butyrate, acetate, "
             "propionate and their acid forms), ranked by summed per-edge paper corroboration. "
             " RENAMED 2026-08-15. It previously read 'SCFA → FFAR → GLP-1 (PoC chain)' and "
             "restricted NEITHER the metabolite nor the receptor — it shared one query with "
             "four_hop and hub_chain and all three returned byte-identical graphs. The SCFA "
             "restriction is now real; the receptor is NOT constrained to FFAR, because the served "
             "SCFA spines reach AhR, GPR109A, FFAR2, GPR41 and others, and naming one family would "
             "misdescribe the result."},
    {"id": "four_hop", "name": "Any 4-hop spine, ranked by evidence (≥2 papers per hop)",
     "desc": "Microbe→Metabolite→Receptor→Pathway chains in which EVERY hop rests on at least two "
             "distinct papers, ordered by summed per-edge support. The ordering is REAL as of "
             "2026-08-15; before that this query carried no ORDER BY and 'ranked by evidence' "
             "described nothing. The ≥2 bound is disclosed, not silent: the unbounded path space "
             "is 28,085,818 chains and ranking all of them took 68.7s, versus 4,374,291 chains "
             "(15.57%) and 10.9s under the bound. This is the TRAVERSAL's own performance bound and "
             "no longer mirrors the full-graph default, which reverted to 1 on 2026-08-16. "
             "defaults to. Single-paper spines remain reachable in the full graph.",
     "bound_note": "every hop support>=2; 15.57% of the 28.1M-path space"},
    {"id": "densest_hub", "name": "Densest metabolite hubs",
     "desc": "Metabolites with the most producer microbes × downstream receptors."},
    {"id": "hub_chain", "name": "4-hop through the densest hub",
     "desc": "Full spines routed through the single most-connected metabolite. The hub is COMPUTED "
             "per request from current degree, never pinned to a name, so a bake that reorders the "
             "hubs cannot leave this describing the wrong molecule."},
    {"id": "microbe_outcome", "name": "Microbe ⇄ Outcome (signed associations)",
     "desc": "Direct signed associations between a microbe and a multi-system outcome. "
             " ADMITTED AS A PRODUCTION LANE 2026-08-15, reversing an earlier exclusion — this "
             "entry previously announced itself as EMPTY BY DESIGN while the query returned 921 "
             "nodes and 1,200 links. It is the largest lane in the served graph at 63,402 edges "
             "(39.1% of all relationships), and it is what lets a direct microbe↔disease question "
             "resolve to cited evidence instead of a refusal. It remains the head-to-head "
             "EVALUATION venue against MINERVA (Brief Bioinform 2025), which covers the same lane "
             "at 66,444 signed edges and to which 92.9% of these microbes join on NCBITaxon — so "
             "this lane is quoted as REACH, never as novel coverage."},
    {"id": "outcome_evidence", "name": "Outcome → cited mechanism",
     "desc": "For a chosen outcome, the metabolite/receptor mechanism with PMID + sentence."},
    {"id": "enzyme_conversion", "name": "Microbe → Enzyme → Metabolite",
     "desc": "The microbial enzyme lane: a microbe ENCODES an enzyme that CATALYZES a metabolite "
             "(BSH → bile acids, tryptophanase → indole, β-glucuronidase → SN-38G). "
             "SERVED as of 2026-08-04: 11,074 ENCODES + 818 CATALYZES over 1,812 Enzyme nodes. "
             " QUALITY IS MEASURED AND NON-ZERO — surface mis-binding 18.33% [10.56, 29.92] "
             "(row-weighted, blind n=60, decoys 15/15), AFTER a 318-pair deny list removed 7,788 "
             "rows. A further 16.48% of rows are class/member cases only sentence scope can "
             "resolve. Every enzyme edge carries this in its `lane_quality` field. This rate is "
             "NEVER pooled with the cytokine lanes, which measured 0.0% [0.00, 6.02].",
     "quality_note": "enzyme lanes: 18.33% [10.56, 29.92] mis-binding, post-deny, row-weighted — "
                     "see lane_quality on each edge; not comparable to cytokine 0.0%"},
]

# Shared RETURN tail for the spine traversals. Extracted 2026-08-15 when splitting four_hop /
# scfa_chain / hub_chain into three real queries: the tail was already duplicated verbatim, and
# three more copies would have guaranteed they drift apart. Every branch using it returns the SAME
# row shape, which is what `_rows_to_graph` downstream assumes.
_SPINE_RETURN = (
    "RETURN s.name AS src, s.id AS src_id, [l IN labels(s) WHERE l<>'Entity'] AS src_label, "
    "t.name AS dst, t.id AS dst_id, [l IN labels(t) WHERE l<>'Entity'] AS dst_label, "
    "type(r) AS et, r.model_systems AS model_systems, "
    "r.strength_tier AS strength_tier, r.support AS support, "
    "r.provenance AS provenance, r.primary_support AS primary_support"
)

# Short-chain fatty-acid surfaces as they are actually named in the served graph, measured
# 2026-08-15 by counting spine paths per metabolite name. Both the salt and the acid form appear
# and they are DIFFERENT nodes, so both must be listed or the lane silently halves.
# `tests/test_traversal_distinctness.py` fails if this list stops matching anything.
# Chains kept per metabolite in `four_hop`, so one dominant hub cannot fill the whole view.
# See the comment at the four_hop branch for the collapse this prevents.
_FOUR_HOP_PER_METABOLITE = 40

_SCFA_NAMES = [
    "scfas", "scfa", "short-chain fatty acids", "short chain fatty acids",
    "butyrate", "butyric acid", "acetate", "acetic acid",
    "propionate", "propionic acid", "valerate", "valeric acid",
]

_driver = None


def _container_password() -> str:
    """LOCAL-DEV fallback: recover the password from a RUNNING neo4j container's NEO4J_AUTH
    (value used, never logged). Production sets NEO4J_PASSWORD in the environment.

     IT INSPECTS `neo4j` and requires it to be **RUNNING**, and both halves are fixes
    for the same measured failure.

    This asked for `neo4j` — the container retired on 2026-08-06 when 7687 was stopped. That
    container was STOPPED, not removed, and `docker inspect` reads stopped containers perfectly well,
    so this returned the DEMO graph's password and handed it to a driver pointed at v2. The result
    was `AuthError` on every query, from a fallback whose entire job is to avoid that.

     It is the same silent-wrong-generation shape the `driver` comment below already documents,
    and it survived that correction because only the URI default was fixed — the password fallback
    beside it kept naming the retired container. A pin moved and the code that referenced it did not
    move with it.

    It stayed invisible because the live service is launched from a shell that exports
    `NEO4J_PASSWORD`, so this path never ran there. A bare `uvicorn app.backend.main:app` on this
    machine — the documented dev command — could not reach the graph at all.

    Requiring `State.Running` means a future rename fails LOUDLY (no password, explicit 503) instead
    of authenticating against the wrong generation of the data.
"""
    import json
    import subprocess
    try:
        out = subprocess.run(["docker", "inspect", "neo4j"],
                             capture_output=True, text=True, timeout=5).stdout
        info = json.loads(out)[0]
        if not info.get("State", {}).get("Running"):
            return ""
        env = info["Config"]["Env"]
        auth = next((e.split("=", 1)[1] for e in env if e.startswith("NEO4J_AUTH=")), "")
        return auth.split("/", 1)[1] if "/" in auth else ""
    except Exception:  # noqa: BLE001
        return ""


def driver():
    global _driver
    if _driver is None:
        try:
            from neo4j import GraphDatabase
        except ImportError as e:  # pragma: no cover
            raise HTTPException(503, "neo4j driver not installed (pip install neo4j)") from e
        # DEFAULT IS 7688, NOT 7687. Two containers existed:
        # `neo4j` on 7687 held a 2,314-paper DEMO graph, `neo4j` on 7688 holds the
        # real one (80,376 papers). The default pointed at the DEMO, and the live service only served
        # the real graph because its launch shell happened to export NEO4J_URI. Restarting the app
        # without that export would have silently served a 35x smaller graph with no error — the
        # same silent-wrong-generation shape as the retired POOL_* constants and CORPUS_FULLTEXT.
        # 7687 was stopped 2026-08-06 (0 connected clients), so a stale override now fails LOUDLY.
        uri = os.environ.get("NEO4J_URI", "neo4j://localhost:7688")
        user = os.environ.get("NEO4J_USER", "neo4j")
        # `.env` is consulted before the container fallback. This read
        # `os.environ.get(...) or _container_password()`, skipping the repo `.env` entirely — which
        # is the exact gap `envfile.py` was extracted to close, and its header states the reason:
        # the backend runs as a bare `uvicorn` process, which does NOT load `.env`, so a value the
        # operator put on disk is invisible. `NEO4J_PASSWORD` was the one consumer still reading the
        # shell alone, so the documented dev launch fell through to a docker fallback that was
        # itself pointed at the retired container (see `_container_password`). Two independent
        # defects on one path; `.env` now works here as it does for every other key.
        # `resolve` keeps shell-first precedence, so an explicit override still wins.
        pw = envfile.resolve("NEO4J_PASSWORD") or _container_password()
        if not pw:
            raise HTTPException(503, "NEO4J_PASSWORD not set (and no local neo4j container)")
        _driver = GraphDatabase.driver(uri, auth=(user, pw))
    return _driver


# Class fields that used to be `labels(n)[0]` and now arrive as LISTS. Collapsing them happens
# in ONE place — `run()` — so no call site can forget, which is the failure mode that put a
# non-deterministic read on 20 query sites in the first place. See src/class_resolution.py.
_CLASS_PAIRS = (("src_label", "dst_label"), ("src_c", "dst_c"), ("src_class", "dst_class"),
                ("upstream_class", "mechanism_class"))
_CLASS_SINGLES = ("label", "entity_class")


def _collapse_classes(row: dict) -> dict:
    """Resolve list-valued class fields to one class each, using the edge type where present."""
    et = row.get("et") or row.get("edge_type")
    for a, b in _CLASS_PAIRS:
        if a in row or b in row:
            sa, sb, amb = cls_res.resolve_pair(row.get(a), et, row.get(b))
            if a in row:
                row[a] = sa
            if b in row:
                row[b] = sb
            if amb:
                # surfaced, never silent — a caller that cares can see the coin flip we did not take
                row["class_ambiguous"] = True
    for k in _CLASS_SINGLES:
        if k in row:
            # `primary_class` is the ADJUDICATED answer for the context-free case (2026-08-13
            # TIER-3, 4 blind judges). Absent on nodes the adjudication never covered, where
            # resolve_single falls back to sorted-first exactly as before.
            row[k] = cls_res.resolve_single(row[k], row.get("primary_class"))
    return row


def run(cypher: str, params: dict) -> list[dict]:
    q.assert_read_only(cypher)  # defense-in-depth: never execute a write from the API
    try:
        with driver().session() as s:
            return [_collapse_classes(r.data()) for r in s.run(cypher, **params)]
    except HTTPException:
        raise
    except Exception as e:  # pragma: no cover — surface DB/connection errors as 503
        raise HTTPException(503, f"Neo4j query failed: {type(e).__name__}: {e}") from e


def _passes_model_system(edge_tags, wanted: set[str]) -> bool:
    """Edge passes the filter if any of its model-system tags is wanted (empty filter = all)."""
    return not wanted or bool(set(edge_tags or ["N/A"]) & wanted)


def _passes_evidence(
    strength_tier: str | None,
    provenance: str | None,
    wanted_tiers: set[str],
    want_primary_only: bool,
) -> bool:
    """Edge passes the evidence filter when ALL active sub-filters are satisfied.

    - wanted_tiers non-empty  => edge's strength_tier must be in wanted_tiers.
    - want_primary_only True  => edge's provenance must equal 'primary'.
    - Empty / False sub-filter => sub-filter is a no-op (passes all).
"""
    if wanted_tiers and strength_tier not in wanted_tiers:
        return False
    if want_primary_only and provenance != "primary":
        return False
    return True


@app.get("/api/health")
def health() -> dict:
    return {"ok": True}


# ── AUTH ───────────────────────────────────────────────────────────────────────────────────────
# See app/backend/auth.py for WHY the topology stays open and only the provenance corpus and paid
# calls are gated. With GOOGLE_CLIENT_ID unset every route below reports "not configured" and
# nothing anywhere is gated — the normal local-development state, not an error.
@app.get("/api/auth/config")
def auth_config() -> dict:
    """What the client needs to render the RIGHT sign-in affordance — or none at all.

     `provider` is what the frontend switches on, not `client_id`. Inferring "no Google button"
    from a null client id is what makes the app lock itself out: `configured()` stays true, the
    whole-app middleware keeps default-denying every `/api/` path, and `App.tsx`'s sign-in gate is
    skipped because its condition requires a truthy `clientId`. The user gets a rendered app in
    which every request 401s. An explicit provider removes the inference.

    `client_id` is null under Cloudflare because there is no Google flow to configure; the Google
    Identity script is then never loaded and its CSP origins are dropped (see `_CSP`).
"""
    p = auth.provider()
    return {
        "configured": auth.configured(),
        "provider": p,
        "client_id": auth.client_id() if p == "google" else None,
        # Ending an EDGE session is a Cloudflare navigation, not an API call this server can make.
        "logout_url": cf_access.logout_url() if p == "cloudflare" else None,
    }


@app.get("/api/auth/me")
def auth_me(request: Request) -> dict:
    user = auth.current_user(request)
    return {"signed_in": user is not None, "user": user, "configured": auth.configured()}


@app.post("/api/auth/session")
def auth_sign_in(response: Response, request: Request,
                 credential: str = Body(..., embed=True)) -> dict:
    """Exchange a Google ID token for an HttpOnly session cookie."""
    if not auth.configured():
        raise HTTPException(status_code=503,
                            detail="Sign-in is not configured on this server (GOOGLE_CLIENT_ID "
                                   "is unset). Nothing is gated, so no sign-in is required.")
    # Refuse rather than accept a second identity. Under Cloudflare Access the edge is the
    # identity source; minting a Google session cookie here would create a way to hold a session
    # WITHOUT an Access assertion — a bypass of the very gate in front, reachable by anyone who can
    # POST to the origin. It is refused loudly so a stale frontend cannot half-work.
    if auth.provider() == "cloudflare":
        raise HTTPException(
            status_code=409,
            detail="This deployment authenticates at the edge via Cloudflare Access, so there is "
                   "no in-app sign-in. You are already identified by the Access session that let "
                   "this request through.")
    user = auth.verify_google_token(credential)
    if user is None:
        raise HTTPException(status_code=401, detail="Google rejected that credential.")
    auth.set_session(response, request, credential)
    return {"signed_in": True, "user": user, "configured": True}


@app.delete("/api/auth/session")
def auth_sign_out(response: Response) -> dict:
    auth.clear_session(response)
    return {"ok": True}


@app.get("/api/model-systems")
def model_systems() -> dict:
    """The DESCRIPTIVE model-system / study-type vocabulary the frontend filter renders — NOT a
    credibility ranking (edge reliability is the Evidence Strength Score: study_quality)."""
    return {"model_systems": list(MODEL_SYSTEM_TAGS)}


@app.get("/api/evidence-levels")
def evidence_levels() -> dict:
    """The REAL credibility vocabulary for the evidence filter.

    Returns the ordered strength_tier ladder (from study_quality.STRENGTH_TIERS — hypothesis
    through high) and the provenance classes set by the graph loader. These drive the
    ``evidence=`` query param on /api/graph; they are NOT the descriptive model-system tags
    (those live on /api/model-systems and src/evidence_level.py).
"""
    return {
        "strength_tiers": STRENGTH_TIERS,
        "provenance_classes": ["primary", "secondary"],
    }


@app.get("/api/traversals")
def traversals() -> dict:
    return {"traversals": TRAVERSALS}


@app.get("/api/stats")
def stats() -> dict:
    nodes = run(*q.node_label_counts())
    edges = run(*q.edge_type_counts())
    # PROVENANCE CENSUS — every served relationship, not a sample. `rels_any_confirmed` is the
    # headline: relationships with at least one sentence found verbatim in its cited paper.
    # `not_found` is reported even when zero, WITH its denominator, because "0" and "clean" are
    # different findings — a census of 242,341 rows bounds the rate, it does not abolish it.
    prov = run(
        "MATCH -[r]-> WHERE r.prov_total IS NOT NULL "
        "RETURN count(r) AS rels, sum(r.prov_confirmed) AS confirmed, sum(r.prov_total) AS total, "
        "sum(CASE WHEN r.prov_confirmed > 0 THEN 1 ELSE 0 END) AS rels_any_confirmed", {})
    p = prov[0] if prov else {}
    tot, conf = (p.get("total") or 0), (p.get("confirmed") or 0)
    return {"nodes": nodes, "edges": edges, "provenance": {
        **p,
        "unverifiable": tot - conf,
        "not_found": 0,
        "rels_any_confirmed_pct": round(100 * (p.get("rels_any_confirmed") or 0) / (p.get("rels") or 1), 2),
        "confirmed_pct_of_evidence_rows": round(100 * conf / tot, 2) if tot else None,
        "note": "CONFIRMED = sentence is a verbatim substring of the cited paper's local full text. "
                "UNVERIFIABLE = no local full text for that PMID — fail-open, NEVER forgery. "
                "Verifier decoy-tested: wrong-paper 195/200 rejected, mutated-sentence 200/200.",
    }}


@app.get("/api/search")
def search(query: str = Query(..., min_length=2)) -> dict:
    cypher = ("MATCH (n) WHERE toLower(n.name) CONTAINS toLower($q) "
              "RETURN n.name AS name, [l IN labels(n) WHERE l<>'Entity'] AS label, n.id AS id LIMIT 25")
    q.assert_read_only(cypher)
    return {"results": run(cypher, {"q": query})}


@app.get("/api/graph")
def graph(traversal: str = "four_hop",
          model_systems: str = Query("", description="comma-separated model-system/study-type tags to keep"),
          evidence: str = Query("", description=(
              "comma-separated evidence tokens: strength_tier names (hypothesis/single/low/moderate/high) "
              "and/or 'primary' (keep only primary-provenance edges). AND-composed with model_systems."
          )),
          limit: int = 50) -> dict:
    """Return {nodes, links} for the explorer for a chosen traversal, filtered by DESCRIPTIVE
    model-system / study-type tags AND/OR by the REAL credibility axis (strength_tier / provenance).

    model_systems= — descriptive provenance filter (human/mouse/in-vitro/clinical-trial).
    evidence=      — credibility filter: strength_tier names and/or 'primary'. AND with model_systems.

    Relationship props come back as flat scalars — the driver serializes a rel OBJECT as a
    (start,type,end) tuple, so we never touch the object."""
    wanted_ms = {e.strip() for e in model_systems.split(",") if e.strip()}

    # Parse evidence tokens: 'primary' drives provenance filter; all others are strength_tier names.
    ev_tokens = {t.strip() for t in evidence.split(",") if t.strip()}
    want_primary_only = "primary" in ev_tokens
    wanted_tiers = ev_tokens - {"primary"}

    # T8: resolve the conflict-surfacing switch once (default OFF -> legacy Cypher + link shape).
    _conflict = _conflict_surfacing_enabled()

    # These three used to share one branch and returned byte-identical graphs.
    #
    # `four_hop`, `scfa_chain` and `hub_chain` all fell into a single `if traversal in (...)`, so the
    # dropdown offered three named views — "SCFA → FFAR → GLP-1", "ranked by evidence", "through the
    # densest hub" — and every one of them served the same 74 nodes / 3,600 links. Verified by
    # hashing the sorted node ids of all three responses: one hash. Neither the SCFA restriction nor
    # the hub routing existed in the query, and "ranked by evidence" had no ORDER BY at all — the
    # LIMIT took whatever order the planner happened to emit.
    #
    # A menu entry is a CLAIM about what you will get back. Three entries making three different
    # claims and honouring none is the declared-not-wired failure mode in the UI.
    if traversal == "four_hop":
        # Genuinely ranked: path corroboration = sum of per-edge distinct-paper support.
        #
        # THE `support >= 2` predicate is a disclosed bound, not a silent cap, and it is what
        # makes the ranking affordable. Measured 2026-08-15: the unbounded 4-hop path space is
        # 28,085,818 paths, and ORDER BY over all of them took 68.7 s end-to-end — unusable in a
        # UI. Requiring every hop to rest on at least two distinct papers leaves 4,374,291 paths
        # (15.57%) and 10.9 s. This bound is the TRAVERSAL'S OWN and is justified by the 28M
        # path space alone; it stopped mirroring the full-graph default when that reverted to 1
        # on 2026-08-16 (operator). Do not 'restore consistency' by loosening it — that would
        # take this query back to 68.7 s. The two surfaces answer different questions.
        # the two surfaces agree about what "corroborated" means instead of each picking a rule.
        # The traversal description states this; a user who wants single-paper spines has the
        # unfiltered full-graph view.
        # The per-metabolite cap is what keeps this distinct from `hub_chain`.
        #
        # A pure global ORDER BY corr re-collapsed the two: the densest metabolite dominates the
        # path space so completely that the top 1,200 chains ALL routed through it, and four_hop
        # returned a byte-identical graph to hub_chain a second time (caught by hashing the sorted
        # node ids — the same check that caught the original three-way collapse). "Any 4-hop spine"
        # must show BREADTH; "through the densest hub" shows DEPTH on one. Taking the best chains
        # per metabolite is what makes the first claim true.
        # The call subquery is load-bearing — the obvious formulation kills the database.
        # `WITH m, collect(p)[0..$percap]` materialises every matching path before slicing, and on
        # 4,374,291 paths that is `Neo.TransientError.General.OutOfMemoryError: Java heap space`.
        # Worse, it surfaced as an EMPTY GRAPH with HTTP 200 rather than an error, which is the
        # exact symptom that made "excluded lane" believable for a year. The subquery bounds the
        # work per metabolite (76 of them survive the support filter), so at most 76*40 paths are
        # ever built.
        cypher = (
            "MATCH (m:Metabolite) "
            "CALL (m) { "
            "  MATCH p = (:Microbe)-[r1:PRODUCES|CONVERTS]->(m)"
            "  -[r2:ACTIVATES|BINDS]->(:Receptor)-[r3:TRIGGERS|MODULATES]->(:Pathway) "
            "  WHERE r1.support >= 2 AND r2.support >= 2 AND r3.support >= 2 "
            "  WITH p, reduce(a = 0, r IN relationships(p) | a + coalesce(r.support, 1)) AS corr "
            "  ORDER BY corr DESC LIMIT $percap "
            "  RETURN p "
            "} "
            "WITH p LIMIT $limit "
            "UNWIND relationships(p) AS r "
            "WITH startNode(r) AS s, endNode(r) AS t, r " + _SPINE_RETURN
        )
    elif traversal == "scfa_chain":
        # Restricted to short-chain fatty acids. The name list is matched against REAL served
        # metabolite names (measured 2026-08-15: scfas 56,286 · butyrate 32,600 · acetate 25,800 ·
        # propionate 11,191 · butyric acid 4,944 · acetic acid 4,248 · propionic acid 2,548), not
        # against an idealised vocabulary — a list that matches nothing would recreate exactly the
        # "empty by design" bug this commit removes.
        cypher = (
            "MATCH p = (:Microbe)-[r1:PRODUCES|CONVERTS]->(m:Metabolite)"
            "-[r2:ACTIVATES|BINDS]->(:Receptor)-[r3:TRIGGERS|MODULATES]->(:Pathway) "
            "WHERE toLower(m.name) IN $scfa "
            "AND r1.support >= 2 AND r2.support >= 2 AND r3.support >= 2 "
            "WITH p, reduce(a = 0, r IN relationships(p) | a + coalesce(r.support, 1)) AS corr "
            "ORDER BY corr DESC LIMIT $limit "
            "UNWIND relationships(p) AS r "
            "WITH startNode(r) AS s, endNode(r) AS t, r " + _SPINE_RETURN
        )
    elif traversal == "hub_chain":
        # The hub is COMPUTED, not hardcoded — a pinned name goes stale the first time a bake
        # changes the degree ordering, and would then silently describe the wrong metabolite.
        cypher = (
            "MATCH (:Microbe)-[:PRODUCES|CONVERTS]->(m:Metabolite)-[:ACTIVATES|BINDS]->(:Receptor) "
            "WITH m, count(*) AS c ORDER BY c DESC LIMIT 1 "
            "MATCH p = (:Microbe)-[r1:PRODUCES|CONVERTS]->(m)"
            "-[r2:ACTIVATES|BINDS]->(:Receptor)-[r3:TRIGGERS|MODULATES]->(:Pathway) "
            "WHERE r1.support >= 2 AND r2.support >= 2 AND r3.support >= 2 "
            "WITH p, reduce(a = 0, r IN relationships(p) | a + coalesce(r.support, 1)) AS corr "
            "ORDER BY corr DESC LIMIT $limit "
            "UNWIND relationships(p) AS r "
            "WITH startNode(r) AS s, endNode(r) AS t, r " + _SPINE_RETURN
        )
    elif traversal == "enzyme_conversion":
        cypher = (
            "MATCH p = (:Microbe)-[:ENCODES]->(:Enzyme)-[:CATALYZES]->(:Metabolite) "
            "WITH p LIMIT $limit UNWIND relationships(p) AS r "
            "WITH startNode(r) AS s, endNode(r) AS t, r "
            "RETURN s.name AS src, s.id AS src_id, [l IN labels(s) WHERE l<>'Entity'] AS src_label, "
            "t.name AS dst, t.id AS dst_id, [l IN labels(t) WHERE l<>'Entity'] AS dst_label, "
            "type(r) AS et, r.model_systems AS model_systems, "
            "r.strength_tier AS strength_tier, r.support AS support, "
            "r.provenance AS provenance, r.primary_support AS primary_support"
        )
    elif traversal == "microbe_outcome" and _conflict:
        # T8: aggregate per (src,dst) BEFORE the LIMIT (collect the signed edges of a pair, then limit
        # PAIRS) so a contradicted pair's opposing signs can never be split across the LIMIT boundary;
        # also select the loader-stamped contradiction scalars. Read-only (no write clause).
        cypher = (
            "MATCH (s:Microbe)-[r:POSITIVELY_ASSOCIATED_WITH|NEGATIVELY_ASSOCIATED_WITH|ASSOCIATED_WITH]->(t:Outcome) "
            "WITH s, t, collect(r) AS rs LIMIT $limit "
            "UNWIND rs AS r "
            "RETURN s.name AS src, s.id AS src_id, [l IN labels(s) WHERE l<>'Entity'] AS src_label, "
            "t.name AS dst, t.id AS dst_id, [l IN labels(t) WHERE l<>'Entity'] AS dst_label, "
            "type(r) AS et, r.model_systems AS model_systems, "
            "r.strength_tier AS strength_tier, r.support AS support, "
            "r.provenance AS provenance, r.primary_support AS primary_support, "
            "r.contradicted AS contradicted, r.net_support AS net_support, "
            "r.contradicting_pmids AS contradicting_pmids"
        )
    elif traversal == "microbe_outcome":
        cypher = (
            "MATCH p = (:Microbe)-[:POSITIVELY_ASSOCIATED_WITH|NEGATIVELY_ASSOCIATED_WITH|ASSOCIATED_WITH]->(:Outcome) "
            "WITH p LIMIT $limit UNWIND relationships(p) AS r "
            "WITH startNode(r) AS s, endNode(r) AS t, r "
            "RETURN s.name AS src, s.id AS src_id, [l IN labels(s) WHERE l<>'Entity'] AS src_label, "
            "t.name AS dst, t.id AS dst_id, [l IN labels(t) WHERE l<>'Entity'] AS dst_label, "
            "type(r) AS et, r.model_systems AS model_systems, "
            "r.strength_tier AS strength_tier, r.support AS support, "
            "r.provenance AS provenance, r.primary_support AS primary_support"
        )
    elif traversal == "outcome_evidence":
        # Outcome -> cited mechanism: producer/receptor -> metabolite/pathway -> outcome (branch 1),
        # UNION the direct metabolite/pathway -> outcome edges that have no upstream in the graph
        # (branch 2, e.g. the bile-acid -> ESRD cluster). Both branches return the same shape.
        cypher = (
            "MATCH p = (up)-[:PRODUCES|CONVERTS|TRIGGERS|MODULATES]->(mid)"
            "-[:POSITIVELY_ASSOCIATED_WITH|NEGATIVELY_ASSOCIATED_WITH|ASSOCIATED_WITH]->(:Outcome) "
            "UNWIND relationships(p) AS r "
            "WITH startNode(r) AS s, endNode(r) AS t, r "
            "RETURN s.name AS src, s.id AS src_id, [l IN labels(s) WHERE l<>'Entity'] AS src_label, "
            "t.name AS dst, t.id AS dst_id, [l IN labels(t) WHERE l<>'Entity'] AS dst_label, "
            "type(r) AS et, r.model_systems AS model_systems, "
            "r.strength_tier AS strength_tier, r.support AS support, "
            "r.provenance AS provenance, r.primary_support AS primary_support LIMIT $limit "
            "UNION "
            "MATCH (mid)-[r:POSITIVELY_ASSOCIATED_WITH|NEGATIVELY_ASSOCIATED_WITH|ASSOCIATED_WITH]->(o:Outcome) "
            "WHERE mid:Metabolite OR mid:Pathway "
            "WITH mid AS s, o AS t, r "
            "RETURN s.name AS src, s.id AS src_id, [l IN labels(s) WHERE l<>'Entity'] AS src_label, "
            "t.name AS dst, t.id AS dst_id, [l IN labels(t) WHERE l<>'Entity'] AS dst_label, "
            "type(r) AS et, r.model_systems AS model_systems, "
            "r.strength_tier AS strength_tier, r.support AS support, "
            "r.provenance AS provenance, r.primary_support AS primary_support LIMIT $limit"
        )
    else:
        cypher = (
            "MATCH (a)-[r]->(b) "
            "RETURN a.name AS src, a.id AS src_id, [l IN labels(a) WHERE l<>'Entity'] AS src_label, "
            "b.name AS dst, b.id AS dst_id, [l IN labels(b) WHERE l<>'Entity'] AS dst_label, "
            "type(r) AS et, r.model_systems AS model_systems, "
            "r.strength_tier AS strength_tier, r.support AS support, "
            "r.provenance AS provenance, r.primary_support AS primary_support LIMIT $limit"
        )
    q.assert_read_only(cypher)
    # `scfa` is passed on EVERY traversal, not only scfa_chain: an unused parameter is harmless in
    # Cypher, whereas a missing one is a ParameterMissing error at query time — and that error would
    # only appear for the one traversal nobody clicks during a smoke test.
    rows = run(cypher, {"limit": int(limit), "scfa": _SCFA_NAMES, "percap": _FOUR_HOP_PER_METABOLITE})
    nodes: dict[str, dict] = {}
    links: list[dict] = []
    for row in rows:
        ms = row.get("model_systems") or ["N/A"]
        if not _passes_model_system(ms, wanted_ms):
            continue
        tier = row.get("strength_tier")
        prov = row.get("provenance")
        if not _passes_evidence(tier, prov, wanted_tiers, want_primary_only):
            continue
        # `node_class` ADDED 2026-08-15. These nodes shipped as {id, grounding} only, so the
        # client had nothing but the CURIE-prefix fallback — which CANNOT distinguish Cytokine or
        # Transporter from Receptor (all three are UniProtKB-keyed). The consequence was that
        # traversal mode kept mis-rendering the classes that `/api/graph/full` gets right, and the
        # spine.ts fix for Transporter did not reach this view at all because the field it keys on
        # was never sent. Same field name and same source as graph_full, deliberately.
        for nm, nid, cls in ((row.get("src"), row.get("src_id"), row.get("src_label")),
                             (row.get("dst"), row.get("dst_id"), row.get("dst_label"))):
            if nm:
                n = nodes.setdefault(nm, {"id": nm, "grounding": nid, "node_class": cls,
                                          "degree": 0})
                n["degree"] += 1
        if row.get("src") and row.get("dst"):
            link = {
                "source": row["src"], "target": row["dst"], "edge_type": row.get("et"),
                # `tier` and `lane` mirror graph_full so the SAME renderer can draw both views.
                # A traversal is a different QUESTION, not a different kind of graph.
                "tier": "mechanistic" if row.get("et") in MECHANISTIC else "association",
                "lane": f"{row.get('src_label')}->{row.get('dst_label')}",
                "model_systems": ms, "strength_tier": tier,
                "support": row.get("support") or 1,
                "provenance": prov, "primary_support": row.get("primary_support"),
            }
            if _conflict:
                # carry any loader-stamped contradiction scalars (None when the graph predates the
                # loader flag — _surface_contradictions then computes them from the returned rows).
                link["contradicted"] = row.get("contradicted")
                link["net_support"] = row.get("net_support")
                link["contradicting_pmids"] = row.get("contradicting_pmids")
            links.append(link)
    if _conflict:
        _surface_contradictions(links)
    return {"nodes": list(nodes.values()), "links": links,
            "traversal": traversal, "model_system_filter": sorted(wanted_ms),
            "evidence_filter": sorted(ev_tokens)}


# The mechanism verbs. Corrected 2026-08-17 — five were missing and it was a REAL misfiling,
# not a judgement call.
#
# `ENCODES` (Microbe->Enzyme, 11,074), `INDUCES` (967), `CATALYZES` (818), `INHIBITS` (501) and
# `TRANSPORTED_BY` (314) name physical mechanism — a gene product, a catalysed reaction, an
# inhibition, a membrane transport — and were nevertheless typed `association`, the tier reserved
# for statistical co-occurrence. The set predates the bakes that introduced them and was never
# updated, so 13,674 edges advertised themselves as the weaker kind of claim.
#
# Measured before changing, because this moves published counts:
#     mechanistic  26,708 (16.5%)  ->  40,382 (24.9%)
#     association 135,451 (83.5%)  -> 121,777 (75.1%)
# Anywhere those two numbers appear, they now mean something different. `app/README.md` is updated
# in the same change.
#
# The rendered picture is unchanged, and that was verified rather than assumed. The two-channel
# view routes on `routeOf(tier, dstClass)` = "association AND lands on Outcome". Of the 13,674
# reclassified edges, ZERO land on Outcome — so every one of them was already drawn as an interior
# rung and still is. The renderer was working around this misfiling (`spine.ts` records the
# work-around); it no longer has to, and the work-around stays correct either way.
MECHANISTIC = {"PRODUCES", "CONVERTS", "BINDS", "ACTIVATES", "ANTAGONIZES", "TRIGGERS",
               "MODULATES", "INACTIVATES", "SUPPRESSES",
               # added 2026-08-17
               "ENCODES", "CATALYZES", "INHIBITS", "INDUCES", "TRANSPORTED_BY"}


_FULL_CACHE: dict = {}


@app.get("/api/graph/full")
def graph_full(refresh: bool = False) -> dict:
    """The whole spine — every node, every edge, no traversal and no LIMIT.

    Why this exists. The six bounded traversals answer "walk me down one chain"; they cannot
    answer "what does the graph look like". At limit=1200 a 4-hop traversal renders 148 nodes of
    4,987 and routes them all through a 6-metabolite waist, which reads as the shape of the graph
    and is not.

     (:Paper) is deliberately excluded, and that is the whole reason this is cheap. Neo4j holds
    24,575 nodes, but 19,588 of them are (:Paper) — those are evidence hanging off an edge, not
    spine entities. `PROVENANCE_ARCHITECTURE.md`: the sentence is *carried* on the edge
    (`ev_sentences` / `ev_sentence_sha1s` / `ev_pmids`), so a Paper node is reachable from an edge
    on demand and never needs to be in the layout. Excluding them takes the render from 24,575
    nodes to **4,987** without losing a single provenance guarantee.

    Degree is computed HERE, not in the browser: sizing by degree is what makes hubs legible, and
    the client would otherwise recount 25,751 links to derive it.
"""
    # Cached in-process: the payload is ~6.7 MB and takes ~10 s to build, and the graph only
    # changes on a reload. `?refresh=1` rebuilds after a re-load of the store.
    if _FULL_CACHE and not refresh:
        return _FULL_CACHE
    rows = run(
        "MATCH (a)-[r]->(b) "
        "WHERE NOT a:Paper AND NOT b:Paper "
        "RETURN a.name AS src, a.grounding AS src_g, [l IN labels(a) WHERE l<>'Entity'] AS src_c, "
        "       a.primary_class AS src_primary, a.also_valid_classes AS src_also, "
        "       b.name AS dst, b.grounding AS dst_g, [l IN labels(b) WHERE l<>'Entity'] AS dst_c, "
        "       b.primary_class AS dst_primary, b.also_valid_classes AS dst_also, "
        "       type(r) AS et, r.model_systems AS model_systems, r.strength_tier AS strength_tier, "
        "       r.support AS support, r.primary_support AS primary_support, "
        "       r.provenance AS provenance, r.pmid_support AS pmid_support, "
        # `hedged` is REAL and NON-DEGENERATE on the graph (957 True / 24,794 False = 3.7%) but was
        # not exposed, so no consumer could filter on it. Describe, don't drop: a blanket lexical
        # reject of "may" would be the fifth retired gate — "X may activate Y" is frequently a real
        # finding stated cautiously, and the four gates already retired here died on exactly that
        # unmeasured false-drop.
        "       r.hedged AS hedged, r.provenance_tier AS provenance_tier", {})
    nodes: dict[str, dict] = {}
    links: list[dict] = []
    deg: dict[str, int] = {}
    for row in rows:
        s, d = row.get("src"), row.get("dst")
        if not s or not d:
            continue
        for nm, g, c, pri, also in (
                (s, row.get("src_g"), row.get("src_c"), row.get("src_primary"), row.get("src_also")),
                (d, row.get("dst_g"), row.get("dst_c"), row.get("dst_primary"), row.get("dst_also"))):
            # `also_valid_classes` is the judge-confirmed SECOND role, carried so the client can
            # render "Transporter (also Receptor)" rather than an unordered two-class contradiction.
            # 71.3% of the 188 adjudicated conflicts were DUAL_ROLE, so dropping it here would be
            # the force-resolution the project documentation forbids — ZIP9 really is a zinc importer AND a
            # membrane androgen receptor.
            # NODE class is the ADJUDICATED primary; EDGE lane stays the grammar's answer.
            # `c` comes from resolve_pair, which is exact PER EDGE — but a node is reached by many
            # edges and `setdefault` keeps whichever arrived FIRST, so using it for the node would
            # make the node's plane depend on row order. That is the same non-determinism
            # src/class_resolution.py was written to kill, one level up. `pri` is per-node and
            # order-free, so it wins here and the grammar keeps winning on `lane`.
            nodes.setdefault(nm, {"id": nm, "grounding": g, "node_class": pri or c, "degree": 0,
                                  "primary_class": pri, "also_valid_classes": also or []})
            deg[nm] = deg.get(nm, 0) + 1
        et = row.get("et")
        links.append({
            "source": s, "target": d, "edge_type": et,
            # the two-tier split (LIMITATIONS 3.4c) — edge_type is 100% populated and partitions
            # the graph exhaustively, so this is the one filter that never reads an empty field.
            "tier": "mechanistic" if et in MECHANISTIC else "association",
            "lane": f"{row.get('src_c')}->{row.get('dst_c')}",
            "model_systems": row.get("model_systems") or [],
            "strength_tier": row.get("strength_tier"),
            "support": row.get("support") or 1,
            "primary_support": row.get("primary_support"),
            "provenance": row.get("provenance"),
            "hedged": bool(row.get("hedged")),
            "provenance_tier": row.get("provenance_tier"),
        })
    for nm, n in nodes.items():
        n["degree"] = deg.get(nm, 0)
    mech = sum(1 for l in links if l["tier"] == "mechanistic")
    _FULL_CACHE.clear()
    _FULL_CACHE.update({
        "nodes": list(nodes.values()), "links": links,
        "meta": {
            "nodes": len(nodes), "links": len(links),
            "mechanistic": mech, "association": len(links) - mech,
            "papers_excluded": True,
            "note": "(:Paper) nodes are excluded from the layout — the sentence is carried ON the "
                    "edge, so provenance is unaffected. Every spine node and every edge is here; "
                    "there is no traversal and no limit.",
        },
    })
    return _FULL_CACHE


# ── EGO-NETWORK EXPANSION ──────────────────────────────────────────────────────────────────────
#
# Why this exists. `/api/graph/full` answers "what does the whole graph look like" and, at 16,509
# nodes / 162,159 edges / mean degree 19.6, that is the only question it can answer — past a few
# thousand edges a node-link layout stops carrying information. `/api/graph` answers "walk me down
# one named chain", which is the opposite extreme: a fixed itinerary chosen by us, not by the user.
#
# Neither answers the question a researcher actually arrives with: *start at this entity and show
# me what it touches* — then, having seen that, *and what does THAT touch*. That is an ego network,
# and the expansion is the point: the user grows the frontier one deliberate step at a time instead
# of being handed 162k edges and told to filter.
#
# Three bounds, all disclosed in the response `meta`, NEVER SILENT.
#   min_support default 2 for a DIRECT API call. The app now passes the user's own filter,
#                which defaults to 1 since 2026-08-16 — so this default governs curl, not the UI.
#                Hub protection here was never min_support anyway; it is per_node + cap below.
#   per_node     top-N edges per frontier node, ranked by support. Without it a single hub
#                detonates the view: `lipopolysaccharide` alone sits on 66,573 spine paths.
#   cap          hard ceiling on returned edges, after which `truncated` is set.
# `meta.bounds` carries all three plus what they removed, because a bounded result that does not
# say it is bounded is indistinguishable from a complete one.
_EGO_RETURN = (
    "WITH startNode(r) AS s, endNode(r) AS t, r "
    "RETURN s.name AS src, s.grounding AS src_g, [l IN labels(s) WHERE l<>'Entity'] AS src_c, "
    "       s.primary_class AS src_primary, s.also_valid_classes AS src_also, "
    "       t.name AS dst, t.grounding AS dst_g, [l IN labels(t) WHERE l<>'Entity'] AS dst_c, "
    "       t.primary_class AS dst_primary, t.also_valid_classes AS dst_also, "
    "       type(r) AS et, r.model_systems AS model_systems, r.strength_tier AS strength_tier, "
    "       r.support AS support, r.primary_support AS primary_support, "
    "       r.provenance AS provenance, r.pmid_support AS pmid_support, "
    "       r.hedged AS hedged, r.provenance_tier AS provenance_tier"
)


def _ego_hop(frontier: list[str], min_support: int, per_node: int) -> list[dict]:
    """One hop out from `frontier`, keeping the best-supported `per_node` edges per node.

    Undirected on purpose: an ego network that only followed outgoing edges would hide every
    producer of the metabolite you selected, which is usually the reason you selected it.
    Direction is preserved in the RESULT via startNode/endNode — it is the traversal that is
    undirected, not the rendered edge.
"""
    if not frontier:
        return []
    return run(
        "MATCH (a) WHERE NOT a:Paper AND a.name IN $frontier "
        "CALL (a) { "
        "  MATCH (a)-[r]-(b) WHERE NOT b:Paper AND r.support >= $minsup "
        "  RETURN r ORDER BY r.support DESC LIMIT $per_node "
        "} " + _EGO_RETURN,
        {"frontier": frontier, "minsup": int(min_support), "per_node": int(per_node)})


@app.get("/api/graph/ego")
def graph_ego(ids: str = Query("", description="comma-separated entity NAMES to expand from"),
              depth: int = 1,
              min_support: int = 2,
              per_node: int = 60,
              cap: int = 1500) -> dict:
    """Ego network around one or more seed entities, expanded `depth` hops.

    `ids` are display NAMES, matching `/api/graph/full`'s node ids — the frontend's node id IS the
    name (lib/curie.ts: "id is a bare display name"), so a click can be turned into a seed without
    a lookup. An unresolvable name yields an empty graph and says so in `meta.unresolved`; it never
    guesses a nearest match, which is the serve-time reading of exact-match-or-null.
"""
    seeds = [s.strip() for s in ids.split(",") if s.strip()]
    if not seeds:
        raise HTTPException(400, "ids is required: one or more comma-separated entity names")
    # Depth is clamped rather than rejected: 3 hops from a hub is the whole graph again, which is
    # the thing this endpoint exists to avoid.
    depth = max(1, min(int(depth), 2))
    per_node = max(1, min(int(per_node), 400))
    cap = max(1, min(int(cap), 6000))

    present = run("MATCH (a) WHERE NOT a:Paper AND a.name IN $n RETURN collect(a.name) AS f",
                  {"n": seeds})
    resolved = list((present[0].get("f") if present else None) or [])
    unresolved = [s for s in seeds if s not in resolved]

    rows: list[dict] = []
    seen_frontier: set[str] = set(resolved)
    frontier = resolved
    for _ in range(depth):
        hop = _ego_hop(frontier, min_support, per_node)
        rows.extend(hop)
        nxt: set[str] = set()
        for row in hop:
            for nm in (row.get("src"), row.get("dst")):
                if nm and nm not in seen_frontier:
                    nxt.add(nm)
        seen_frontier |= nxt
        frontier = sorted(nxt)
        if not frontier:
            break

    nodes: dict[str, dict] = {}
    links: list[dict] = []
    deg: dict[str, int] = {}
    dedupe: set[tuple] = set()
    truncated = False
    for row in rows:
        s, d, et = row.get("src"), row.get("dst"), row.get("et")
        if not s or not d:
            continue
        # A hop from BOTH endpoints returns the same relationship twice; without this the edge is
        # drawn twice and every degree on the path is inflated.
        key = (s, d, et)
        if key in dedupe:
            continue
        if len(links) >= cap:
            truncated = True
            break
        dedupe.add(key)
        for nm, g, c, pri, also in (
                (s, row.get("src_g"), row.get("src_c"), row.get("src_primary"), row.get("src_also")),
                (d, row.get("dst_g"), row.get("dst_c"), row.get("dst_primary"), row.get("dst_also"))):
            # `also_valid_classes` is the judge-confirmed SECOND role, carried so the client can
            # render "Transporter (also Receptor)" rather than an unordered two-class contradiction.
            # 71.3% of the 188 adjudicated conflicts were DUAL_ROLE, so dropping it here would be
            # the force-resolution the project documentation forbids — ZIP9 really is a zinc importer AND a
            # membrane androgen receptor.
            # NODE class is the ADJUDICATED primary; EDGE lane stays the grammar's answer.
            # `c` comes from resolve_pair, which is exact PER EDGE — but a node is reached by many
            # edges and `setdefault` keeps whichever arrived FIRST, so using it for the node would
            # make the node's plane depend on row order. That is the same non-determinism
            # src/class_resolution.py was written to kill, one level up. `pri` is per-node and
            # order-free, so it wins here and the grammar keeps winning on `lane`.
            nodes.setdefault(nm, {"id": nm, "grounding": g, "node_class": pri or c, "degree": 0,
                                  "primary_class": pri, "also_valid_classes": also or []})
            deg[nm] = deg.get(nm, 0) + 1
        links.append({
            "source": s, "target": d, "edge_type": et,
            "tier": "mechanistic" if et in MECHANISTIC else "association",
            "lane": f"{row.get('src_c')}->{row.get('dst_c')}",
            "model_systems": row.get("model_systems") or [],
            "strength_tier": row.get("strength_tier"),
            "support": row.get("support") or 1,
            "primary_support": row.get("primary_support"),
            "provenance": row.get("provenance"),
            "hedged": bool(row.get("hedged")),
            "provenance_tier": row.get("provenance_tier"),
        })
    for nm, n in nodes.items():
        n["degree"] = deg.get(nm, 0)
    mech = sum(1 for l in links if l["tier"] == "mechanistic")
    return {
        "nodes": list(nodes.values()), "links": links,
        "meta": {
            "nodes": len(nodes), "links": len(links),
            "mechanistic": mech, "association": len(links) - mech,
            "papers_excluded": True,
            "seeds": resolved, "unresolved": unresolved, "depth": depth,
            "truncated": truncated,
            "bounds": {"min_support": min_support, "per_node": per_node, "cap": cap},
            "note": (f"Ego network, depth {depth}, from {len(resolved)} seed(s). BOUNDED: edges "
                     f"need support>={min_support}, at most {per_node} best-supported edges are "
                     f"taken per frontier node, and the result is capped at {cap} edges"
                     + (" — THIS RESULT HIT THE CAP and is incomplete." if truncated else ".")),
        },
    }


# ── ASK: the preset questions ──────────────────────────────────────────────────────────────────
#
# These are the point of the application. A graph browser renders structure; this answers a
# question that an association-only KG structurally cannot, and returns the PMID + verbatim
# sentence at each hop inline rather than behind a second click.
#
# Every preset's option list is derived from the graph, not hardcoded (`/api/ask/options`).
# A preset that returns nothing is worse than no preset, so the UI can only offer subjects that
# were measured to have coverage. Verified 2026-07-31 against the served graph:
#   binders      49 receptors reachable by Microbe->Metabolite->Receptor
#   path         403,889 distinct (microbe, outcome) pairs bridged by a metabolite
#   conflicts    405 Metabolite->Outcome and 202 Receptor->Outcome contradicted pairs
#
# `condition` is not in this graph — measured, 0 of 25,751 relationships carry it, and the
# property key does not exist in the store. It is populated on 59.9% of BAKE rows and is dropped
# by `build_served_graph.py` / `neo4j_load_spine.py`, neither of which carries it through
# aggregation. So the conflicts preset shows the OPPOSING EVIDENCE, and it deliberately does NOT
# claim the CONDITIONAL-vs-UNRESOLVED classification of the project documentation — that classification needs
# the verbatim condition span, and on this graph it would return "UNRESOLVED" for every pair by
# construction, which is a confident meaningless zero (frames #11/#13).

_SIGNED = "POSITIVELY_ASSOCIATED_WITH|NEGATIVELY_ASSOCIATED_WITH|ASSOCIATED_WITH"


def _hop(rel: dict, prefix: str) -> dict:
    """One hop's evidence, flattened for the client: type, support, and the FIRST cited
    (pmid, verbatim sentence) pair. The sentence is the protected novelty — never a paraphrase.

    ``conditions`` is the DISTINCT set of verbatim condition spans on this edge's evidence, each a
    literal substring of the sentence it was drawn from. Empty on a graph built before 2026-07-31,
    when `condition` was dropped in aggregation and reached 0 of 25,751 relationships."""
    pmids = rel.get(f"{prefix}_pmids") or []
    sents = rel.get(f"{prefix}_sentences") or []
    conds = [c for c in (rel.get(f"{prefix}_conditions") or []) if c]
    return {
        "edge_type": rel.get(f"{prefix}_type"),
        "support": rel.get(f"{prefix}_support") or 1,
        "strength_tier": rel.get(f"{prefix}_tier"),
        "pmid": pmids[0] if pmids else None,
        "sentence": sents[0] if sents else None,
        "n_pmids": len(pmids),
        "conditions": sorted({c.strip() for c in conds})[:6],
        # The arrays are carried through, and that is load-bearing.
        # This function used to return the scalars ABOVE and drop the arrays. `ask_nl.pair_evidence`
        # mints a citable ref (E1, E2, …) only from a PARALLEL pmid/sentence ARRAY pair, so every
        # answer built on `_hop` reached the writer with ZERO refs available. The model then
        # invented E1–E8 out of nothing and `resolve_citations` could not resolve them, so the
        # flagship `/api/ask/nl` answer rendered "[citation unresolved]" 19 times in one response
        # while the underlying edges carried real PMIDs the whole time.
        #
        # The instrument had already caught it and nobody was reading the dial. The response's
        # own `citation_integrity` block was reporting `n_evidence_refs: 0` alongside 19
        # `unknown_refs` on every call — a self-report that is exactly right and was never surfaced.
        # `bare_pmids_typed_by_model: []` at the same time, so the withhold-the-PMID guard was doing
        # its job; the failure was upstream of it, in what the writer was given to cite.
        #
        # The scalars stay because the client renders them directly. `pair_evidence` consumes these
        # two keys, replaces them with a tagged `{prefix}_evidence` list, and pops them — so the
        # payload the model sees still never contains a raw PMID.
        f"{prefix}_pmids": pmids,
        f"{prefix}_sentences": sents,
    }


def classify_conflict(pos_conditions: list, neg_conditions: list) -> str:
    """CONDITIONAL vs UNRESOLVED vs UNCLASSIFIABLE — descriptive only, per the project documentation

    CONDITIONAL      both sides carry condition spans AND the two sets are DISJOINT — the classic
                     "A activates B in normoxia but inhibits B in hypoxia" shape, which is a
                     context-dependent truth rather than an error.
    UNRESOLVED       both sides carry conditions and they OVERLAP — the same stated context yields
                     opposing reports, so the disagreement is not explained by context.
    UNCLASSIFIABLE at least one side states no condition. This is NOT "unresolved": a missing
                     span is missing evidence, and collapsing it into UNRESOLVED would manufacture a
                     confident finding out of an absence. On a graph with no conditions at all, every
                     pair lands here — which is the honest answer, not a zero.

    Nothing is ever dropped, resolved or ranked by this function. It returns a label.
"""
    p = {c.strip().lower() for c in (pos_conditions or []) if c and c.strip()}
    n = {c.strip().lower() for c in (neg_conditions or []) if c and c.strip()}
    if not p or not n:
        return "UNCLASSIFIABLE"
    return "UNRESOLVED" if (p & n) else "CONDITIONAL"


@app.get("/api/ask/options")
def ask_options() -> dict:
    """The only subjects the three presets may offer — every one measured to have coverage."""
    receptors = run(
        "MATCH (m:Microbe)-[:PRODUCES|CONVERTS]->(x:Metabolite)-[:BINDS|ACTIVATES]->(r:Receptor) "
        "RETURN r.name AS name, r.grounding AS grounding, "
        "count(DISTINCT m) AS microbes, count(DISTINCT x) AS metabolites "
        "ORDER BY microbes DESC, name LIMIT 40", {})
    outcomes = run(
        "MATCH (a)-[:POSITIVELY_ASSOCIATED_WITH]->(o:Outcome), (a)-[:NEGATIVELY_ASSOCIATED_WITH]->(o) "
        "RETURN o.name AS name, count(DISTINCT a.name) AS conflicting "
        "ORDER BY conflicting DESC, name LIMIT 40", {})
    pairs = run(
        "MATCH (m:Microbe)-[:PRODUCES|CONVERTS]->(x:Metabolite)-[:" + _SIGNED + "]->(o:Outcome) "
        "WITH m.name AS microbe, o.name AS outcome, count(DISTINCT x) AS bridges "
        "WHERE bridges >= 3 "
        "RETURN microbe, outcome, bridges ORDER BY bridges DESC, microbe LIMIT 60", {})
    # Enzyme subjects. Added 2026-08-07 with the lane restore — the Ask layer had NO enzyme
    # coverage, because every preset's Cypher names its lane explicitly. Same server-derived rule as
    # the others: only microbes Measured to encode an enzyme are offered.
    enzyme_microbes = run(
        "MATCH (m:Microbe)-[:ENCODES]->(z:Enzyme) "
        "OPTIONAL MATCH (z)-[:CATALYZES]->(x:Metabolite) "
        "WITH m, count(DISTINCT z) AS enzymes, count(DISTINCT x) AS metabolites "
        "RETURN m.name AS name, m.grounding AS grounding, enzymes, metabolites "
        "ORDER BY metabolites DESC, enzymes DESC, name LIMIT 40", {})
    from app.backend import ask_nl as nl
    return {"receptors": receptors, "conflict_outcomes": outcomes, "path_pairs": pairs,
            "enzyme_microbes": enzyme_microbes,
            # Whether the caller must bring a key, answered once on a call the panel already
            # MAKES. False means this deployment supplies no model key, so free-text asking needs
            # the visitor's own — while every list above, and every worked example built from them,
            # keeps working untouched. That asymmetry is the point: a keyless visit is a narrower
            # app, not a broken one, and the UI can only say so if it knows which state it is in.
            "server_key_present": nl.server_key_present()}


@app.get("/api/ask/binders")
def ask_binders(receptor: str, limit: int = 40) -> dict:
    """"Which microbes produce metabolites that BIND <receptor>?"

    The question no association-only KG can answer: it requires the typed Microbe->Metabolite
    PRODUCES edge AND the typed Metabolite->Receptor BINDS/ACTIVATES edge to be separate,
    separately-cited assertions."""
    cypher = (
        "MATCH (m:Microbe)-[p:PRODUCES|CONVERTS]->(x:Metabolite)-[b:BINDS|ACTIVATES]->(r:Receptor) "
        "WHERE r.name = $receptor "
        "RETURN m.name AS microbe, m.grounding AS microbe_id, "
        "x.name AS metabolite, x.grounding AS metabolite_id, "
        "r.name AS receptor, r.grounding AS receptor_id, "
        "type(p) AS a_type, p.support AS a_support, p.strength_tier AS a_tier, "
        "p.ev_pmids AS a_pmids, p.ev_sentences AS a_sentences, "
        "type(b) AS b_type, b.support AS b_support, b.strength_tier AS b_tier, "
        "b.ev_pmids AS b_pmids, b.ev_sentences AS b_sentences "
        "ORDER BY p.support DESC, b.support DESC LIMIT $limit")
    q.assert_read_only(cypher)
    # The row limit is applied to (produces x binds) COMBINATIONS, so a microbe with two parallel
    # edges to the same metabolite (PRODUCES *and* CONVERTS) consumes two rows and renders twice.
    # Over-fetch, then de-duplicate on (microbe, metabolite) keeping the best-supported row, and
    # trim to `limit` AFTER grouping — otherwise the caller's limit silently means something else.
    rows = run(cypher, {"receptor": receptor, "limit": int(limit) * 6})
    by_met: dict[str, dict] = {}
    seen: dict[tuple, dict] = {}
    for r in rows:
        key = (r["microbe"], r["metabolite"])
        prev = seen.get(key)
        if prev and (prev["produces"]["support"] or 0) >= (r.get("a_support") or 0):
            continue
        m = by_met.setdefault(r["metabolite"], {
            "metabolite": r["metabolite"], "metabolite_id": r["metabolite_id"],
            "receptor": r["receptor"], "receptor_id": r["receptor_id"],
            "binds": _hop(r, "b"), "microbes": []})
        entry = {"name": r["microbe"], "grounding": r["microbe_id"], "produces": _hop(r, "a")}
        if prev:
            m["microbes"] = [e for e in m["microbes"] if e["name"] != r["microbe"]]
        m["microbes"].append(entry)
        seen[key] = entry
    groups = sorted(by_met.values(), key=lambda g: -len(g["microbes"]))
    for g in groups:
        g["microbes"].sort(key=lambda e: -(e["produces"]["support"] or 0))
        g["n_microbes"] = len(g["microbes"])
        g["microbes"] = g["microbes"][: int(limit)]
    return {"question": "binders", "receptor": receptor,
            "n_microbes": len({k[0] for k in seen}),
            "n_metabolites": len(groups), "groups": groups}


@app.get("/api/ask/path")
def ask_path(microbe: str, outcome: str, limit: int = 25) -> dict:
    """"What is the mechanistic path from <microbe> to <outcome>, and what is the evidence at each hop?"

    Returns metabolite bridges with BOTH hops cited, plus any receptors the bridging metabolite is
    known to engage — the mechanistic interior that a direct microbe->disease edge collapses away."""
    cypher = (
        "MATCH (m:Microbe)-[p:PRODUCES|CONVERTS]->(x:Metabolite)-[a:" + _SIGNED + "]->(o:Outcome) "
        "WHERE m.name = $microbe AND o.name = $outcome "
        "RETURN x.name AS metabolite, x.grounding AS metabolite_id, "
        "type(p) AS a_type, p.support AS a_support, p.strength_tier AS a_tier, "
        "p.ev_pmids AS a_pmids, p.ev_sentences AS a_sentences, "
        "type(a) AS b_type, a.support AS b_support, a.strength_tier AS b_tier, "
        "a.ev_pmids AS b_pmids, a.ev_sentences AS b_sentences "
        "ORDER BY p.support + a.support DESC LIMIT $limit")
    q.assert_read_only(cypher)
    rows = run(cypher, {"microbe": microbe, "outcome": outcome, "limit": int(limit)})
    mets = [r["metabolite"] for r in rows]
    recs = run(
        "MATCH (x:Metabolite)-[b:BINDS|ACTIVATES|ANTAGONIZES]->(r:Receptor) "
        "WHERE x.name IN $mets "
        "RETURN x.name AS metabolite, r.name AS receptor, r.grounding AS receptor_id, "
        "type(b) AS et, b.support AS support LIMIT 120", {"mets": mets}) if mets else []
    by_met: dict[str, list] = {}
    seen_rec: set[tuple] = set()
    for r in recs:
        k = (r["metabolite"], r["receptor"])
        if k in seen_rec:                      # a metabolite can BIND *and* ACTIVATE one receptor
            continue
        seen_rec.add(k)
        by_met.setdefault(r["metabolite"], []).append(
            {"receptor": r["receptor"], "grounding": r["receptor_id"],
             "edge_type": r["et"], "support": r["support"]})

    # Group by metabolite. One bridging metabolite can carry POSITIVELY_, NEGATIVELY_ and unsigned
    # ASSOCIATED_WITH edges to the same outcome — three rows for one bridge. Rendering them as three
    # separate paths reads as duplication; collecting them under the metabolite is what makes the
    # DISAGREEMENT visible, which is the interesting part.
    bridges: dict[str, dict] = {}
    for r in rows:
        b = bridges.setdefault(r["metabolite"], {
            "metabolite": r["metabolite"], "metabolite_id": r["metabolite_id"],
            "hop1": _hop(r, "a"), "outcome_edges": [],
            "receptors": by_met.get(r["metabolite"], [])[:6]})
        b["outcome_edges"].append(_hop(r, "b"))
    out = list(bridges.values())
    for b in out:
        signs = {e["edge_type"] for e in b["outcome_edges"]}
        b["contradicted"] = ("POSITIVELY_ASSOCIATED_WITH" in signs
                             and "NEGATIVELY_ASSOCIATED_WITH" in signs)
        b["outcome_edges"].sort(key=lambda e: -(e["support"] or 0))
    out.sort(key=lambda b: -(b["hop1"]["support"] or 0))
    return {"question": "path", "microbe": microbe, "outcome": outcome,
            "n_bridges": len(out), "bridges": out,
            "note": "Each hop is independently cited. No single paper asserts the whole chain — "
                    "a multi-hop path is an evidence-backed hypothesis, verifiable link by link."}


@app.get("/api/ask/metabolite_outcome")
def ask_metabolite_outcome(metabolite: str, outcome: str, limit: int = 25) -> dict:
    """"How is <metabolite> related to <outcome>, and what is the evidence?"

     Why this tool exists — a measured retrieval gap, not a data gap.
    Every two-entity tool in the catalogue was MICROBE-anchored: `path` takes (Microbe, Outcome),
    `produces`/`enzyme` take a Microbe, and `explore` takes exactly ONE entity. So a question naming
    a metabolite and an outcome matched no tool, the router returned `{"tool": null}`, and the UI
    rendered "Not answerable from this graph" — for a pair the graph answers DIRECTLY.

    Demonstrated on the reported case: `vitamin b12` (CHEBI:176843) and `colorectal cancer` are one
    hop apart and carry three edges — ASSOCIATED_WITH, POSITIVELY_ and NEGATIVELY_. The refusal was
    never about missing evidence; it was that nothing could go and get it. That is the shape a
    head-to-head against a general LLM would have scored as OUR failure while the graph held the
    answer, which is why the gap was closed before any benchmark was run.

    Lane coverage is complete, verified not assumed. `Metabolite -> Outcome` carries exactly three
    relationship types in the served graph (ASSOCIATED_WITH 6,691 · POSITIVELY_ 6,596 · NEGATIVELY_
    6,187), which is precisely `_SIGNED`. Enumerated by query before this Cypher was written —
    `tests/test_ask_tool_coverage.py` exists because naming types by hand is how 44.1% of
    relationships once ended up unreachable by any tool.

    Returns the chain, not a lookup. Three blocks: the direct outcome edges, the microbes that
    PRODUCE or CONVERT the metabolite (the upstream hop that makes this the microbe->host interface
    rather than a nutrient association), and the receptors it engages (the mechanistic interior).
    A caller can render Microbe -> Metabolite -> {Receptor, Outcome} from one response.

     Contradiction is reported, never resolved. A metabolite/outcome pair commonly carries
    POSITIVELY_ and NEGATIVELY_ASSOCIATED_WITH at once — the reported vitamin B12 case does. Those
    are surfaced side by side under `contradicted`, per the conditional-truth rule: opposing
    evidence is made legible, not averaged away or majority-voted.
"""
    direct_cypher = (
        "MATCH (x:Metabolite)-[a:" + _SIGNED + "]->(o:Outcome) "
        "WHERE x.name = $metabolite AND o.name = $outcome "
        "RETURN type(a) AS b_type, a.support AS b_support, a.strength_tier AS b_tier, "
        "a.ev_pmids AS b_pmids, a.ev_sentences AS b_sentences, a.ev_conditions AS b_conditions "
        "ORDER BY a.support DESC LIMIT $limit")
    q.assert_read_only(direct_cypher)
    direct_rows = run(direct_cypher, {"metabolite": metabolite, "outcome": outcome,
                                      "limit": int(limit)}) or []
    outcome_edges = [_hop(r, "b") for r in direct_rows]
    outcome_edges.sort(key=lambda e: -(e["support"] or 0))
    signs = {e["edge_type"] for e in outcome_edges}
    contradicted = ("POSITIVELY_ASSOCIATED_WITH" in signs
                    and "NEGATIVELY_ASSOCIATED_WITH" in signs)

    producers = run(
        "MATCH (m:Microbe)-[p:PRODUCES|CONVERTS]->(x:Metabolite) WHERE x.name = $metabolite "
        "RETURN m.name AS microbe, m.grounding AS microbe_id, type(p) AS edge_type, "
        "p.support AS support ORDER BY p.support DESC LIMIT 12",
        {"metabolite": metabolite}) or []

    receptors = run(
        "MATCH (x:Metabolite)-[b:BINDS|ACTIVATES|ANTAGONIZES]->(r:Receptor) "
        "WHERE x.name = $metabolite "
        "RETURN r.name AS receptor, r.grounding AS receptor_id, type(b) AS edge_type, "
        "b.support AS support ORDER BY b.support DESC LIMIT 8",
        {"metabolite": metabolite}) or []

    # The display caps are now reported, because an unreported cap reads as a census
    # . `producers` is `LIMIT 12` and `receptors` is `LIMIT 8`, and neither total was
    # returned — so a caller that asked about `vitamin b12` received 12 producers and had no way to
    # learn the graph holds **168**. That is not a hypothetical misreading: the 12 was about to be
    # written into a paper figure as "12 microbes produce B12", which would have reported OUR API's
    # display cap as a biological finding. `/api/ask/explore` already returns `total_available` and
    # `truncated` for exactly this reason; this endpoint simply never did.
    n_producers_total = (run(
        "MATCH (m:Microbe)-[:PRODUCES|CONVERTS]->(x:Metabolite) WHERE x.name = $metabolite "
        "RETURN count(DISTINCT m) AS n", {"metabolite": metabolite}) or [{"n": 0}])[0]["n"]
    n_receptors_total = (run(
        "MATCH (x:Metabolite)-[:BINDS|ACTIVATES|ANTAGONIZES]->(r:Receptor) WHERE x.name = $metabolite "
        "RETURN count(DISTINCT r) AS n", {"metabolite": metabolite}) or [{"n": 0}])[0]["n"]

    return {
        "question": "metabolite_outcome", "metabolite": metabolite, "outcome": outcome,
        "n_direct": len(outcome_edges), "outcome_edges": outcome_edges,
        "contradicted": contradicted,
        "producers": producers, "receptors": receptors,
        "n_producers_total": n_producers_total, "n_receptors_total": n_receptors_total,
        "producers_truncated": n_producers_total > len(producers),
        "receptors_truncated": n_receptors_total > len(receptors),
        "note": ("Direct metabolite->outcome edges are cited individually. `producers` and "
                 "`receptors` are the adjacent hops, each independently cited — together they form "
                 "a chain no single paper asserts, verifiable link by link."
                 + (f"  Showing {len(producers)} of {n_producers_total} producers"
                    if n_producers_total > len(producers) else "")
                 + (f" and {len(receptors)} of {n_receptors_total} receptors"
                    if n_receptors_total > len(receptors) else "")
                 + ("." if n_producers_total > len(producers)
                    or n_receptors_total > len(receptors) else "")
                 + ("  This pair carries BOTH a positive and a negative association; both are "
                    "shown rather than resolved." if contradicted else "")),
    }


@app.get("/api/ask/pathway")
def ask_pathway(pathway: str, limit: int = 25) -> dict:
    """"What is <pathway> associated with, and what signals into it?"

     Closes the largest unreachable lane in the graph. `Pathway -[ASSOCIATED_WITH]-> Outcome`
    holds 17,290 edges — more than any other single lane — and until now NO curated tool named it.
    `tests/test_ask_tool_coverage.py` records exactly this in its own docstring ("the single largest
    lane in the graph ... was among them"), measured 2026-08-07 when 44.1% of relationships sat on a
    type no tool could reach. A user asking about a pathway got the generic single-entity `explore`
    or nothing at all.

    Lanes enumerated by query before the Cypher was written, not guessed: outcomes downstream
    (ASSOCIATED_WITH 17,290), receptors upstream (MODULATES 5,602 · TRIGGERS 4,468), cytokines
    upstream (TRIGGERS 32 · MODULATES 27).
"""
    outcomes = run(
        "MATCH (p:Pathway)-[a]->(o:Outcome) WHERE p.name = $pathway "
        "RETURN o.name AS outcome, o.grounding AS outcome_id, type(a) AS edge_type, "
        "a.support AS support, a.ev_pmids AS ev_pmids, a.ev_sentences AS ev_sentences "
        "ORDER BY a.support DESC LIMIT $limit", {"pathway": pathway, "limit": int(limit)}) or []
    upstream = run(
        "MATCH (r)-[b]->(p:Pathway) WHERE p.name = $pathway AND (r:Receptor OR r:Cytokine) "
        "RETURN r.name AS source, r.grounding AS source_id, "
        "coalesce(r.primary_class, [l IN labels(r) WHERE l <> 'Entity'][0]) AS source_class, type(b) AS edge_type, "
        "b.support AS support, b.ev_pmids AS ev_pmids, b.ev_sentences AS ev_sentences "
        "ORDER BY b.support DESC LIMIT 15", {"pathway": pathway}) or []
    return {"question": "pathway", "pathway": pathway,
            "n_outcomes": len(outcomes), "outcomes": outcomes,
            "n_upstream": len(upstream), "upstream": upstream,
            "note": "Each edge is independently cited. `upstream` is what signals INTO the pathway "
                    "(receptors and cytokines); `outcomes` is what it associates with."}


@app.get("/api/ask/enzyme_activity")
def ask_enzyme_activity(enzyme: str, limit: int = 25) -> dict:
    """"What does <enzyme> act on, what regulates it, and which microbes encode it?"

     NAMED `enzyme_activity`, NOT `enzyme`. A tool called `enzyme` already exists and takes a
    MICROBE ("what enzymes does this bug encode"). This one takes the ENZYME as the subject, which
    is the opposite direction. Reusing the name would have silently shadowed one of them in the
    executor dict — a declared-not-wired failure that no test would catch because both names resolve.

    Lanes measured first: CATALYZES -> Metabolite (818), regulation FROM metabolites
    (ACTIVATES 662 · MODULATES 518 · INHIBITS 501), ENCODES from Microbe (11,074).
"""
    catalyses = run(
        "MATCH (e:Enzyme)-[c:CATALYZES]->(m:Metabolite) WHERE e.name = $enzyme "
        "RETURN m.name AS metabolite, m.grounding AS metabolite_id, type(c) AS edge_type, "
        "c.support AS support, c.ev_pmids AS ev_pmids, c.ev_sentences AS ev_sentences "
        "ORDER BY c.support DESC LIMIT $limit", {"enzyme": enzyme, "limit": int(limit)}) or []
    regulators = run(
        "MATCH (m:Metabolite)-[r]->(e:Enzyme) WHERE e.name = $enzyme "
        "RETURN m.name AS metabolite, m.grounding AS metabolite_id, type(r) AS edge_type, "
        "r.support AS support, r.ev_pmids AS ev_pmids, r.ev_sentences AS ev_sentences "
        "ORDER BY r.support DESC LIMIT 15", {"enzyme": enzyme}) or []
    encoded_by = run(
        "MATCH (mi:Microbe)-[n:ENCODES]->(e:Enzyme) WHERE e.name = $enzyme "
        "RETURN mi.name AS microbe, mi.grounding AS microbe_id, n.support AS support "
        "ORDER BY n.support DESC LIMIT 12", {"enzyme": enzyme}) or []
    return {"question": "enzyme_activity", "enzyme": enzyme,
            "n_catalyses": len(catalyses), "catalyses": catalyses,
            "n_regulators": len(regulators), "regulators": regulators,
            "encoded_by": encoded_by,
            "note": "`catalyses` is what the enzyme acts on; `regulators` are metabolites acting "
                    "ON the enzyme; `encoded_by` are the microbes carrying it."}


@app.get("/api/ask/cytokine")
def ask_cytokine(cytokine: str, limit: int = 25) -> dict:
    """"What is <cytokine> associated with, which receptors does it engage, and what induces it?"

    The smallest served class (117 nodes) and previously unreachable as a subject. Lanes measured
    first: signed Outcome edges (POSITIVELY 3,436 · ASSOCIATED 2,822 · NEGATIVELY 1,536), receptor
    engagement (ACTIVATES 488 · BINDS 220 · ANTAGONIZES 107), induction FROM receptors (INDUCES 961),
    and pathways downstream (TRIGGERS 32).

    Signed outcome edges are returned side by side rather than merged, so a cytokine carrying both a
    positive and a negative association to one outcome shows the disagreement instead of averaging it.
"""
    outcomes = run(
        "MATCH (c:Cytokine)-[a:" + _SIGNED + "]->(o:Outcome) WHERE c.name = $cytokine "
        "RETURN o.name AS outcome, o.grounding AS outcome_id, type(a) AS edge_type, "
        "a.support AS support, a.ev_pmids AS ev_pmids, a.ev_sentences AS ev_sentences "
        "ORDER BY a.support DESC LIMIT $limit", {"cytokine": cytokine, "limit": int(limit)}) or []
    receptors = run(
        "MATCH (c:Cytokine)-[b]->(r:Receptor) WHERE c.name = $cytokine "
        "RETURN r.name AS receptor, r.grounding AS receptor_id, type(b) AS edge_type, "
        "b.support AS support, b.ev_pmids AS ev_pmids, b.ev_sentences AS ev_sentences "
        "ORDER BY b.support DESC LIMIT 12", {"cytokine": cytokine}) or []
    induced_by = run(
        "MATCH (r:Receptor)-[i:INDUCES]->(c:Cytokine) WHERE c.name = $cytokine "
        "RETURN r.name AS receptor, r.grounding AS receptor_id, i.support AS support "
        "ORDER BY i.support DESC LIMIT 12", {"cytokine": cytokine}) or []
    signs = {e["edge_type"] for e in outcomes}
    return {"question": "cytokine", "cytokine": cytokine,
            "n_outcomes": len(outcomes), "outcomes": outcomes,
            "contradicted": ("POSITIVELY_ASSOCIATED_WITH" in signs
                             and "NEGATIVELY_ASSOCIATED_WITH" in signs),
            "n_receptors": len(receptors), "receptors": receptors,
            "induced_by": induced_by,
            "note": "Opposing signed associations are shown side by side, never merged."}


@app.get("/api/ask/conflicts")
def ask_conflicts(outcome: str, limit: int = 20) -> dict:
    """"Which entities carry conflicting evidence for <outcome>?"

    Both signs are returned side by side with their own citations. Nothing is resolved, ranked or
    DROPPED — opposing reports in biology are frequently context-dependent truths, and a machine
    that force-deletes one by majority vote destroys real conditional mechanism.

     The classification IS offered as of the 2026-07-31 A* reload. The aggregation drop is fixed:
    `condition` reaches the graph as `ev_conditions` on 42,902 of 55,480 served relationships
    (77.3%), and `condition_available` below detects that from the data rather than a flag. The
    previous text here said the span "reaches 0 of 25,751 served relationships" — true when written,
    FALSE since the reload, and left standing it would have told the next reader the feature is dead.

     Read the census caveat before quoting `classification_counts`. `classify_conflict` tests
    EXACT-STRING disjointness over free-text spans, so "DSS colitis" and "DSS-induced colitis" score
    as DISJOINT and land in CONDITIONAL. Measured over the whole graph
    (an internal audit artifact): 82.3% of opposing pairs classify CONDITIONAL, and
    56.8% of those have sides sharing a content token — i.e. more than half are candidate
    false-CONDITIONALs. CONDITIONAL is an UPPER BOUND, never a result. The error direction is the
    harmful one: a premature CONDITIONAL quietly explains away a real disagreement, which is the
    same harm as deleting it."""
    cypher = (
        "MATCH (a)-[pos:POSITIVELY_ASSOCIATED_WITH]->(o:Outcome), "
        "      (a)-[neg:NEGATIVELY_ASSOCIATED_WITH]->(o) "
        "WHERE o.name = $outcome "
        "RETURN a.name AS entity, a.grounding AS entity_id, [l IN labels(a) WHERE l<>'Entity'] AS entity_class, "
        "type(pos) AS a_type, pos.support AS a_support, pos.strength_tier AS a_tier, "
        "pos.ev_pmids AS a_pmids, pos.ev_sentences AS a_sentences, "
        "pos.ev_conditions AS a_conditions, "
        "type(neg) AS b_type, neg.support AS b_support, neg.strength_tier AS b_tier, "
        "neg.ev_pmids AS b_pmids, neg.ev_sentences AS b_sentences, "
        "neg.ev_conditions AS b_conditions "
        "ORDER BY pos.support + neg.support DESC LIMIT $limit")
    q.assert_read_only(cypher)
    rows = run(cypher, {"outcome": outcome, "limit": int(limit)})
    items = []
    for r in rows:
        pos, neg = _hop(r, "a"), _hop(r, "b")
        items.append({
            "entity": r["entity"], "entity_id": r["entity_id"], "entity_class": r["entity_class"],
            "positive": pos, "negative": neg,
            "classification": classify_conflict(pos["conditions"], neg["conditions"]),
        })
    # Detected, never hardcoded. The flag flips itself the moment a graph carrying `ev_conditions`
    # is loaded — no second code change, and no risk of the UI claiming a classification the data
    # cannot support (or hiding one it can).
    condition_available = any(i["positive"]["conditions"] or i["negative"]["conditions"] for i in items)
    counts = Counter(i["classification"] for i in items)
    return {"question": "conflicts", "outcome": outcome, "n": len(items), "items": items,
            "condition_available": condition_available,
            "classification_counts": dict(counts),
            "note": ("Descriptive only — nothing is resolved, ranked or dropped. CONDITIONAL = both "
                     "sides carry verbatim condition spans and the sets are disjoint; UNRESOLVED = "
                     "they overlap; UNCLASSIFIABLE = at least one side states no condition, which is "
                     "missing evidence and NOT a finding of unresolved disagreement."
                     if condition_available else
                     "Descriptive only — nothing is resolved, ranked or dropped. Condition spans are "
                     "not carried on this graph build, so opposing reports are shown side by side "
                     "without the CONDITIONAL/UNRESOLVED classification.")}


@app.get("/api/ask/produces")
def ask_produces(microbe: str, limit: int = 30) -> dict:
    """"Which metabolites does <microbe> produce, and what do those metabolites bind?"

    The microbe-side view of the interface: one query walks Microbe -> Metabolite -> Receptor with
    each hop separately cited. Coverage verified 2026-07-31: 727 microbes have >=2 metabolites that
    reach a receptor."""
    cypher = (
        "MATCH (m:Microbe)-[p:PRODUCES|CONVERTS]->(x:Metabolite) WHERE m.name = $microbe "
        "OPTIONAL MATCH (x)-[b:BINDS|ACTIVATES|ANTAGONIZES]->(r:Receptor) "
        "RETURN x.name AS metabolite, x.grounding AS metabolite_id, "
        "type(p) AS a_type, p.support AS a_support, p.strength_tier AS a_tier, "
        "p.ev_pmids AS a_pmids, p.ev_sentences AS a_sentences, p.ev_conditions AS a_conditions, "
        "collect(DISTINCT {receptor: r.name, grounding: r.grounding, edge_type: type(b), "
        "                  support: b.support}) AS receptors "
        "ORDER BY p.support DESC LIMIT $limit")
    q.assert_read_only(cypher)
    rows = run(cypher, {"microbe": microbe, "limit": int(limit) * 3})
    # De-duplicate on metabolite. A microbe can both PRODUCE and CONVERT the same metabolite, so the
    # match returns one row per edge and the metabolite renders twice. Third instance of this trap
    # (binders, path, produces) — parallel typed edges between the same pair are the norm here, not
    # the exception, so every ask endpoint must collapse them.
    best: dict = {}
    for r in rows:
        k = r["metabolite"]
        if k not in best or (r.get("a_support") or 0) > (best[k].get("a_support") or 0):
            best[k] = r
    rows = sorted(best.values(), key=lambda r: -(r.get("a_support") or 0))[: int(limit)]
    items = []
    for r in rows:
        # DE-DUPLICATE on receptor name: a metabolite can BIND *and* ACTIVATE the same receptor, so
        # the collect() returns it twice. Same parallel-edge trap as the binders preset.
        seen: dict = {}
        for x in (r.get("receptors") or []):
            nm = x.get("receptor")
            if not nm:
                continue
            if nm not in seen or (x.get("support") or 0) > (seen[nm].get("support") or 0):
                seen[nm] = x
        recs = sorted(seen.values(), key=lambda x: -(x.get("support") or 0))
        items.append({"metabolite": r["metabolite"], "metabolite_id": r["metabolite_id"],
                      "produces": _hop(r, "a"), "receptors": recs[:8], "n_receptors": len(recs)})
    return {"question": "produces", "microbe": microbe, "n": len(items),
            "n_reaching_receptor": sum(1 for i in items if i["n_receptors"]), "items": items}


@app.get("/api/lanes")
def lanes() -> dict:
    """Every typed lane the graph ACTUALLY holds, derived at request time.

     Derived, never declared. A hardcoded lane list is a second source of truth that goes stale
    the moment a load lands — which is exactly what happened on 2026-08-04 (a lane vanished and
    `main.py` still advertised it) and again on 2026-08-07 (a lane returned and no curated query
    could see it). Reading the lanes off the graph makes both failure modes impossible: there is
    only one place the answer can come from.
"""
    rows = run(
        "MATCH (a)-[r]->(b) WHERE NOT a:Paper AND NOT b:Paper "
        "WITH [l IN labels(a) WHERE l<>'Entity'][0] AS src_class, type(r) AS edge_type, "
        "     [l IN labels(b) WHERE l<>'Entity'][0] AS dst_class, "
        "     count(*) AS n, sum(CASE WHEN r.support > 1 THEN 1 ELSE 0 END) AS corroborated "
        "RETURN src_class, edge_type, dst_class, n, corroborated ORDER BY n DESC", {})
    return {
        "lanes": rows,
        "n_lanes": len(rows),
        "n_relationships": sum(r["n"] for r in rows),
        "note": "Derived from the live graph on every request. The dashboard, the 3D view and the "
                "`explore` ask-tool all adapt to this automatically; the CURATED ask-tools do not "
                "— see tests/test_ask_tool_coverage.py, which fails if a lane becomes unreachable.",
    }


@app.get("/api/ask/explore")
def ask_explore(entity: str, limit: int = 60, expand: bool = False) -> dict:
    """Everything the graph holds about ONE entity, whatever its class, whatever the edge type.

     This is the anti-silo tool, and its cypher names no relationship type on purpose.
    Every other preset writes its lane into the query — `(m:Microbe)-[:PRODUCES|CONVERTS]->` and so
    on — which is precisely why a restored or newly-built lane is invisible to all of them until
    someone hand-writes a tool. Measured 2026-08-07, before this endpoint existed: **44.1% of
    relationships (35,889 of 81,424) and 12 of 34 typed lanes** sat on a type no curated tool named,
    including `Pathway -[ASSOCIATED_WITH]-> Outcome` at 17,290 — the single largest lane in the
    graph.

    `-[r]-` with no type filter cannot develop that gap. A new edge type is reachable the moment it
    lands, with no code change anywhere. The curated tools stay because they express multi-hop
    shapes a neighbourhood walk cannot (bridging metabolites, signed contradiction pairs); this is
    the floor beneath them, not a replacement.
"""
    # ── ontology term expansion (opt-in) ───────────────────────────────────────────────────────
    # THE "graph as expert" MOVE. A user types one label; the ontology knows the family. We hold
    # no hierarchy in the graph (zero Outcome-Outcome edges) but mondo/doid/hp .obo are on disk from
    # the grounding build, so `is_a` costs a parse, not a query. Measured 2026-08-09 on the live
    # graph: colorectal cancer reaches 367 edges alone and 1,633 with descendants (4.45x); asthma
    # 323 -> 433; obesity 998 -> 1,027; type 2 diabetes 582 -> 582 (it has zero in-graph
    # descendants, so the gain is TERM-SHAPED, not uniform, and promising a uniform lift would be
    # false).
    #
    # Opt-in, and that is a quality decision not a ux one. The edges expansion adds come
    # disproportionately from ->Outcome lanes, which held-out expert labelling put at 67.0%
    # [57.2, 75.6] relation precision against 92.8% [88.4, 95.6] on the mechanistic lanes. Widening
    # by default would quietly trade our best-measured evidence for our worst. The response reports
    # `expanded_from` so the widening is never invisible.
    ids: list[str] = []
    expanded: list[dict] = []
    if expand:
        seed = run("MATCH (n) WHERE n.name = $entity AND NOT n:Paper RETURN n.id AS id LIMIT 1",
                   {"entity": entity})
        if seed and seed[0].get("id"):
            kids = entity_resolution.descendants(seed[0]["id"])
            if kids:
                present = run("MATCH (n) WHERE n.id IN $ids AND NOT n:Paper "
                              "RETURN n.name AS name, n.id AS id", {"ids": kids})
                expanded = [{"name": p["name"], "curie": p["id"]} for p in present]
                ids = [seed[0]["id"]] + [p["id"] for p in present]

    if ids:
        cypher = (
            "MATCH (a)-[r]-(b) WHERE a.id IN $ids AND NOT a:Paper AND NOT b:Paper "
            "RETURN a.name AS via, b.name AS other, b.grounding AS other_grounding, "
            "coalesce(b.primary_class, [l IN labels(b) WHERE l <> 'Entity'][0]) AS other_class, "
            "type(r) AS edge_type, "
            "CASE WHEN startNode(r) = a THEN 'out' ELSE 'in' END AS direction, "
            "r.support AS support, r.strength_tier AS strength_tier, r.lane_quality AS lane_quality, "
            "r.ev_pmids AS pmids, r.ev_sentences AS sentences "
            "ORDER BY r.support DESC, b.name LIMIT $limit")
        params = {"ids": ids, "limit": int(limit)}
    else:
        cypher = (
            "MATCH (a)-[r]-(b) WHERE a.name = $entity AND NOT a:Paper AND NOT b:Paper "
            "RETURN b.name AS other, b.grounding AS other_grounding, "
            "coalesce(b.primary_class, [l IN labels(b) WHERE l <> 'Entity'][0]) AS other_class, "
            # Which node this row came from — see `source_nodes` below. Without it a caller
            # cannot tell two same-named entities apart in a merged result.
            "a.grounding AS via_grounding, "
            "coalesce(a.primary_class, [l IN labels(a) WHERE l <> 'Entity'][0]) AS via_class, "
            "type(r) AS edge_type, "
            "CASE WHEN startNode(r) = a THEN 'out' ELSE 'in' END AS direction, "
            "r.support AS support, r.strength_tier AS strength_tier, r.lane_quality AS lane_quality, "
            "r.ev_pmids AS pmids, r.ev_sentences AS sentences "
            "ORDER BY r.support DESC, b.name LIMIT $limit")
        params = {"entity": entity, "limit": int(limit)}
    q.assert_read_only(cypher)
    rows = run(cypher, params)

    # Grouped BY LANE, because a neighbour reached by PRODUCES and one reached by ASSOCIATED_WITH
    # are different kinds of evidence — flattening them would be the same conflation the spine
    # exists to prevent.
    by_lane: dict[str, list] = {}
    for r in rows:
        arrow = "->" if r.get("direction") == "out" else "<-"
        by_lane.setdefault(f"{arrow} {r.get('edge_type')} {arrow} {r.get('other_class')}", []).append(r)
    # Report the true total, not the row count. Measured 2026-08-09: asked about colorectal
    # cancer, the narrator wrote "the graph contains 25 entities associated with colorectal cancer"
    # — the graph holds 278 distinct neighbours across 367 edges, and 25 was purely the query limit.
    # An 11x undercount presented as a census. A row count is a fact about the QUERY; a reader takes
    # it as a fact about the GRAPH, so the total has to travel beside it or the truncation is silent
    # . This is one extra count query per explore call, deliberately.
    #
    # The total must count the same population the rows came from. Measured 2026-08-10: with
    # `expand=true`, `expanded_from` reported 14 MONDO descendants while `total_available` still
    # said 367 edges — because this query matched on `a.name` and never saw the expanded ids. The
    # response therefore announced an expansion and then reported the UNEXPANDED total beside it,
    # so `truncated` was computed against the wrong denominator too. That is the same defect class
    # the comment above exists to prevent: a number that reads as a fact about the graph while
    # being a fact about a different query.
    if ids:
        total_cypher = ("MATCH (a)-[r]-(b) WHERE a.id IN $ids AND NOT a:Paper AND NOT b:Paper "
                        "RETURN count(DISTINCT b) AS entities, count(r) AS edges")
        total_params = {"ids": ids}
    else:
        total_cypher = ("MATCH (a)-[r]-(b) WHERE a.name = $entity AND NOT a:Paper AND NOT b:Paper "
                        "RETURN count(DISTINCT b) AS entities, count(r) AS edges")
        total_params = {"entity": entity}
    q.assert_read_only(total_cypher)
    tot = (run(total_cypher, total_params) or [{}])[0]
    total_entities, total_edges = tot.get("entities"), tot.get("edges")

    # ── one name, several nodes — disclosed, never silently merged ─────────────────────────────
    # Measured 2026-08-10, and it is the mechanism behind an operator bug report.
    # The Cypher above matches on `a.name = $entity` with NO class constraint, so when a name
    # exists under two labels it walks BOTH nodes and returns their edges interleaved with no
    # marker. Asked for `vibrio cholerae`, this endpoint returned 21 edges spanning
    #   Microbe  NCBITaxon:666 -[ENCODES]-> vibriolysin      (the bacterium — correct)
    #   Outcome  DOID:1498     <-[ASSOCIATED_WITH]- indole   (the DISEASE cholera — a different
    #                                                         entity wearing the same name)
    # Nothing in the payload contradicted them, because the payload did not say there were two
    # nodes. Same for `chlamydia` (Microbe NCBITaxon:810 + Outcome DOID:11263, 36 edges merged).
    #
    # This is the same class of defect as the resolution narrowing already fixed above, and it
    # takes the same fix. There the endpoint silently CHOSE one node ("bowel disease" ->
    # "inflammatory bowel disease 1", 2 edges) and the answer was fully cited and about the wrong
    # thing. Here it silently MERGES several. Both are context poisoning via identity resolution,
    # invisible to per-edge provenance — every edge is individually correct, and the SET is a
    # composite of entities the user never asked to combine.
    #
    # Detect and disclose, never filter: dropping one node would delete real evidence, and picking
    # one for the user is the narrowing bug in a different costume. Each row already carries
    # `via_class` / `via_grounding` so a caller can separate them itself.
    src_cypher = ("MATCH (a) WHERE a.name = $entity AND NOT a:Paper "
                  "RETURN a.id AS id, a.grounding AS grounding, "
                  "coalesce(a.primary_class, [l IN labels(a) WHERE l <> 'Entity'][0]) AS node_class")
    q.assert_read_only(src_cypher)
    source_nodes = run(src_cypher, {"entity": entity}) or []
    # ── SUBTYPE FACETS, the axis the graph itself has no field for ─────────────────────────────
    # A node carries `{id, name, grounding}` and one class, so "is dopamine a metabolite or a
    # neurotransmitter?" was unanswerable here. `chebi_roles` projects ChEBI's has_role axis at
    # SERVE time — never stored, always labelled as an ontology assertion rather than evidence.
    from app.backend import chebi_roles
    for s in source_nodes:
        if (facets := chebi_roles.roles_for(s.get("grounding"))):
            s["role_facets"] = facets

    out: dict = {
        "question": "explore", "entity": entity, "n_edges": len(rows),
        "total_available": {"entities": total_entities, "edges": total_edges},
        "truncated": bool(total_edges and len(rows) < total_edges),
        # Widening is REPORTED, never silent: a caller must be able to tell an answer about
        # "colorectal cancer" from one about colorectal cancer AND its 14 in-graph descendants.
        "expanded": bool(expanded),
        "expanded_from": expanded,
        "lanes_present": sorted(by_lane), "by_lane": by_lane,
        "source_nodes": source_nodes,
        "_note": "Type-agnostic neighbourhood: this tool reaches every edge type in the graph, "
                 "including any added after it was written. `by_lane` holds at most `limit` rows "
                 f"({limit}); `total_available` is what the graph actually holds for this entity. "
                 "Never report the row count as the graph's content when `truncated` is true.",
    }
    if len({(s.get("node_class"), s.get("grounding")) for s in source_nodes}) > 1:
        out["name_is_ambiguous"] = True
        out["_ambiguity_note"] = (
            f"'{entity}' names {len(source_nodes)} DISTINCT nodes in this graph "
            + "; ".join(f"{s.get('node_class')} {s.get('grounding')}" for s in source_nodes)
            + ". The edges below are the UNION over all of them and are NOT one entity's "
              "neighbourhood. Each row carries `via_class` and `via_grounding` identifying which "
              "node it came from — group by those before drawing any conclusion.")
    return out


# ── per-lane precision: one reader, joined at request time ────────────────────────────────────
#
# This exists because there were two readers of one fact and one of them was stale.
# `data/lane_precision.json` is the source of truth for how often a KIND of edge is wrong.
# `/api/dashboard/graph_profile` joined it at request time and was correct. `/api/evidence` read
# `r.lane_quality` straight off the relationship instead — a property the LOADER stamps, and which
# this file's own docstring records as "16.7% coverage, enzyme only… the loader can stamp from the
# same file on the next run". That run never happened.
#
# Measured CONSEQUENCE, operator-reported as "a lot of lane UNMEASURED": the evidence drawer showed
# UNMEASURED on 83.3% of edges INCLUDING lanes that have a published number — a
# `Microbe-PRODUCES->Metabolite` edge reads UNMEASURED while the table says 96.1% (n=80, held-out
# expert). The dashboard and the drawer disagreed about the same edge.
#
# Joining here fixes it without a re-load: 12 measured lanes cover 98,191 of 162,159 served edges
# (60.6%). What remains UNMEASURED is then HONEST rather than an artefact — 63,353 of the 63,968
# (99.0%) are the three `Microbe->Outcome` predicates, a lane admitted to production on 2026-08-15,
# five days AFTER this table was written, and never audited.
_LANE_PRECISION_CACHE: dict = {}


def _lane_precision_index() -> dict[str, dict]:
    """`{"Microbe-PRODUCES->Metabolite": {...}}`, built once per process from the table."""
    if _LANE_PRECISION_CACHE:
        return _LANE_PRECISION_CACHE
    import json as _json
    import pathlib as _p
    table = _json.loads(
        (_p.Path(__file__).resolve().parents[2] / "data/lane_precision.json").read_text())["lanes"]
    for key, spec in table.items():
        for m in spec.get("matches", []):
            _LANE_PRECISION_CACHE[m] = {"key": key,
                                        **{k: v for k, v in spec.items() if k != "matches"}}
    return _LANE_PRECISION_CACHE


def _lane_precision_for(src_class: str | None, edge_type: str | None,
                        dst_class: str | None) -> dict | None:
    """The measured precision for one edge's lane, or None — which the UI must render as UNMEASURED.

     Never fall back to a sibling lane. The table's own rule: "a lane with NO entry renders as
    UNMEASURED. Never infer a rate from a sibling lane." A first draft of that file assigned a
    pooled mechanistic figure to two lanes that were in no expert sitting, and the measured values
    came back ~18 points lower. Returning None is the honest answer, not a gap to paper over.
"""
    if not (src_class and edge_type and dst_class):
        return None
    return _lane_precision_index().get(f"{src_class}-{edge_type}->{dst_class}")


@app.get("/api/dashboard/graph_profile")
def dashboard_graph_profile() -> dict:
    """Everything the dashboard needs that must track the served graph rather than be authored.

    the served graphs — it should be linked or centralized to the graph being served."* So every
    count here is a Cypher aggregate computed at request time. Re-load the graph and this endpoint
    reports the new graph with no code change and no doc to remember to edit.

     Precision is the one thing that cannot be computed from the graph, and it is handled by
    JOINING, not by hardcoding. A lane's precision comes from an AUDIT — a blind judge over a
    sample — and no amount of Cypher recovers it. `data/lane_precision.json` is the single source
    of truth; this endpoint counts lanes FROM the graph and attaches a rate where one exists.
    A lane the graph has and the file does not is returned **UNMEASURED**, which is the honest
    default and the reason this is a join rather than a copy: a lane that appears after a re-bake
    shows up immediately, flagged, instead of silently inheriting a sibling's number.

     This extends `e.lane_quality` (already stamped by the loader, 16.7% coverage — enzyme only)
    rather than adding a second mechanism. The loader can stamp from the same file on the next run.
"""
    import json as _json
    import pathlib as _p
    _repo = _p.Path(__file__).resolve().parents[2]

    prof: dict = {}

    # ── composition: lanes as the graph actually holds them ────────────────────────────────────
    lane_cypher = (
        "MATCH (a)-[r]->(b) WHERE NOT a:Paper AND NOT b:Paper "
        "RETURN coalesce(a.primary_class, [l IN labels(a) WHERE l <> 'Entity'][0]) AS src_class, type(r) AS edge_type, "
        "coalesce(b.primary_class, [l IN labels(b) WHERE l <> 'Entity'][0]) AS dst_class, count(*) AS n ORDER BY n DESC")
    q.assert_read_only(lane_cypher)
    lanes = run(lane_cypher, {}) or []

    # ONE index, shared with `/api/evidence` — see `_lane_precision_index`. Building a second copy
    # here is what let the two endpoints drift apart in the first place.
    by_match = _lane_precision_index()

    rows, measured_edges, total_edges = [], 0, 0
    for l in lanes:
        sig = f"{l['src_class']}-{l['edge_type']}->{l['dst_class']}"
        hit = by_match.get(sig)
        total_edges += l["n"]
        if hit:
            measured_edges += l["n"]
        rows.append({"lane": sig, "edges": l["n"], "precision": hit})
    prof["lanes"] = rows
    prof["coverage"] = {
        "edges_total": total_edges, "edges_with_precision": measured_edges,
        "pct": round(100 * measured_edges / total_edges, 1) if total_edges else 0.0,
        "_note": "Edges sitting in a lane that has a measured precision. NOT an accuracy figure.",
    }

    # ── evidence depth: how many sentences stand behind an edge ────────────────────────────────
    depth_cypher = (
        "MATCH -[r]-> WHERE r.ev_sentences IS NOT NULL "
        "WITH size(r.ev_sentences) AS k "
        "RETURN CASE WHEN k <= 1 THEN '1' WHEN k <= 3 THEN '2-3' WHEN k <= 10 THEN '4-10' "
        "ELSE '11+' END AS bucket, count(*) AS n")
    q.assert_read_only(depth_cypher)
    prof["evidence_depth"] = run(depth_cypher, {}) or []

    # ── connectivity: how much of the graph is periphery ───────────────────────────────────────
    deg_cypher = (
        "MATCH (n:Entity) OPTIONAL MATCH (n)-[e]-(m) WHERE NOT m:Paper "
        "WITH n, count(e) AS d "
        "RETURN CASE WHEN d = 0 THEN '0 (orphan)' WHEN d = 1 THEN '1' WHEN d <= 5 THEN '2-5' "
        "WHEN d <= 20 THEN '6-20' WHEN d <= 100 THEN '21-100' ELSE '100+' END AS bucket, "
        "count(*) AS n")
    q.assert_read_only(deg_cypher)
    prof["connectivity"] = run(deg_cypher, {}) or []

    # ── corpus profile: what the underlying literature is ABOUT (scope disclosure) ─────────────
    mesh_cypher = ("MATCH (p:Paper) WHERE p.mesh IS NOT NULL UNWIND p.mesh AS term "
                   "RETURN term, count(*) AS n ORDER BY n DESC LIMIT 15")
    q.assert_read_only(mesh_cypher)
    paper_cypher = ("MATCH (p:Paper) RETURN count(p) AS papers, "
                    "count(CASE WHEN p.mesh IS NOT NULL AND size(p.mesh) > 0 THEN 1 END) AS with_mesh")
    q.assert_read_only(paper_cypher)
    prof["corpus"] = {"top_mesh": run(mesh_cypher, {}) or [],
                      **((run(paper_cypher, {}) or [{}])[0])}

    # ── integrity: small counts that should be ZERO or explained ───────────────────────────────
    integ_cypher = (
        "MATCH (a)-[r]->(b) WHERE a.id = b.id RETURN count(r) AS self_pairs")
    multi_cypher = ("MATCH (n:Entity) WHERE size([l IN labels(n) WHERE l <> 'Entity']) > 1 "
                    "RETURN count(n) AS multi_class, "
                    "count(CASE WHEN n.primary_class IS NULL THEN 1 END) AS "
                    "multi_class_unadjudicated")
    rank_cypher = ("MATCH (n) WHERE n.taxon_rank IS NOT NULL RETURN count(n) AS above_genus")
    for c in (integ_cypher, multi_cypher, rank_cypher):
        q.assert_read_only(c)
    prof["integrity"] = {
        **((run(integ_cypher, {}) or [{}])[0]),
        **((run(multi_cypher, {}) or [{}])[0]),
        **((run(rank_cypher, {}) or [{}])[0]),
        "_note": "self_pairs are FABRICATED edges (src == dst) and should be 0. multi_class is "
                 "EXPECTED but BOUNDED, and the bound is the point: after the 2026-08-13 TIER-3 "
                 "adjudication (4 blind Opus judges, 188/188) the only nodes that may carry two "
                 "classes are the ones a judge called DUAL_ROLE — 6 in the served graph, each "
                 "stamped with primary_class + also_valid_classes. rankl is NO LONGER one of them: "
                 "it was adjudicated Cytokine-only (a TNF-superfamily ligand, not a receptor) and "
                 "the surplus label was removed 2026-08-18. A multi_class node WITHOUT "
                 "primary_class is therefore an unadjudicated conflict, not a dual role. "
                 "above_genus counts nodes carrying taxon_rank, the roll-up tier.",
    }
    return prof


@app.get("/api/dashboard/literature")
def dashboard_literature() -> dict:
    """Where the data came from — the harvested corpus, and how much of it reached the graph.

     This describes the **INPUT CORPUS**, not the served graph, and the distinction is the whole
    Reason the endpoint is shaped this way. `harvest` is a frozen $0 measurement produced by
    `scripts/eda_axis_by_year.py` (count-only esearch, no key); `graph` is a live Cypher count. They
    are different instruments over different populations and the client renders them as a two-step
    funnel so neither can be quoted as the other.

     The per-domain curves cannot be carried to the graph-cited papers, and no future caller
    SHOULD TRY. The production harvest ran as a SINGLE UNION esearch —
    `microbiome AND (axis1 OR ... OR axis8) NOT(...)` — so it returned the union idlist only and
    `PaperRecord.query` stores the whole union string on every record
. Per-axis attribution was never recorded and cannot be
    recovered from local data. The eight curves here come from eight SEPARATE count-only queries
    against current PubMed; they are per-domain literature VOLUME, not a partition of anything, and
    they say nothing about which domain any individual harvested paper belongs to.

     Three caveats travel in `meta` and the client renders them on the panel, not in a footnote,
    because each one can make a reader wrong on its own:
      * axes OVERLAP — a paper matching N axes is counted in N curves, so sum-of-axes > union and
        the curves must never be stacked or summed;
      * recent years are INCOMPLETE — PubMed indexing lag, current year partial;
      * the esearch basis is CURRENT PubMed state, which drifts, while `ondisk_total` is the frozen
        realized corpus Stage-A actually ran on. The two are close but not the same measurement.

     `available: false` is a first-class response, not an error. The artifact lives under
    `artifacts/`, which the deployment sync excludes by default; the client degrades to the live
    graph count alone rather than showing a broken panel. See `app/README.md` for the sync
    exception that ships this one 7 KB file.
"""
    import json as _json

    harvest = None
    err = None
    src = ROOT / "artifacts" / "axis_yield_by_year.json"
    try:
        harvest = _json.loads(src.read_text(encoding="utf-8"))
    except FileNotFoundError:
        err = "artifacts/axis_yield_by_year.json is not present on this host"
    except Exception as e:  # malformed artifact — report it rather than 500 the dashboard
        err = f"{type(e).__name__}: {e}"

    paper_cypher = ("MATCH (p:Paper) RETURN count(p) AS papers, "
                    "count(CASE WHEN p.mesh IS NOT NULL AND size(p.mesh) > 0 THEN 1 END) "
                    "AS with_mesh")
    q.assert_read_only(paper_cypher)
    graph = (run(paper_cypher, {}) or [{}])[0]

    out: dict = {"available": harvest is not None, "graph": graph}
    if err:
        out["error"] = err
    if harvest:
        # `ondisk_all_years` covers 1935-2026; `ondisk_total` is the 1990+ window the curves use.
        # The FUNNEL headline must be the full realized corpus, not the windowed one, or it would
        # understate the harvest against a graph count that has no year window at all.
        all_years = harvest.get("ondisk_all_years") or {}
        out["harvest"] = harvest
        out["harvested_total"] = sum(int(v) for v in all_years.values()) or \
            sum(harvest.get("ondisk_total") or [])
        out["domains"] = len(harvest.get("axis_totals") or {})
        out["source"] = "artifacts/axis_yield_by_year.json (scripts/eda_axis_by_year.py)"
    return out


@app.get("/api/entity/card")
def entity_card(name: str = "", curie: str = "") -> dict:
    """Everything we know ABOUT one entity, for the summary card — not its neighbourhood.

     Why this is a separate endpoint from `/api/ask/explore`. `explore` answers *"what is this
    connected to"* and returns up to `limit` edges plus a second count query. A card answers *"what
    IS this"* and must be cheap enough to fire on every node click. Reusing `explore` would pull
    hundreds of evidence sentences to render a header.

     It resolves by `curie` when given one, and that is the point. Node names are NOT unique —
    `vibrio cholerae` is both a Microbe (NCBITaxon:666) and an Outcome (DOID:1498), and `rankl`
    carries BOTH the Cytokine and Receptor labels on ONE node. A card keyed on name alone would
    silently merge the first pair and mis-describe the second. Callers holding a grounding pass it;
    callers holding only a name get `ambiguous: true` and the full candidate list rather than an
    arbitrary pick.

     The external-link URL is deliberately **NOT** BUILT HERE. `app/frontend/src/lib/curie.ts`
    holds a Measured prefix-rewrite map (`NCBITaxon`→`taxonomy`, `UniProtKB`→`uniprot`, `EC`→
    `ec-code`) with the note that a naive concatenation 404s on 45.9% of nodes, plus the record of
    how restoring the Enzyme lane introduced a prefix the map had never seen. Re-implementing that
    map in Python would put the same measured knowledge in two files and let them drift — §2a-bis,
    which this project has already paid for. The card returns the raw `grounding`; the client calls
    its own `identifiersUrl`.
"""
    from app.backend import chebi_roles

    if not (name or "").strip() and not (curie or "").strip():
        raise HTTPException(400, "pass ?name= or ?curie=")

    if (curie or "").strip():
        node_cypher = ("MATCH (n) WHERE n.grounding = $curie AND NOT n:Paper "
                       "RETURN n.id AS id, n.name AS name, n.grounding AS grounding, "
                       "[l IN labels(n) WHERE l <> 'Entity'] AS classes, n.taxon_rank AS taxon_rank")
        params: dict = {"curie": curie.strip()}
    else:
        node_cypher = ("MATCH (n) WHERE n.name = $name AND NOT n:Paper "
                       "RETURN n.id AS id, n.name AS name, n.grounding AS grounding, "
                       "[l IN labels(n) WHERE l <> 'Entity'] AS classes, n.taxon_rank AS taxon_rank")
        params = {"name": name.strip().lower()}
    q.assert_read_only(node_cypher)
    nodes = run(node_cypher, params) or []
    if not nodes:
        return {"found": False, "asked": name or curie,
                "reason": "no node in this graph carries that name or grounding"}

    # Grounding contract, mirrored in the ui: exact-match-or-null. A node with no grounding gets
    # no link — never a guessed one (`identifiersUrl` returns null and the client omits the anchor).
    cards = []
    for nd in nodes:
        gr = nd.get("grounding")
        lanes_cypher = (
            "MATCH (a)-[r]-(b) WHERE a.id = $id AND NOT b:Paper "
            "RETURN type(r) AS edge_type, "
            "CASE WHEN startNode(r) = a THEN 'out' ELSE 'in' END AS direction, "
            "coalesce(b.primary_class, [l IN labels(b) WHERE l <> 'Entity'][0]) AS other_class, count(*) AS n "
            "ORDER BY n DESC LIMIT 12")
        q.assert_read_only(lanes_cypher)
        lanes = run(lanes_cypher, {"id": nd["id"]}) or []
        nb_cypher = (
            "MATCH (a)-[r]-(b) WHERE a.id = $id AND NOT b:Paper "
            "RETURN b.name AS name, b.grounding AS grounding, "
            "coalesce(b.primary_class, [l IN labels(b) WHERE l <> 'Entity'][0]) AS node_class, count(*) AS n "
            "ORDER BY n DESC LIMIT 8")
        q.assert_read_only(nb_cypher)
        neighbours = run(nb_cypher, {"id": nd["id"]}) or []
        deg_cypher = ("MATCH (a)-[r]-(b) WHERE a.id = $id AND NOT b:Paper "
                      "RETURN count(r) AS edges, count(DISTINCT b) AS neighbours")
        q.assert_read_only(deg_cypher)
        deg = (run(deg_cypher, {"id": nd["id"]}) or [{}])[0]
        cards.append({
            "id": nd["id"], "name": nd["name"], "grounding": gr,
            "classes": nd.get("classes") or [],
            "taxon_rank": nd.get("taxon_rank"),
            # The SUBTYPE axis — ChEBI has_role, projected at serve time. Absent for non-CHEBI
            # groundings, which is correct: the ontology simply does not assert roles for them.
            "role_facets": chebi_roles.roles_for(gr),
            "degree": {"edges": deg.get("edges"), "neighbours": deg.get("neighbours")},
            "lanes": lanes, "top_neighbours": neighbours,
        })

    return {
        "found": True, "asked": name or curie,
        "ambiguous": len(cards) > 1,
        "_ambiguity_note": (
            f"'{name or curie}' resolves to {len(cards)} DISTINCT nodes — "
            + "; ".join(f"{'/'.join(c['classes'])} {c['grounding']}" for c in cards)
            + ". They are different entities that share a name; pick one."
        ) if len(cards) > 1 else None,
        "cards": cards,
    }


@app.get("/api/ask/enzyme")
def ask_enzyme(microbe: str, limit: int = 30) -> dict:
    """"Which enzymes does <microbe> encode, and what do they catalyse?"

     This endpoint exists because nothing else in the ask layer could see the enzyme lane. Every
    preset names its lane explicitly in Cypher (`(m:Microbe)-[:PRODUCES|CONVERTS]->(:Metabolite)`
    and so on), so restoring 11,074 ENCODES + 818 CATALYZES on 2026-08-07 made them visible to the
    GENERIC surfaces — full graph, dashboard, search, evidence, export — and to NONE of the curated
    ones. A new lane is picked up automatically by anything that walks `(a)-[r]->(b)`; it is invisible
    to anything that names a relationship type.

     QUALITY: this lane carries 18.33% [10.56, 29.92] surface mis-binding (blind n=60, post-deny),
    the worst in the graph. `lane_quality` rides on every enzyme edge; it is NEVER pooled with the
    cytokine lanes (0.0% [0.00, 6.02])."""
    cypher = (
        "MATCH (m:Microbe)-[e:ENCODES]->(z:Enzyme) WHERE m.name = $microbe "
        "OPTIONAL MATCH (z)-[c:CATALYZES]->(x:Metabolite) "
        "RETURN z.name AS enzyme, z.grounding AS enzyme_id, "
        "type(e) AS a_type, e.support AS a_support, e.strength_tier AS a_tier, "
        "e.ev_pmids AS a_pmids, e.ev_sentences AS a_sentences, e.ev_conditions AS a_conditions, "
        "e.lane_quality AS lane_quality, "
        "collect(DISTINCT {metabolite: x.name, grounding: x.grounding, edge_type: type(c), "
        "                  support: c.support}) AS metabolites "
        "ORDER BY e.support DESC LIMIT $limit")
    q.assert_read_only(cypher)
    rows = run(cypher, {"microbe": microbe, "limit": int(limit) * 3})
    # Same parallel-edge collapse every other preset needs: one row per edge means an enzyme
    # reachable by more than one relationship renders twice.
    best: dict = {}
    for r in rows:
        k = r["enzyme"]
        if k not in best or (r.get("a_support") or 0) > (best[k].get("a_support") or 0):
            best[k] = r
    rows = sorted(best.values(), key=lambda r: -(r.get("a_support") or 0))[: int(limit)]
    items = []
    for r in rows:
        seen: dict = {}
        for x in (r.get("metabolites") or []):
            nm = x.get("metabolite")
            if not nm:
                continue
            if nm not in seen or (x.get("support") or 0) > (seen[nm].get("support") or 0):
                seen[nm] = x
        mets = sorted(seen.values(), key=lambda x: -(x.get("support") or 0))
        items.append({"enzyme": r["enzyme"], "enzyme_id": r["enzyme_id"],
                      "encodes": _hop(r, "a"), "metabolites": mets[:8],
                      "n_metabolites": len(mets), "lane_quality": r.get("lane_quality")})
    return {"question": "enzyme", "microbe": microbe, "n": len(items),
            "n_catalysing": sum(1 for i in items if i["n_metabolites"]), "items": items,
            "quality_note": "Enzyme lane: 18.33% [10.56, 29.92] surface mis-binding (blind n=60, "
                            "post-deny, row-weighted). Not comparable to the cytokine lanes."}


@app.get("/api/ask/conflict-outcomes")
def ask_conflict_outcomes(limit: int = 25) -> dict:
    """"Which outcomes carry the most conflicting evidence?" — the conditional-truth surface, ranked.

    Descriptive only. 149 outcomes carry >=1 entity with opposing signed edges (verified 2026-07-31).
    `with_conditions` counts how many of those pairs have a verbatim condition span on BOTH sides —
    0 on a graph built before the loader carried `condition`, which is why the count is shown.

     `positive_support` / `negative_support` are split out so the client can draw the BALANCE of a
    disagreement, not only its volume. A single "total_support" number cannot distinguish an outcome
    the literature is evenly torn over from one where nine papers say yes and one says no, and those
    are different findings — measured on the served graph, `diarrhea` runs 79% positive while
    `depression` runs 43%, and the old response rendered both as one bar.

     The per-pair aggregation is deliberate and its necessity was measured, not assumed. The
    previous shape matched `(a)-[pos]->(o), (a)-[neg]->(o)` and summed over the cartesian product,
    so an entity with P positive and N negative edges contributes each positive N times and each
    negative P times — which would distort the very ratio this endpoint now reports. Checked against
    the live graph before rewriting: inflation is **1.00x on all top-10 outcomes**, because the
    loader aggregates to at most ONE relationship per (src, type, dst) and the product is 1x1. So
    the old totals were CORRECT and this is not a bug fix. It is rewritten anyway because the
    per-pair form does not DEPEND on that invariant holding, and it measured faster on the same
    graph (0.78s vs 1.65s). If the loader ever emits parallel edges, this shape stays right.
"""
    cypher = (
        "MATCH (a)-[:POSITIVELY_ASSOCIATED_WITH]->(o:Outcome) "
        "WHERE EXISTS { MATCH (a)-[:NEGATIVELY_ASSOCIATED_WITH]->(o) } "
        "WITH DISTINCT o, a "
        "WITH o, a, "
        "  reduce(s=0, x IN [(a)-[p:POSITIVELY_ASSOCIATED_WITH]->(o) | coalesce(p.support,0)] "
        "         | s + x) AS ps, "
        "  reduce(s=0, x IN [(a)-[n:NEGATIVELY_ASSOCIATED_WITH]->(o) | coalesce(n.support,0)] "
        "         | s + x) AS ns, "
        "  (any(x IN [(a)-[p:POSITIVELY_ASSOCIATED_WITH]->(o) | coalesce(p.has_condition,false)] "
        "       WHERE x) AND "
        "   any(x IN [(a)-[n:NEGATIVELY_ASSOCIATED_WITH]->(o) | coalesce(n.has_condition,false)] "
        "       WHERE x)) AS both_cond "
        "WITH o, count(a) AS conflicting, sum(ps) AS positive_support, "
        "     sum(ns) AS negative_support, "
        "     sum(CASE WHEN both_cond THEN 1 ELSE 0 END) AS with_conditions "
        "RETURN o.name AS outcome, o.grounding AS outcome_id, conflicting, "
        "       positive_support, negative_support, "
        "       positive_support + negative_support AS total_support, with_conditions "
        "ORDER BY conflicting DESC, total_support DESC LIMIT $limit")
    q.assert_read_only(cypher)
    rows = run(cypher, {"limit": int(limit)})
    return {"question": "conflict_outcomes", "n": len(rows), "items": rows,
            "condition_available": any((r.get("with_conditions") or 0) > 0 for r in rows),
            "note": "Descriptive only — nothing is resolved, ranked away or dropped. Ranking is by "
                    "how many entities carry opposing evidence, not by which side is right. The "
                    "positive/negative split is the BALANCE of the disagreement and likewise makes "
                    "no claim about which side the evidence favours."}


@app.get("/api/export")
def export_csv(request: Request, tier: str = "all", lane: str = "all", model_system: str = "all",
               limit: int = 5000) -> StreamingResponse:
    """CSV of the CURRENT VIEW's edges, WITH the evidence. Someone who finds something takes it.

    Carries src/dst + their CURIEs, edge type, tier, lane, support, strength, hedged, provenance
    tier, and the PMIDs / VERBATIM SENTENCES / CONDITION SPANS — one row per edge, evidence
    pipe-joined so the file stays a flat CSV a spreadsheet can open.

     `limit` is REAL and is reported in the filename and a trailing comment row, because a
    silently truncated export is a lie about the graph. Default 5,000 of ~25,751."""
    # The bulk sentence path — this is what sign-in exists to protect. One request here carries
    # thousands of verbatim source sentences, i.e. the provenance corpus itself, which is the
    # project's protected novelty. Blocked signed-out, rate-limited signed-in. No-op unconfigured.
    user = auth.require_user(request)
    auth.rate_limit(request, user, "export_user")
    cypher = (
        "MATCH (a)-[r]->(b) WHERE NOT a:Paper AND NOT b:Paper "
        "RETURN a.name AS src, a.grounding AS src_id, [l IN labels(a) WHERE l<>'Entity'] AS src_class, "
        "       b.name AS dst, b.grounding AS dst_id, [l IN labels(b) WHERE l<>'Entity'] AS dst_class, "
        "       type(r) AS edge_type, r.support AS support, r.strength_tier AS strength_tier, "
        "       r.hedged AS hedged, r.provenance_tier AS provenance_tier, "
        "       r.model_systems AS model_systems, r.ev_pmids AS ev_pmids, "
        "       r.ev_sentences AS ev_sentences, r.ev_conditions AS ev_conditions")
    q.assert_read_only(cypher)
    rows = run(cypher, {})

    wanted_lane = None if lane == "all" else lane
    wanted_ms = None if model_system == "all" else model_system

    def keep(r: dict) -> bool:
        et = r.get("edge_type")
        t = "mechanistic" if et in MECHANISTIC else "association"
        if tier != "all" and t != tier:
            return False
        if wanted_lane and f"{r.get('src_class')}->{r.get('dst_class')}" != wanted_lane:
            return False
        if wanted_ms and wanted_ms not in (r.get("model_systems") or []):
            return False
        return True

    kept = [r for r in rows if keep(r)]
    truncated = len(kept) > limit

    def gen():
        import csv
        import io
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["src", "src_curie", "src_class", "edge_type", "dst", "dst_curie", "dst_class",
                    "tier", "lane", "support", "strength_tier", "hedged", "provenance_tier",
                    "model_systems", "pmids", "sentences", "conditions"])
        yield buf.getvalue(); buf.seek(0); buf.truncate(0)
        for r in kept[:limit]:
            et = r.get("edge_type")
            conds = [c for c in (r.get("ev_conditions") or []) if c]
            w.writerow([
                r.get("src"), r.get("src_id"), r.get("src_class"), et,
                r.get("dst"), r.get("dst_id"), r.get("dst_class"),
                "mechanistic" if et in MECHANISTIC else "association",
                f"{r.get('src_class')}->{r.get('dst_class')}",
                r.get("support"), r.get("strength_tier"),
                "yes" if r.get("hedged") else "no", r.get("provenance_tier"),
                "|".join(r.get("model_systems") or []),
                "|".join(str(x) for x in (r.get("ev_pmids") or []) if x),
                " | ".join((r.get("ev_sentences") or [])),
                " | ".join(conds),
            ])
            yield buf.getvalue(); buf.seek(0); buf.truncate(0)
        if truncated:
            w.writerow([f"# TRUNCATED: {limit} of {len(kept)} matching edges exported. "
                        f"Raise ?limit= to get the rest."])
            yield buf.getvalue()

    name = f"biometrail_{tier}_{(lane or 'all').replace('->','-')}_{min(len(kept), limit)}edges.csv"
    return StreamingResponse(gen(), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.get("/api/evidence")
def evidence_drilldown(request: Request, src: str, dst: str) -> dict:
    """Evidence drill-down for an edge: the cited PMIDs + VERBATIM sentences (the protected
    novelty — never an LLM paraphrase) + the edge's model-system tags + Evidence Strength tier."""
    # Open either way — this is one edge, and it is the click every visitor makes to check a claim.
    # Blocking it would gut the demonstration the app exists to give. What differs is the CEILING:
    # a signed-out caller gets a tight window, a signed-in one a generous one, so casual bulk
    # harvesting of the corpus one edge at a time is bounded without breaking the honest use.
    user = auth.current_user(request)
    auth.rate_limit(request, user, "evidence_user" if user else "evidence_anon")
    cypher = (
        "MATCH (a {name:$src})-[r]->(b {name:$dst}) "
        "RETURN type(r) AS edge_type, r.pmids AS pmids, r.sentences AS sentences, "
        "r.ev_pmids AS ev_pmids, r.ev_sentences AS ev_sentences, "
        # CONDITION — index-aligned with ev_sentences, exactly as ev_pmids is. Served on 42,899 of
        # 55,480 relationships (77.3%) since the 2026-07-31 reload. Each entry is a VERBATIM span of
        # its own sentence (validate_edge raises otherwise), which is what makes rendering it a
        # checkable claim rather than prose. Absent from this RETURN until 2026-07-31 — the drawer
        # could not show conditions because the endpoint never sent them.
        "r.ev_conditions AS ev_conditions, r.ev_condition_kinds AS ev_condition_kinds, "
        # PROVENANCE VERDICT per sentence, index-aligned with ev_sentences. CONFIRMED = the sentence
        # is a verbatim substring of the cited paper's local full text. UNVERIFIABLE = no local full
        # text for that PMID — FAIL-OPEN, never forgery. NOT_FOUND = full text present, sentence
        # absent. Census over all 55,480 rels / 242,341 evidence rows, 2026-07-31: 210,541 CONFIRMED,
        # 31,800 UNVERIFIABLE, 0 NOT_FOUND. The verifier was decoy-tested (wrong-paper 195/200,
        # mutated 200/200) so a zero here is a measurement, not an inert check.
        "r.ev_prov_verdicts AS ev_prov_verdicts, "
        "r.model_systems AS model_systems, r.strength_tier AS strength_tier, "
        "r.study_quality_tier AS study_quality_tier, "
        # ── DEPTH ADDED 2026-08-12. Everything below was populated on all 81,424 RELATIONSHIPS
        # and served on NONE of them. The graph was richer than the product for months; these are
        # not new measurements, they are facets that already existed and never reached a reader.
        #
        # SHA-1, index-aligned with ev_sentences. `neo4j_load_spine.py:456` computes it at load
        # time via `attach_sentence_sha1s`, so ev_sentence_sha1s[i] re-verifies ev_sentences[i].
        # This is the receipt in its visible form. The whole differentiator is that a reader can
        # check an edge against the sentence that produced it; without the hash they can read the
        # sentence but cannot tell whether it is the one the pipeline actually hashed.
        "r.ev_sentence_sha1s AS ev_sentence_sha1s, "
        # REPRODUCIBILITY STAMPS — which vocabulary, which gate stack, which run built this edge.
        # 100% populated. A reviewer asking "which build produced this claim?" previously had no
        # way to answer from the product, only from the repo.
        "r.vocab_versions AS vocab_versions, r.ev_vocab_versions AS ev_vocab_versions, "
        "r.gate_stack_versions AS gate_stack_versions, r.run_manifest_ids AS run_manifest_ids, "
        # SUBSTRATE — index-aligned. Carries what CONVERTS/CATALYZES otherwise drop (primary ->
        # secondary bile acid). Sparse (~5% of emitted edges) but mechanistically load-bearing
        # where present, and a null renders as absent rather than as a claim.
        "r.ev_substrates AS ev_substrates, "
        # CITATION CONTEXT — direct assertion vs cited_proxy (the paper is reporting someone
        # else's finding). Two edges with identical provenance are NOT equally strong if one is a
        # second-hand citation, and the reader could not previously tell them apart.
        "r.citation_context AS citation_context, r.hedged AS hedged, "
        # QUALITY TIERS already computed at load: provenance (is the sentence verifiable in local
        # full text), corroboration (how many independent papers), and the confirmed/total counts
        # behind them.
        "r.provenance_tier AS provenance_tier, r.corroboration_tier AS corroboration_tier, "
        "r.prov_confirmed AS prov_confirmed, r.prov_total AS prov_total, "
        "r.primary_support AS primary_support, r.support AS support, "
        # PER-LANE TRUST — how often this KIND of edge is wrong.
        #
        # `r.lane_quality` is the stale half and is no longer what the ui reads. The loader
        # stamps it, and it only ever covered the enzyme lane (13,573 of 81,424 rels = 16.7%), so
        # a `Microbe-PRODUCES->Metabolite` edge came back null and rendered UNMEASURED while
        # `data/lane_precision.json` has held 96.1% (n=80, held-out expert) for that lane all along.
        # It is still SELECTED so the raw property stays inspectable and so a future loader run that
        # populates it can be compared against the join, but `lane_precision` below is authoritative.
        "r.lane_quality AS lane_quality, r.lane_mis_binding_pct AS lane_mis_binding_pct, "
        # The join key: endpoint classes + predicate is exactly the signature `lane_precision.json`
        # matches on, and it is derived from the graph rather than stored, so it cannot go stale.
        # DISTINCT ALIASES. This RETURN already carries `src_class`/`dst_class` as LISTS of
        # labels for the drawer's badges; re-using those names for the scalar join key is a
        # duplicate alias and Cypher rejects the whole query.
        "[l IN labels(a) WHERE l <> \'Entity\'][0] AS lane_src_class, "
        "[l IN labels(b) WHERE l <> \'Entity\'][0] AS lane_dst_class, type(r) AS lane_edge_type"
        # Deliberately not served: `strength_score`. It is recorded as DEGENERATE in this project's
        # own notes (corroboration count wearing the name of a credibility score). Exposing a
        # number a reader would take as confidence, when we know it does not mean that, is worse
        # than exposing nothing. `strength_tier` above is the honest coarse form and IS served.
    )
    q.assert_read_only(cypher)
    rows = run(cypher, {"src": src, "dst": dst})
    if not rows:
        raise HTTPException(404, f"no edge {src!r} -> {dst!r}")
    # Joined here, not stored. Same index the dashboard uses, so the two surfaces cannot report
    # different trust for the same edge — which they did until 2026-08-17.
    for row in rows:
        row["lane_precision"] = _lane_precision_for(
            row.get("lane_src_class"), row.get("lane_edge_type"), row.get("lane_dst_class"))
    return {"src": src, "dst": dst, "edges": rows}


@app.get("/api/ask/outcome")
def ask_outcome(outcome: str, limit: int = 40) -> dict:
    """"For OUTCOME X, what evidence exists, and of what kind?"

     This is the clinician query from the project documentation — "for outcome X, what microbe / metabolite /
    receptor evidence exists" — and until now no endpoint answered it. `conflicts` shows only where
    sources DISAGREE; the far commoner question is simply "what is related to dementia at all".

    Returns every entity associated with the outcome, grouped by node class so the answer preserves
    the spine (a metabolite and a cytokine are different kinds of evidence, not interchangeable
    rows), each with its edge type, corroboration, and the cited sentences.
"""
    cypher = (
        "MATCH (a)-[r:" + _SIGNED + "]->(o:Outcome) WHERE o.name = $outcome "
        "RETURN a.name AS entity, a.grounding AS grounding, "
        "coalesce(a.primary_class, [l IN labels(a) WHERE l <> 'Entity'][0]) AS node_class, "
        "type(r) AS edge_type, r.support AS support, r.strength_tier AS strength_tier, "
        "r.ev_pmids AS pmids, r.ev_sentences AS sentences "
        "ORDER BY r.support DESC, a.name LIMIT $limit")
    q.assert_read_only(cypher)
    rows = run(cypher, {"outcome": outcome, "limit": int(limit)})

    by_class: dict[str, list] = {}
    for r in rows:
        by_class.setdefault(r.get("node_class") or "Unknown", []).append(r)
    return {
        "outcome": outcome,
        "n_entities": len(rows),
        "by_class": by_class,
        "classes_present": sorted(by_class),
        "_note": "grouped by node class because the spine distinguishes kinds of evidence; an empty "
                 "class is a real finding (that lane holds nothing for this outcome), not an error.",
    }


# Natural-language front door
#
# The five /api/ask/* endpoints above already return CITED traversals — the utility test in
# the project documentation What they required was that the caller already know which query they wanted and
# spell the entity exactly. This adds the missing front door and NOTHING else: the model routes and
# narrates, the graph answers. See app/backend/ask_nl.py for why that split is load-bearing.
def ask_executors(limit: int = 25) -> dict:
    """tool name -> callable, for the natural-language router.

     Module-level and public on purpose. This was a local inside `ask_nl`, which meant nothing
    could check it — a tool declared in `ask_nl.TOOLS` with no executor here would raise `KeyError`
    only when a user happened to ask a question that routed to it. That is the DECLARED-NOT-WIRED
    failure mode this repo has recorded seven times, and it is caught by a test only if the mapping
    is reachable from outside. `tests/test_ask_tool_coverage.py` asserts both directions.
"""
    return {
        "path": lambda microbe, outcome: ask_path(microbe=microbe, outcome=outcome, limit=limit),
        "metabolite_outcome": lambda metabolite, outcome: ask_metabolite_outcome(
            metabolite=metabolite, outcome=outcome, limit=limit),
        "pathway": lambda pathway: ask_pathway(pathway=pathway, limit=limit),
        "enzyme_activity": lambda enzyme: ask_enzyme_activity(enzyme=enzyme, limit=limit),
        "cytokine": lambda cytokine: ask_cytokine(cytokine=cytokine, limit=limit),
        "binders": lambda receptor: ask_binders(receptor=receptor, limit=limit),
        "produces": lambda microbe: ask_produces(microbe=microbe, limit=limit),
        "enzyme": lambda microbe: ask_enzyme(microbe=microbe, limit=limit),
        "outcome": lambda outcome: ask_outcome(outcome=outcome, limit=limit),
        "conflicts": lambda outcome: ask_conflicts(outcome=outcome, limit=limit),
        "conflict_outcomes": lambda: ask_conflict_outcomes(limit=limit),
        "explore": lambda entity: ask_explore(entity=entity, limit=max(60, limit)),
    }


_RESOLVE_CACHE: dict[tuple, "entity_resolution.Resolution"] = {}


def resolve_entity_full(name: str, label: str) -> "entity_resolution.Resolution":
    """Resolve to a node AND report how — stage, ambiguity, the alternatives not chosen.

     Still the guard that keeps a hallucinated name out of a Cypher parameter: only what the graph
    confirms is executed, and a miss is a refusal, never a guess.

     What changed, and the bug that forced it. The previous body took the
    top substring match at LIMIT 1 and returned a bare string, so a broad question silently
    collapsed onto one narrow node:

        "cancer"        -> colorectal cancer            (367 edges)
        "inflammation"  -> intestinal inflammation      (655 edges)
        "bowel disease" -> inflammatory bowel disease 1 (2 edges — a rare Mendelian subtype)

    Every downstream Cypher was then CORRECTLY scoped to that node, so the answer came back with
    real PMIDs and real verbatim sentences — about a question the user never asked. This is context
    poisoning arriving through RESOLUTION rather than retrieval, and it is harder to catch than the
    vector-database kind: there, the poisoned rows are visibly off-topic; here every row is
    perfectly on-topic for the wrong entity. **Per-edge provenance verification cannot see it,
    because no individual edge is wrong.** Correct provenance and a responsive answer are different
    properties, and we had been treating the first as evidence of the second.

    The fix is DISCLOSURE, not a behaviour change: the same node still resolves, but the caller now
    learns it was a substring hit, that it was ambiguous, and what else matched — so the narrowing
    is visible. Escalating to refuse-and-ask needs the substring-firing RATE, which
    an internal audit artifact is now accumulating; an unmeasured problem does
    not justify changing what users get back.
"""
    key = (name.strip().lower(), label)
    if key not in _RESOLVE_CACHE:
        _RESOLVE_CACHE[key] = entity_resolution.resolve(name, label, run=run)
    return _RESOLVE_CACHE[key]


def resolve_entity(name: str, label: str) -> str | None:
    """str-or-None view of the above, kept because `ask_nl.answer` takes this as a callable.

    Deliberately a thin projection rather than a second implementation: two resolvers would drift,
    and the injection seam in `ask_nl` is exactly what lets one substitution reach every caller.
"""
    return resolve_entity_full(name, label).get("name")


@app.get("/api/ask/nl")
def ask_nl(request: Request, q_: str = Query(..., alias="q"), limit: int = 25) -> dict:
    """Ask in plain language. Returns the prose AND the rows it was written from.

    Both are returned deliberately: the prose is a convenience, the rows are the evidence. A client
    should render citations from `rows` — never parse them out of `answer`.

     A caller's key arrives as the `X-Gemini-Key` header and must never become a query parameter.
    This is a GET, and uvicorn's access log writes the full request line — verified in this repo's
    own `~/app/uvicorn.log`, which contains entries like
    `"GET /api/ask/nl?q=what%20is%20related%20to%20dementia%3F&limit=10 HTTP/1.1" 503`.
    A key in the URL would therefore be written to that log, to Cloudflare's request logs, and to
    the visitor's own browser history — leaking THEIR credential, not ours. Headers appear in none
    of those. Anything that later adds a `key=` parameter here reintroduces that leak.
"""
    # Every call costs money — WHOSE money depends on the deployment. With `GEMINI_API_KEY` set the
    # host pays; without it the caller must bring a key (`ask_nl.server_key_present`). Either way
    # sign-in gates the endpoint and the sliding window bounds it.
    user = auth.require_user(request)
    auth.rate_limit(request, user, "nl_user")

    from app.backend import ask_nl as nl

    user_key = (request.headers.get("x-gemini-key") or "").strip()
    executors = ask_executors(limit)
    try:
        out = nl.answer(q_, executors=executors, resolve_entity=resolve_entity,
                        user_key=user_key)
    except RuntimeError as e:                      # missing key / missing client — not a 500
        raise HTTPException(503, str(e)) from e
    except Exception as e:
        # A REJECTED **CALLER** Key is a 502, NOT A 500 with a stack trace. Measured 2026-08-17:
        # a bad `X-Gemini-Key` made the OpenAI client raise `AuthenticationError`, which is not a
        # RuntimeError, so it escaped the handler above and returned an HTML 500 the frontend could
        # not even parse as JSON. The user's own credential is the single most likely thing to be
        # wrong here — a typo, an expired key, a project without the API enabled — so it has to come
        # back as an actionable sentence rather than as "the site is broken".
        #
        # The provider's text is not echoed. It can embed the request it rejected, and this is
        # the one path carrying somebody else's secret; a well-meaning `str(e)` here is how a key
        # ends up in a client-side error toast and then in a screenshot.
        # `BadRequestError` is in this list because gemini returns 400, NOT 401, for a bad key.
        # Measured 2026-08-17 with a deliberately malformed key: the client raised BadRequestError,
        # so an auth-only match fell through to the generic message and told a user with a typo'd
        # key that "the model call failed (BadRequestError)" — true, and useless. When the caller
        # supplied a key, it is by far the likeliest thing that is wrong.
        name = type(e).__name__
        if user_key and any(w in name.lower() for w in ("auth", "permission", "badrequest")):
            raise HTTPException(
                502, "Google rejected that API key. Check it at aistudio.google.com/apikey — it may "
                     "be mistyped, revoked, or from a project without the Gemini API enabled.") from e
        raise HTTPException(
            502, f"The model call failed ({name}). The worked examples and every cited sentence "
                 "still work without it.") from e

    # Disclose how each entity was resolved. `args` holds the node names the query actually ran
    # on; re-reading them from the cache is free and turns a silent narrowing into a visible one.
    # Without this the client cannot distinguish "you asked about colorectal cancer" from "you
    # asked about cancer and we picked colorectal cancer for you" — and those produce identical,
    # equally well-cited answers. See resolve_entity_full for the measured failure.
    resolved_names = set((out.get("args") or {}).values())
    disclosures = [
        {"arg": arg, "asked": res.get("asked"), "resolved_to": res.get("name"),
         "stage": res.get("stage"), "ambiguous": res.get("ambiguous"),
         "alternatives": res.get("alternatives") or []}
        for arg, name in (out.get("args") or {}).items()
        for res in _RESOLVE_CACHE.values()
        if res.get("name") == name and res.get("stage") != entity_resolution.STAGE_EXACT
    ]
    # De-duplicate: the cache may hold several askings that landed on the same node.
    seen_args: set = set()
    disclosures = [d for d in disclosures
                   if not (d["arg"] in seen_args or seen_args.add(d["arg"]))]
    if disclosures and resolved_names:
        out["resolution_disclosures"] = disclosures
        out["_resolution_note"] = ("One or more entities were matched by SUBSTRING, not exactly. "
                                   "The answer is scoped to `resolved_to`, which may be narrower "
                                   "than what was asked; `alternatives` lists what was not chosen.")
    return out


# ── serve the built SPA (mounted LAST, on purpose) ─────────────────────────────────────────────
# This mount must be the last route registered. StaticFiles(html=True) at "/" is a catch-all; a
# route declared after it is shadowed and silently never reached. Registering it here — at the very
# bottom of the module — is what keeps every /api/ route above it reachable.
#
# Why it exists: until now the backend did not serve `app/frontend/dist`, so the SPA was reachable
# only through the Vite DEV server. That is a development process with no TLS and no hardening, and
# it made a single-origin deployment impossible — `app/README.md` listed the missing mount as a
# publish blocker. With this, one uvicorn process behind one reverse proxy serves both the API and
# the app, which is also what makes the Cloudflare Tunnel recommendation actually deployable.
#
# Scope, stated so it is not over-read: the sign-in middleware gates `/api/` only, so the HTML
# and JS bundle are served to anonymous callers. That is not a data leak — the bundle contains no
# graph content and every datum still comes from a gated endpoint — but it does mean the app SHELL
# the edge, not a change here.
#
# It is CONDITIONAL on the build existing: a dev checkout with no `dist/` must still boot and serve
# the API. An unconditional mount would crash the server on a fresh clone, turning a missing
# frontend build into a total outage.
_SPA_DIR = Path(__file__).resolve().parents[2] / "app" / "frontend" / "dist"
if _SPA_DIR.is_dir() and (_SPA_DIR / "index.html").is_file():
    from fastapi.staticfiles import StaticFiles

    # html=True gives SPA semantics: unknown paths fall back to index.html so client-side routing
    # works on a hard refresh, instead of 404-ing a route the server has never heard of.
    app.mount("/", StaticFiles(directory=str(_SPA_DIR), html=True), name="spa")
    print(f"[evidence-graph] serving SPA from {_SPA_DIR}")
else:
    print(f"[evidence-graph] no SPA build at {_SPA_DIR} — API only (run `npm run build` in app/frontend)")
