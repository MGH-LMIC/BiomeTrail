#!/usr/bin/env python
"""mirror_v22 -> mirror_v23: apply the adjudicated TIER-3 class reassignments + 9 lexicon rows.

What this applies
1. `data/tier3_class_reassignment.json` — 183 rules, 182 of them from a blind Opus adjudication of
   all 188 L0 identity conflicts (4 independent judges, 47 items each, no lane attribution shown,
   full 12-class menu + OTHER/UNSURE so the correct answer was always reachable). REASSIGN ONLY —
   `node_class` changes, the `surface -> curie` binding is never touched.
2. The 9 of 23 curated-lexicon surfaces a blind judge ruled `admissible_to_ingest`, each with its
   ADJUDICATED class rather than the lexicon's blanket `Metabolite`.

The primary key is `(node_class, surface_lower)` AND `curie` is not in it. That single fact is
why this script exists instead of a one-line UPDATE. Changing `node_class` changes the KEY, so an
update can land on a row that already exists — and a naive `UPDATE OR REPLACE` would overwrite that
row's curie. Dry-run over v22 measured **247** such collisions, which split into two populations
that must be handled DIFFERENTLY and would be indistinguishable in aggregate:

  * **242 — same accession, two prefix spellings.** `UniProt:A5X5Y0` vs `UniProtKB:A5X5Y0` under
    surface `5-ht3e`. One protein, so collapsing them loses no entity. The source row is DELETED
    and the existing target row kept.
  * **5 — genuinely different accessions.** `gluk5` -> Q16478 vs P39086; `atp receptor` ->
    O15547 vs P47900; `acetylesterase` -> P08910 vs EC:3.1.1.6; `stf-1` -> Q13285 vs P52945;
    `ca(2+` -> O15162 vs O75185. These are surface HOMOGRAPHS — a TIER-0 binding collision, a
    different defect class from TIER-3 — and this script has no mandate to resolve them. It SKIPS
    them, leaving both rows exactly as they were, and reports them.

Aggregating those two would have read as "247 conflicts, resolved" while silently destroying 5
real bindings. Enumerating the split is the whole point (the project documentation: a false DROP is permanent
and invisible).

What this does not do
* It does NOT normalize `UniProt:` -> `UniProtKB:`. Namespace unification changes node identity in
  the served graph and carries its own blast radius; it is a separate change.
* It does NOT promote. `src/config.CANONICAL_MIRROR` still points at v22. **Promoting mid-bake
  would be a live hazard**: the bake's label cache is keyed `mirror+automaton`
  (`_label_cache.mirror_v22.sqlite+ner_automaton_v28.pkl.jsonl`), so repointing between hourly
  re-invocations would split one run across two vocabularies.
* It does NOT apply the 6 HELD verdicts — 4 `OTHER` (correct class is not in the 12-class schema:
  Cldn4, pgrmc2, cul5, q9bsg5) and 2 low-confidence translocon subunits (SEC62, TOMM22).

    python scripts/build_mirror_v23.py            # DRY RUN, writes nothing
    python scripts/build_mirror_v23.py --apply    # writes artifacts/grounding/mirror_v23.sqlite
"""
from __future__ import annotations

import argparse
import collections
import json
import shutil
import sqlite3
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))

from src.class_reassign import load_rules            # noqa: E402
from src.class_validity import normalize_curie       # noqa: E402

SRC = _ROOT / "artifacts/grounding/mirror_v22.sqlite"
DST = _ROOT / "artifacts/grounding/mirror_v23.sqlite"
LEXICON_VERDICTS = _ROOT / "artifacts/audit/verdicts_lexicon_23.json"
RECORD = _ROOT / "artifacts/grounding/mirror_v23_build.json"


def plan(conn: sqlite3.Connection, rules: dict) -> dict:
    idx = {(c, s): cu for c, s, cu in
           conn.execute("SELECT node_class, surface_lower, curie FROM grounding")}
    moves, merges, skips = [], [], []
    for key, rule in rules.items():
        if not key.startswith("UniProt"):
            continue                      # CHEBI rules carry no two-spelling problem
        acc = key.split(":", 1)[1]
        rows = conn.execute(
            "SELECT node_class, surface_lower, curie FROM grounding WHERE curie=? OR curie=?",
            (f"UniProt:{acc}", f"UniProtKB:{acc}")).fetchall()
        for cls, surf, cu in rows:
            tgt = rule.assigned_class
            if cls == tgt:
                continue
            existing = idx.get((tgt, surf))
            if existing is None or existing == cu:
                moves.append((cls, surf, cu, tgt))
            elif normalize_curie(existing) == normalize_curie(cu):
                merges.append((cls, surf, cu, tgt, existing))
            else:
                skips.append((cls, surf, cu, tgt, existing))
    return {"moves": moves, "merges": merges, "skips": skips}


