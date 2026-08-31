"""Offline SQLite ontology grounding mirror — the 84k-scale grounding enabler.

A one-time ETL materializes a narrow lookup table

    grounding(node_class, surface_lower) -> curie    (primary key, without rowid)

from the public ontology dumps (NCBI taxdump, Chebi, GO, MONDO, uniProt receptors),
with the class filters applied AT INGEST (microbial lineage, receptor annotation). A
lookup is then 0-ms AND the class gate is free: a miss is null, hence rejected —
exactly the live adapters' exact-match-or-null contract, minus the network round-trip
and rate limit that cap live grounding at ~5x and make the 84k run grounding-bound.

``SqliteGroundingAdapter`` conforms to the grounding-adapter interface
(``.ground(surface, node_class) -> CURIE|None``); ``sqlite_adapters(db_path)`` returns a
NodeClass->adapter dict that drops straight into ``GroundingGate(adapters=...)`` with no
change to the gate. Build the DB with ``scripts/build_grounding_mirror.py`` (regenerable
from public dumps; gitignored). Storage is dominated by NCBI taxonomy names.
"""
from __future__ import annotations

import os
import re
import sqlite3
import threading
from src.curie_identity import canonical_curie as _canonical_registry
from typing import Iterable, List, Optional

from src.grounding_normalization import is_signed_inverse, normalization_variants
from src.hyperparams_config import HP
from src.spine_ontology import NodeClass
from src.text_norm import normalize_key

_WS = re.compile(r"\s+")

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS grounding ("
    " node_class TEXT NOT NULL,"
    " surface_lower TEXT NOT NULL,"
    " curie TEXT NOT NULL,"
    " PRIMARY KEY (node_class, surface_lower)"
    ") WITHOUT ROWID;"
)

# T6 entity-resolution layer (both default-OFF so a deployed mirror is reproducible):
#   canonical — a curie -> canonical_curie fold map (ChEBI conjugate acid/base), so a surface
#     that grounds to the acid can be folded to its physiological base at LOOKUP time.
#   homonym   — every (class, surface) that grounded to >1 distinct CURIE, RECORDED at load so
#     an ambiguous surface can be HELD for context disambiguation instead of mis-collapsed.
CANONICAL_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS canonical ("
    " curie TEXT NOT NULL,"
    " canonical_curie TEXT NOT NULL,"
    " PRIMARY KEY (curie)"
    ") WITHOUT ROWID;"
)

HOMONYM_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS homonym ("
    " node_class TEXT NOT NULL,"
    " surface_lower TEXT NOT NULL,"
    " curie TEXT NOT NULL,"
    " PRIMARY KEY (node_class, surface_lower, curie)"
    ") WITHOUT ROWID;"
)

_TRUE_FLAGS = frozenset({"1", "true", "yes", "on"})


_FALSE_FLAGS = {"0", "false", "no", "off"}


def _flag(explicit: Optional[bool], env_name: str, *, default: bool = False) -> bool:
    """Resolve a behavior flag: an explicit bool wins; else read ``env_name`` ({1,true,yes,on} -> True,
    {0,false,no,off} -> False); unset -> ``default``. ``default`` is False for the legacy default-OFF
    knobs; a knob whose deployment decision is default-ON (T6 canonicalize, gated on its real-OBO test)
    passes ``default=True`` and stays env-overridable to off (``EVIDENCE_GRAPH_GROUNDING_CANONICALIZE=0``)."""
    if explicit is not None:
        return bool(explicit)
    v = os.getenv(env_name, "").strip().lower()
    if v in _TRUE_FLAGS:
        return True
    if v in _FALSE_FLAGS:
        return False
    return default


def normalize_surface(s) -> str:
    """Match the live adapters' ``_norm``: collapse internal whitespace, strip, lowercase.
    Ingest and lookup MUST normalize identically or the mirror silently misses — both this and
    grounding_adapters._norm now delegate to the SAME src.text_norm.normalize_key."""
    return normalize_key(s)


def _class_value(node_class) -> str:
    return node_class.value if isinstance(node_class, NodeClass) else str(node_class)


# Endings on which we refuse to strip a trailing "s": stripping these over-strips a true
# singular into a non-word or a different sense ("class"->"clas", "analysis"->"analysi",
# "virus"->"viru", "homeostasis"->"homeostasi", "species"->"specie"). Conservative by
# design — a variant that matches nothing returns None harmlessly, but a variant that
# collides with a DIFFERENT entity's surface is the only real risk, so we guard hard.
_NO_STRIP_SUFFIXES: tuple[str, ...] = ("ss", "is", "us", "sis", "species", "tes", "pes", "nes", "ces")
_VOWELS = frozenset("aeiou")


def inflection_variants(surface_lower: str) -> list[str]:
    """Conservative singular<->plural alternates of an ALREADY-NORMALIZED surface.

    Returns a SMALL ordered list (<=4) of variants to try ONLY after an exact lookup
    misses; the input itself is never included (a re-try of the exact key is pointless).
    Used by ``SqliteGroundingAdapter.ground`` to make singular and plural surfaces resolve
    to the same CURIE WITHOUT mutating stored keys — query-time only, fully reversible.

    Rules (precision-first; a no-match variant is harmless, a wrong-match is the risk):

      plural -> singular
        * trailing "ies" -> "y"        (bodies -> body)
        * else trailing "s" stripped   (acids -> acid, receptors -> receptor)
          GUARDED: never strip when the word ends in ``ss``/``is``/``us``/``sis``/``species``
          or is <= 3 chars (protects class, analysis, virus, homeostasis, species, gas);
          "-es" is handled conservatively by this same rule — only the trailing "s" is
          dropped (diseases -> disease), never the whole "es".

      singular -> plural
        * trailing consonant + "y" -> "ies"   (body -> bodies)
        * else add "s"                         (acid -> acids)
          not added when degenerate (already ends in "s").

    The surface is normalized defensively so callers cannot feed raw input."""
    s = normalize_surface(surface_lower)
    out: list[str] = []
    if not s:
        return out

    last = s.rsplit(" ", 1)[-1]  # inflect the final token only; keep any modifier prefix
    prefix = s[: len(s) - len(last)]  # "" or "...<space>"

    def _add(token: str) -> None:
        if not token:
            return
        cand = prefix + token
        if cand and cand != s and cand not in out:
            out.append(cand)

    guarded = last.endswith(_NO_STRIP_SUFFIXES)  # ss/is/us/sis/species -> never strip
    looks_plural = last.endswith("s") and len(last) > 3 and not guarded

    # plural -> singular
    if last.endswith("ies") and len(last) > 4 and not guarded:
        _add(last[:-3] + "y")          # bodies -> body (guard blocks species -> specy)
    elif looks_plural:
        _add(last[:-1])                # acids -> acid, diseases -> disease

    # singular -> plural (only when it does not already look plural; never on an ID-like
    # digit-terminal token, where adding "s" is pure noise — e.g. "glp-1" -> "glp-1s")
    if not last.endswith("s") and not last[-1:].isdigit():
        if len(last) >= 2 and last.endswith("y") and last[-2] not in _VOWELS:
            _add(last[:-1] + "ies")    # body -> bodies
        else:
            _add(last + "s")           # acid -> acids, receptor -> receptors

    return out[:4]


def connect(db_path) -> sqlite3.Connection:
    return sqlite3.connect(str(db_path))


def init_db(conn: sqlite3.Connection) -> None:
    conn.execute(SCHEMA)
    conn.execute(CANONICAL_SCHEMA)
    conn.execute(HOMONYM_SCHEMA)
    conn.commit()


def _fetchone_safe(conn: sqlite3.Connection, sql: str, params):
    """Run a query that may reference a table absent from an OLD mirror (built before the
    T6 layer). Missing-table -> None, so canonicalize/hold flags degrade to a no-op rather
    than crash on a pre-existing db."""
    try:
        return conn.execute(sql, params).fetchone()
    except sqlite3.OperationalError:
        return None


def _fetchall_safe(conn: sqlite3.Connection, sql: str, params):
    try:
        return conn.execute(sql, params).fetchall()
    except sqlite3.OperationalError:
        return []