def lexicon_rows() -> list[tuple[str, str, str]]:
    """Every SURFACE of every admissible entry — not just the one surface the kit named.

     The kit is surface-keyed and the lexicon is entry-keyed, and that mismatch silently
    under-ingests. The blind kit asked about 23 individual surfaces, so a naive ingest writes 23
    rows. But a lexicon entry carries a SYNONYM SET, and reclassifying the entry reclassifies all
    of it: moving `cefotaxime sodium` to Drug also makes `cefotaxime`, `sodium cefotaxime` Drug.
    Measured after the first build — 5 of the 7 still-missing surfaces were exactly these orphaned
    synonyms, so the drift could not close no matter how many times the mirror was rebuilt.
    Resolve the adjudicated surface back to its entry and ingest the whole set under the
    adjudicated class.
"""
    from src.spine_ner import load_lexicon_entries

    payload = json.loads(LEXICON_VERDICTS.read_text(encoding="utf-8"))
    admissible = {v["surface"].lower(): v for v in payload["verdicts"]
                  if v.get("admissible_to_ingest")}
    rows: list[tuple[str, str, str]] = []
    seen: set[tuple[str, str]] = set()
    for e in load_lexicon_entries(_ROOT / "data/spine_lexicon"):
        if not e.grounding:
            continue
        surfs = {s.strip().lower() for s in [e.canonical, *e.synonyms] if s and s.strip()}
        hit = next((admissible[s] for s in surfs if s in admissible), None)
        if hit is None:
            continue
        # class comes from the ADJUDICATION, not from whichever file the entry now sits in
        for s in sorted(surfs):
            if (hit["assigned_class"], s) not in seen:
                seen.add((hit["assigned_class"], s))
                rows.append((hit["assigned_class"], s, hit["curie"]))
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()

    rules = load_rules()
    src = sqlite3.connect(f"file:{SRC}?mode=ro", uri=True)
    before = src.execute("SELECT COUNT(*) FROM grounding").fetchone()[0]
    p = plan(src, rules)
    lex = lexicon_rows()
    src.close()

    print(f"mirror_v22 rows           : {before:,}")
    print(f"rules loaded              : {len(rules)}")
    print(f"  clean class moves       : {len(p['moves']):,}")
    print(f"  same-accession merges   : {len(p['merges']):,}   (source row deleted, target kept)")
    print(f"   homograph SKIPS       : {len(p['skips'])}   (different accession — untouched)")
    for s in p["skips"]:
        print(f"      [{s[3]}] {s[1]!r}: {s[2]} vs existing {s[4]}")
    print(f"lexicon rows to ingest    : {len(lex)}  "
          f"{dict(collections.Counter(c for c, _, _ in lex))}")
    expected = before - len(p["merges"]) + len(lex)
    print(f"expected v23 rows         : {expected:,}  ({before:,} - {len(p['merges'])} + {len(lex)})")

    if not a.apply:
        print("\nDRY RUN — nothing written. Re-run with --apply.")
        return 0

    if DST.exists():
        DST.unlink()
    shutil.copy2(SRC, DST)
    out = sqlite3.connect(str(DST))
    trans: collections.Counter = collections.Counter()
    # The plan is stale the moment the first write lands, and that is not a theoretical worry.
    # `plan()` reads one index up front, but moves MUTATE the key space: two source rows can share
    # a surface under different classes (`('Transporter','foo')` and `('TranscriptionFactor','foo')`
    # both -> Receptor), so the second move can collide with a row the FIRST move just created. That
    # collision does not exist in the pre-computed plan. A bare UPDATE would raise IntegrityError
    # and abort the build halfway through a 214 MB copy — recoverable, but only because sqlite's PK
    # happens to fail loud. Re-checking the LIVE table per row makes the outcome independent of
    # ordering, and routes a late collision through the same same-accession / different-accession
    # test the plan uses, rather than letting it decide by whichever row happened to be written
    # first.
    late_merges, late_skips = 0, []
    for cls, surf, cu, tgt in p["moves"]:
        live = out.execute("SELECT curie FROM grounding WHERE node_class=? AND surface_lower=?",
                           (tgt, surf)).fetchone()
        if live is None:
            out.execute("UPDATE grounding SET node_class=? WHERE node_class=? AND surface_lower=?",
                        (tgt, cls, surf))
            trans[f"{cls} -> {tgt}"] += 1
        elif live[0] == cu or normalize_curie(live[0]) == normalize_curie(cu):
            out.execute("DELETE FROM grounding WHERE node_class=? AND surface_lower=?", (cls, surf))
            trans[f"{cls} -> {tgt} (late merge)"] += 1
            late_merges += 1
        else:
            late_skips.append((cls, surf, cu, tgt, live[0]))   # homograph — leave both rows alone
    if late_merges or late_skips:
        print(f"  late collisions found DURING apply: {late_merges} merged, "
              f"{len(late_skips)} skipped as homographs")
        for s in late_skips:
            print(f"      [{s[3]}] {s[1]!r}: {s[2]} vs existing {s[4]}")
    for cls, surf, cu, tgt, _ex in p["merges"]:
        # target row already carries this protein under the correct class; drop the duplicate
        out.execute("DELETE FROM grounding WHERE node_class=? AND surface_lower=?", (cls, surf))
        trans[f"{cls} -> {tgt} (merged)"] += 1
    ins = 0
    for cls, surf, cu in lex:
        cur = out.execute(
            "INSERT OR IGNORE INTO grounding (node_class, surface_lower, curie) VALUES (?,?,?)",
            (cls, surf, cu))
        ins += cur.rowcount
    out.commit()
    after = out.execute("SELECT COUNT(*) FROM grounding").fetchone()[0]
    # recompute against what ACTUALLY happened — late merges delete rows the up-front plan could
    # not see, and an expectation that ignores them would flag a correct build as a mismatch
    expected = before - len(p["merges"]) - late_merges + ins

    # ── INVARIANT: no adjudicated accession may lose ALL its rows ────────────────────────────────
    lost = []
    for key in rules:
        if not key.startswith("UniProt"):
            continue
        acc = key.split(":", 1)[1]
        n = out.execute("SELECT COUNT(*) FROM grounding WHERE curie=? OR curie=?",
                        (f"UniProt:{acc}", f"UniProtKB:{acc}")).fetchone()[0]
        if n == 0:
            lost.append(key)
    out.close()

    print(f"\nv23 rows                  : {after:,}   (expected {expected:,}) "
          f"{'' if after == expected else ' MISMATCH'}")
    print(f"lexicon rows inserted     : {ins}/{len(lex)}")
    print(f"accessions that lost EVERY row: {lost or 'NONE '}")
    print("\ntop transitions:")
    for k, v in trans.most_common(10):
        print(f"   {k:52s} {v:,}")

    RECORD.write_text(json.dumps({
        "built": "2026-08-13", "src": str(SRC.name), "dst": str(DST.name),
        "rows_before": before, "rows_after": after, "rows_expected": expected,
        "clean_moves": len(p["moves"]), "same_accession_merges": len(p["merges"]),
        "homograph_skips": [{"target_class": s[3], "surface": s[1], "incoming": s[2],
                             "existing": s[4]} for s in p["skips"]],
        "lexicon_inserted": ins,
        "lexicon_rows": [{"node_class": c, "surface": s, "curie": cu} for c, s, cu in lex],
        "transitions": dict(trans),
        "accessions_emptied": lost,
        "promoted": False,
        "promotion_note": "CANONICAL_MIRROR still points at v22. Do NOT promote while a bake is "
                          "running — the label cache is keyed mirror+automaton, so repointing "
                          "between hourly re-invocations would split one run across two "
                          "vocabularies. Promotion also requires an automaton rebuild.",
    }, indent=2), encoding="utf-8")
    print(f"\nrecord -> {RECORD}")
    return 0 if (after == expected and not lost) else 1


if __name__ == "__main__":
    raise SystemExit(main())