def load_rows(conn: sqlite3.Connection, rows: Iterable, *, detect_homonyms=None) -> int:
    """Ingest ``(node_class, surface, curie)`` triples. ``surface`` is normalized;
    ``node_class`` accepts a NodeClass or its string value. Empty surface/curie are
    skipped. A duplicate ``(node_class, surface_lower)`` keeps the FIRST seen
    (``insert or ignore``) — so feed sources in namespace-priority order. Returns the
    number of rows actually inserted.

    ``detect_homonyms`` (None -> env EVIDENCE_GRAPH_GROUNDING_DETECT_HOMONYMS, default OFF): when
    enabled, a collision on a *different* CURIE for the same (class, surface) is RECORDED in
    the ``homonym`` table (both the stored and the incoming CURIE) — the grounding table is
    untouched (still first-seen), so the load is byte-for-byte reproducible; only the extra
    homonym rows are added. The collision SELECT runs only on the minority ``rowcount==0``
    path, so the common (insert) path is unchanged. Default-OFF -> legacy behavior exactly."""
    detect = _flag(detect_homonyms, "EVIDENCE_GRAPH_GROUNDING_DETECT_HOMONYMS")
    inserted = 0
    cur = conn.cursor()
    for node_class, surface, curie in rows:
        s = normalize_surface(surface)
        c = str(curie or "").strip()
        if not s or not c:
            continue
        cls = _class_value(node_class)
        cur.execute(
            "INSERT OR IGNORE INTO grounding (node_class, surface_lower, curie) VALUES (?, ?, ?)",
            (cls, s, c),
        )
        if cur.rowcount:
            inserted += cur.rowcount
        elif detect:
            # rowcount==0 => (class, surface) already present. It is a HOMONYM only if the
            # stored CURIE differs from the incoming one (an exact dup is harmless).
            stored = cur.execute(
                "SELECT curie FROM grounding WHERE node_class = ? AND surface_lower = ? LIMIT 1",
                (cls, s),
            ).fetchone()
            if stored and stored[0] != c:
                cur.executemany(
                    "INSERT OR IGNORE INTO homonym (node_class, surface_lower, curie) VALUES (?, ?, ?)",
                    [(cls, s, stored[0]), (cls, s, c)],
                )
    conn.commit()
    return inserted


def load_canonical(conn: sqlite3.Connection, pairs: Iterable) -> int:
    """Ingest ``(variant_curie, canonical_curie)`` fold edges into the ``canonical`` table.
    A self-map (``variant == canonical``) or an empty side is skipped; a repeated variant
    keeps the FIRST canonical (``insert or ignore``). Returns rows inserted.

    Populated from ChEBI conjugate acid/base relations
    (``grounding_mirror_sources.parse_chebi_conjugate_relations``) at mirror-build time, so
    the deployed fold direction is data, not code — see that parser for the acid->base rule."""
    inserted = 0
    cur = conn.cursor()
    for variant, canonical in pairs:
        v = str(variant or "").strip()
        c = str(canonical or "").strip()
        if not v or not c or v == c:
            continue
        cur.execute(
            "INSERT OR IGNORE INTO canonical (curie, canonical_curie) VALUES (?, ?)",
            (v, c),
        )
        inserted += cur.rowcount
    conn.commit()
    return inserted


def resolve_canonical(conn: sqlite3.Connection, curie, *, max_hops: int = HP.Grounding.MAX_HOPS) -> str:
    """Follow the ``canonical`` fold map from ``curie`` to a fixed point (acid -> base ->
    ...). Bounded (``max_hops``) and cycle-safe (a revisited node stops the walk). Returns
    the input unchanged when no fold exists or the ``canonical`` table is absent — so this
    is a pure widening: a grounded id is never lost, only possibly folded to a shared one."""
    cur = str(curie or "").strip()
    if not cur:
        return curie
    seen = {cur}
    for _ in range(max_hops):
        row = _fetchone_safe(
            conn, "SELECT canonical_curie FROM canonical WHERE curie = ? LIMIT 1", (cur,)
        )
        if not row:
            break
        nxt = str(row[0])
        if nxt in seen:  # cycle guard — do not loop on X<->Y
            break
        seen.add(nxt)
        cur = nxt
    return cur


def homonym_curies(conn: sqlite3.Connection, node_class, surface) -> List[str]:
    """Sorted distinct CURIEs recorded for an AMBIGUOUS (class, surface) — i.e. a surface
    that grounded to >1 CURIE at load. Empty list when the surface is unambiguous, unseen,
    or the ``homonym`` table is absent (an old mirror). Normalizes surface + class like the
    ingest so lookup and record keys agree."""
    s = normalize_surface(surface)
    if not s:
        return []
    cls = _class_value(node_class)
    rows = _fetchall_safe(
        conn,
        "SELECT curie FROM homonym WHERE node_class = ? AND surface_lower = ? ORDER BY curie",
        (cls, s),
    )
    # Canonicalised and de-duplicated: two spellings of one accession are ONE homonym candidate,
    # not two. Sorted so the return stays deterministic for callers that compare lists.
    return sorted({_canonical_registry(r[0]) for r in rows})


def build_mirror(db_path, rows: Iterable, *, detect_homonyms=None) -> int:
    """Create (or extend) the mirror at ``db_path`` from ``rows``. Returns rows inserted."""
    conn = connect(db_path)
    try:
        init_db(conn)
        return load_rows(conn, rows, detect_homonyms=detect_homonyms)
    finally:
        conn.close()


class SqliteGroundingAdapter:
    """Grounding adapter backed by the offline mirror: exact ``(class, surface) -> CURIE``
    or ``None``. Conforms to the live-adapter interface, so it is a drop-in. Thread-safe
    for ``GroundingGate.resolve_many``'s concurrent fan-out — each thread lazily opens its
    own read connection (sqlite3 connections are not shareable across threads)."""

    namespace = None  # mixed: each row's CURIE carries its own namespace

    def __init__(self, db_path, *, alias_expander=None):
        self._db_path = str(db_path)
        self._local = threading.local()
        # Optional query-time reclassification/abbreviation expander for the MICROBE lane (Lane 1
        # class 3). None -> no sibling expansion (byte-for-byte legacy for a bare adapter). Wired by
        # sqlite_adapters() from the spine lexicon on the production path.
        self._alias_expander = alias_expander

    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self._db_path)
            self._local.conn = conn
        return conn

    def ground(self, surface_form: str, node_class: Optional[NodeClass] = None, *,
               canonicalize=None, hold_homonyms=None, normalize=None) -> Optional[str]:
        """Exact ``(class, surface) -> CURIE``, then conservative inflection + structural
        normalization variants, or None.

        Lookup order (each step only runs on the PREVIOUS step's MISS, and any hit always wins):
          1. exact ``(class, surface)``          — the unchanged fast path.
          2. inflection variants                  — conservative singular<->plural.
          3. structural normalization (Lane 1)    — orthography (greek/hyphen/unicode) + unambiguous
             abbreviation, then MICROBE reclassification/abbreviation siblings via the alias expander.

        Knobs (each None -> its env var):

          ``hold_homonyms`` (env EVIDENCE_GRAPH_GROUNDING_HOLD_HOMONYMS, default-OFF): a KNOWN homonym
            (recorded grounding to >1 CURIE) returns None — HELD for context disambiguation instead
            of an arbitrary first-seen id. Checked before any lookup.

          ``canonicalize`` (env EVIDENCE_GRAPH_GROUNDING_CANONICALIZE, default-ON): fold the resolved CURIE
            through the ``canonical`` map (conjugate acid -> base). A no-op on a mirror WITHOUT a
            ``canonical`` table (every fixture mirror). Override off with =0.

          ``normalize`` (env EVIDENCE_GRAPH_GROUNDING_NORMALIZE, default-ON): enable step 3. Recall-safe and
            behavior-ADDITIVE (only fires on a miss, only ADDS groundings). A signed-inverse surface
            ('intestinal permeability', 'insulin sensitivity') is HARD-BLOCKED from step 3 so it can
            never be normalized to its base concept's CURIE (that would invert edge polarity). Set =0
            to restore the exact/inflection-only path exactly."""
        s = normalize_surface(surface_form)
        if not s or node_class is None:
            return None
        cls = _class_value(node_class)
        conn = self._conn()
        # HOLD homonyms (opt-in): an ambiguous surface is held for disambiguation, not collapsed.
        if _flag(hold_homonyms, "EVIDENCE_GRAPH_GROUNDING_HOLD_HOMONYMS"):
            if len(homonym_curies(conn, cls, s)) > 1:
                return None
        do_canonical = _flag(canonicalize, "EVIDENCE_GRAPH_GROUNDING_CANONICALIZE", default=True)

        def _finish(curie: str) -> str:
            # Registry-prefix canonicalisation at the read path. Distinct from
            # `resolve_canonical` below, which is the ChEBI conjugate FOLD (a chemistry claim).
            # This is a pure spelling rename: the mirror stores one registry under two prefixes
            # because two builders wrote it, and every caller that read a CURIE inherited the
            # split. Applying it here means no caller can inherit it by forgetting.
            curie = _canonical_registry(curie)
            return resolve_canonical(conn, curie) if do_canonical else curie

        def _lookup(key: str) -> Optional[str]:
            row = conn.execute(
                "SELECT curie FROM grounding WHERE node_class = ? AND surface_lower = ? LIMIT 1",
                (cls, key),
            ).fetchone()
            return row[0] if row else None

        # 1. Exact lookup FIRST — unchanged fast path; an exact hit always wins.
        hit = _lookup(s)
        if hit:
            return _finish(hit)
        # 2. Conservative singular<->plural variants; a variant matching nothing is harmless, so
        # this never overrides a hit and never mutates stored keys (query-time only).
        for variant in inflection_variants(s):
            hit = _lookup(variant)
            if hit:
                return _finish(hit)
        # 3. Structural normalization (Lane 1). Recall-safe, behavior-additive. Signed-inverse
        # surfaces are hard-blocked so no orthography/sibling transform can reach a base CURIE.
        if _flag(normalize, "EVIDENCE_GRAPH_GROUNDING_NORMALIZE", default=True) and not is_signed_inverse(s):
            for variant in normalization_variants(s):
                hit = _lookup(variant)
                if hit:
                    return _finish(hit)
            # MICROBE reclassification/abbreviation siblings (curated cluster from the lexicon).
            if self._alias_expander is not None and cls == NodeClass.MICROBE.value:
                for sib in self._alias_expander.siblings(s):
                    hit = _lookup(sib)
                    if hit:
                        return _finish(hit)
                    # a sibling may itself carry orthographic variation (greek/hyphen/unicode).
                    for variant in normalization_variants(sib):
                        hit = _lookup(variant)
                        if hit:
                            return _finish(hit)
        return None

    def homonyms(self, surface_form: str, node_class: Optional[NodeClass] = None) -> List[str]:
        """Sorted CURIEs a (class, surface) grounds to when it is a recorded homonym (>1);
        [] when unambiguous, unseen, or the mirror predates the homonym table. The interface
        the context-disambiguation layer reads instead of trusting a silent first-seen id."""
        if node_class is None:
            return []
        return homonym_curies(self._conn(), node_class, surface_form)

    def canonical(self, curie) -> str:
        """Fold ``curie`` through the canonical map to its fixed point (or itself if unmapped
        / table absent). Exposed so callers can canonicalize an already-grounded id."""
        return resolve_canonical(self._conn(), curie)


class CrossClassFallbackAdapter:
    """Ground a span against its own class, then a fallback class on miss.

    Used for the DRUG lane: the curated DRUG table is tiny (~89 rows), but
    small-molecule drugs are ChEBI chemicals already present in the 1.27M-row METABOLITE
    table (levodopa CHEBI:15765, metformin CHEBI:6801). On a DRUG-class miss the lookup is
    retried as METABOLITE so the drug grounds to its real ChEBI CURIE — using a DB we already
    ingest, not a brute-force term list. The node keeps its DRUG spine class. An exact DRUG
    hit is tried FIRST and always wins, so curated drug identities are never overridden."""

    namespace = None

    def __init__(self, primary, fallback_class: NodeClass):
        self._primary = primary
        self._fallback_class = fallback_class

    def ground(self, surface_form: str, node_class: Optional[NodeClass] = None) -> Optional[str]:
        hit = self._primary.ground(surface_form, node_class)
        if hit:
            return hit
        return self._primary.ground(surface_form, self._fallback_class)


def sqlite_adapters(db_path, *, receptor_live_fallback: bool = False,
                    drug_chebi_fallback: bool = True, microbe_alias_expander=None) -> dict:
    #
    # WHY: `GtoPdbAdapter` mints `GtoPdb:<id>` CURIEs from the live IUPHAR/Guide to Pharmacology
    # web service. GtoPdb is licensed **ODbL (database) + CC BY-SA 4.0 (contents)** — the ONLY
    # source in the lineage whose share-alike would propagate onto OUR licence. HMDB (25.4% of the
    # mirror) is CC BY-NC, and ODbL requires the whole derived database under ODbL while permitting
    # commercial use: **those two cannot both be satisfied**, so any GtoPdb content would force a
    # re-derivation rather than offer a choice.
    #
    # Measured 2026-07-29 — GtoPdb has never entered the data: **0** CURIEs in `mirror_v20.sqlite`
    # (all three tables), **0** in the 512,442-row A* candidate pool, **0** in every served graph
    # and in `paper_nodes.jsonl`. The only residue is 79 CURIEs in two gitignored dry-run caches.
    # The default was live but had never fired on a released path.
    #
    # ENFORCED one. `tests/test_no_gtopdb_contamination.py` asserts the data, not the flag, so the
    # guarantee cannot drift if this default is ever changed back.
    #
    # Pass `receptor_live_fallback=True` EXPLICITLY to re-enable — a deliberate, reviewable act.
    # Doing so re-opens the licensing question and must not be done before it is answered.
    """A ``NodeClass -> adapter`` dict backed by one offline mirror — drop-in for
    ``default_adapters()``: ``GroundingGate(adapters=sqlite_adapters(db))``. One shared
    adapter serves every class (it keys on the ``node_class`` column).

    The RECEPTOR lane is special-cased: the mirror ingests UniProt *gene tokens* only, so
    on its own it silently drops the receptor *names* ("free fatty acid receptor 2") that
    the live ``GtoPdbAdapter`` was added to recall — the spine's thinnest layer. With
    ``receptor_live_fallback=True`` (default) the receptor lane is
    ``FirstHitAdapter([mirror, GtoPdbAdapter()])`` — mirror first (0-ms, the common case),
    live GtoPdb only on a mirror miss. Both keep the exact-match-or-null contract; the
    fallback only widens *which* authority can answer. Set it ``False`` for a fully offline
    build (no network on any lane).

    ``microbe_alias_expander`` (Lane 1 class 3): None -> build the reclassification/abbreviation
    ``MicrobeSynonymExpander`` from the spine microbe lexicon (so 'bacteroides vulgatus' / 'b.
    vulgatus' ground via their reclassified sibling 'phocaeicola vulgatus'); ``False`` -> disable
    sibling expansion; or pass an explicit expander. Query-time only — the mirror is never mutated."""
    if microbe_alias_expander is False:
        expander = None
    elif microbe_alias_expander is None:
        from src.grounding_normalization import MicrobeSynonymExpander
        expander = MicrobeSynonymExpander.from_vocab()
    else:
        expander = microbe_alias_expander
    adapter = SqliteGroundingAdapter(db_path, alias_expander=expander)
    adapters: "dict[NodeClass, object]" = {nc: adapter for nc in NodeClass}
    if receptor_live_fallback:
        # Lazy import keeps the mirror module importable without the live-adapter stack.
        from src.grounding_adapters import FirstHitAdapter, GtoPdbAdapter
        adapters[NodeClass.RECEPTOR] = FirstHitAdapter([adapter, GtoPdbAdapter()])
    if drug_chebi_fallback:
        # DRUG lane: curated DRUG table is tiny; fall back to METABOLITE/ChEBI on a miss so
        # small-molecule drugs ground to their real ChEBI CURIE drug-grounding fix).
        adapters[NodeClass.DRUG] = CrossClassFallbackAdapter(adapter, NodeClass.METABOLITE)
    return adapters
