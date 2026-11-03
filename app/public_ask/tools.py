"""Graph executors for the public BYOK GraphRAG worker.

The worker answers a free question by routing it to ONE graph query and narrating the rows that
query returned (`app/backend/ask_nl.py`: the model routes and narrates, never sources). On the
public surface the graph is the immutable release database, not Neo4j: the worker mounts the same
read-only `graph.sqlite` the public app serves and reads it through `PublicStore`, so every row it
can hand a model has already passed the release's field permissions. A withheld receipt has no
text in that database; it is reported as a count and is never sent to the model provider.

Entity resolution belongs to the graph: a proposed name must equal one public node name of the
expected class (case-insensitive), otherwise it is refused rather than guessed.

Positive system: `PUBLIC_TOOLS` is the catalog the router sees, and every entry has an executor
here. Every executor stays within two hops of the named entities and bounds its rows, so the
context handed to the model is a small local subgraph.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

from app.backend.ask_nl import TOOLS
from app.public_ask.translational import study_context

INTO_METABOLITE = ("PRODUCES", "CONVERTS")
OUTCOME_ASSOCIATION = ("ASSOCIATED_WITH", "POSITIVELY_ASSOCIATED_WITH", "NEGATIVELY_ASSOCIATED_WITH")
MAX_ROWS = 40
MAX_PANEL_ROWS = 90
MAX_PANEL_MICROBES = 20
QUOTES_PER_ROW = 3

# Probiotic labels still use pre-2020 names, while the graph holds one node per taxon under the
# name its vocabulary kept (measured: no taxon is split across both names). Explicit pairs only,
# tried after an exact match fails, in both directions; the answer reports every substitution.
# Sources: Zheng et al. 2020, Int J Syst Evol Microbiol 70:2782 (Lactobacillus genus split);
# Mattarelli et al. 2008 (B. longum subsp. infantis); Masco et al. 2004 (B. animalis subsp. lactis).
TAXON_SYNONYMS = dict(pair for legacy, current in (
    ("lactobacillus plantarum", "lactiplantibacillus plantarum"),
    ("lactobacillus paracasei", "lacticaseibacillus paracasei"),
    ("lactobacillus casei", "lacticaseibacillus casei"),
    ("lactobacillus rhamnosus", "lacticaseibacillus rhamnosus"),
    ("lactobacillus brevis", "levilactobacillus brevis"),
    ("lactobacillus salivarius", "ligilactobacillus salivarius"),
    ("lactobacillus fermentum", "limosilactobacillus fermentum"),
    ("lactobacillus reuteri", "limosilactobacillus reuteri"),
    ("lactobacillus bulgaricus", "lactobacillus delbrueckii subsp. bulgaricus"),
    ("bifidobacterium infantis", "bifidobacterium longum subsp. infantis"),
    ("bifidobacterium lactis", "bifidobacterium animalis subsp. lactis"),
) for pair in ((legacy, current), (current, legacy)))

# Host targets: the graph keeps one node per target, sometimes under its gene symbol (`fxr`, `tlr2`)
# and sometimes under its protein name (`aryl hydrocarbon receptor`, `toll-like receptor 4`), so a
# question in the other spelling did not resolve. Explicit symbol/name pairs (HGNC symbol or the
# IUPHAR receptor name), tried after an exact match fails, in both directions; exactly one side of
# each pair is a served node (checked against the release in `tests/test_public_ask_anchors.py`).
TARGET_SYNONYMS = dict(pair for symbol, name in (
    ("ahr", "aryl hydrocarbon receptor"),
    ("tlr4", "toll-like receptor 4"),
    ("tlr2", "toll-like receptor 2"),
    ("tlr5", "toll-like receptor 5"),
    ("vdr", "vitamin d receptor"),
    ("fxr", "farnesoid x receptor"),
    ("pxr", "pregnane x receptor"),
    ("tgr5", "gpbar1"),
    ("gpr109a", "hcar2"),
    ("ffar2", "gpr43"),
    ("gpr41", "ffar3"),
) for pair in ((symbol, name), (name, symbol)))
SYNONYMS = {"Microbe": TAXON_SYNONYMS, "Receptor": TARGET_SYNONYMS, "Entity": {**TAXON_SYNONYMS, **TARGET_SYNONYMS}}

PUBLIC_TOOLS = {name: TOOLS[name] for name in ("path", "metabolite_outcome", "produces", "outcome", "explore")}
# Public only: diet and drug questions route to `explore`, which `reference_anchors` extends with
# dataset records. Without this line the router judged both regression questions out of scope and
# returned null before any query ran (live check, 2026-10-13); the protected catalog is unchanged.
PUBLIC_TOOLS["explore"] = {**TOOLS["explore"], "desc": TOOLS["explore"]["desc"] + (
    " ALSO use it for a question about FOODS or DIET for a named metabolite (e.g. 'which foods provide "
    "<metabolite>') and about APPROVED DRUGS acting on a named receptor, transporter or cytokine (e.g. "
    "'are there approved drugs targeting <receptor>'): route `explore` on that entity, and the system "
    "attaches food and approved-drug dataset records beside the graph rows. Such a question is in scope. A "
    "request for treatment advice, or for which drug or food treats, prevents or helps a disease or condition, "
    "is NOT in scope: return tool null for it. When such a food or drug question names several entities, use the "
    "first.")}
PUBLIC_TOOLS["microbe_panel"] = {
    "desc": "A SET of microbes, e.g. the strains in a probiotic product or a list of species: for each, "
            "the metabolites it produces, what those metabolites engage or are associated with, and "
            "the outcomes the microbe itself is associated with. Use whenever the question names TWO "
            "OR MORE microbes or asks about a product, consortium or formulation. The argument is a "
            "JSON list of microbe names exactly as the question writes them.",
    "args": {"microbes": "Microbe[]"},
}


def _sentence_context(edge: dict, receipt: dict, i: int) -> dict:
    """What the narrator needs to place sentence `i` correctly: its verbatim condition, the
    condition's kind, its substrate and the translational label. Index-aligned with `pmids`;
    `ask_nl.pair_evidence` folds it into that sentence's own evidence object, so a condition
    cannot be read against a neighbouring sentence."""
    def at(field):
        values = edge.get(field) or []
        return values[i] if i < len(values) and values[i] else None
    context = {"experimental_condition": at("ev_conditions"), "condition_kind": at("ev_condition_kinds"),
               "substrate": at("ev_substrates"),
               "study_context": study_context(edge["ev_sentences"][i], at("ev_conditions"),
                                              receipt.get("title"), at("ev_substrates"))}
    return {key: value for key, value in context.items() if value is not None}


class PublicGraphTools:
    def __init__(self, store):
        self.store = store

    # ── entity resolution ───────────────────────────────────────────────────────────────────
    def resolve_entity(self, name: str, label: str) -> str | None:
        if not isinstance(name, str) or not 2 <= len(name) <= 200:
            return None
        wanted = name.strip().casefold()
        for candidate in (wanted, SYNONYMS.get(label, {}).get(wanted)):
            if candidate is None:
                continue
            with self.store.connection() as connection:
                found = connection.execute("SELECT name,node_json FROM nodes WHERE search=? LIMIT 5", (candidate,)).fetchall()
            matches = [row[0] for row in found if label == "Entity" or json.loads(row[1])["node_class"] == label]
            if len(matches) == 1:
                return matches[0]
            if matches:
                return None   # ambiguous: refuse rather than pick
        return None

    def node_class(self, name: str) -> str | None:
        with self.store.connection() as connection:
            row = connection.execute("SELECT node_json FROM nodes WHERE name=?", (name,)).fetchone()
        return None if row is None else json.loads(row[0])["node_class"]

    # ── rows ────────────────────────────────────────────────────────────────────────────────
    def _rows(self, src: str, dst: str, kinds=None) -> list[dict]:
        payload = self.store.evidence(src, dst)
        rows = []
        for edge in (payload or {}).get("edges", []):
            if kinds is not None and edge["edge_type"] not in kinds:
                continue
            receipts = edge.get("public_receipts") or []
            quoted = [i for i, receipt in enumerate(receipts)
                      if receipt["permission_status"] == "permitted_quote" and edge["ev_sentences"][i]]
            shown = quoted[:QUOTES_PER_ROW]
            rows.append({"source": src, "target": dst, "edge_type": edge["edge_type"],
                         "support": edge.get("support"), "model_systems": edge.get("model_systems") or [],
                         "lane_precision": (edge.get("lane_precision") or {}).get("display"),
                         "pmids": [edge["ev_pmids"][i] for i in shown],
                         "sentences": [edge["ev_sentences"][i] for i in shown],
                         "conditions": [edge["ev_conditions"][i] for i in shown],
                         "sentence_context": [_sentence_context(edge, receipts[i], i) for i in shown],
                         "further_quoted_sentences": len(quoted) - len(shown),
                         "withheld_citations": len(receipts) - len(quoted)})
        return rows

    def _neighbours(self, name: str, *, outgoing: bool, kinds=None, other_class=None, limit=MAX_ROWS):
        column, other = ("src", "dst") if outgoing else ("dst", "src")
        with self.store.connection() as connection:
            found = connection.execute(f"SELECT {other},kind,render_json FROM edges WHERE {column}=? "
                                       "ORDER BY support DESC LIMIT 400", (name,)).fetchall()
        result = []
        for neighbour, kind, render in found:
            lane = json.loads(render)["lane"].split("->")
            if kinds is not None and kind not in kinds:
                continue
            if other_class is not None and (lane[1] if outgoing else lane[0]) != other_class:
                continue
            result.append((neighbour, kind))
            if len(result) >= limit:
                break
        return result

    # ── executors (one per routed tool) ─────────────────────────────────────────────────────
    def explore(self, entity: str) -> list[dict]:
        rows = []
        for other, kind in self._neighbours(entity, outgoing=True, limit=MAX_ROWS // 2):
            rows += self._rows(entity, other, {kind})
        for other, kind in self._neighbours(entity, outgoing=False, limit=MAX_ROWS // 2):
            rows += self._rows(other, entity, {kind})
        return rows

    def produces(self, microbe: str) -> list[dict]:
        rows = []
        for metabolite, kind in self._neighbours(microbe, outgoing=True, kinds=INTO_METABOLITE, limit=MAX_ROWS):
            rows += self._rows(microbe, metabolite, {kind})
        return rows

    def outcome(self, outcome: str) -> list[dict]:
        rows = []
        for other, kind in self._neighbours(outcome, outgoing=False, limit=MAX_ROWS):
            rows += self._rows(other, outcome, {kind})
        return rows

    def metabolite_outcome(self, metabolite: str, outcome: str) -> list[dict]:
        rows = self._rows(metabolite, outcome) + self._rows(outcome, metabolite)
        for microbe, kind in self._neighbours(metabolite, outgoing=False, kinds=INTO_METABOLITE,
                                              other_class="Microbe", limit=10):
            rows += self._rows(microbe, metabolite, {kind})
        for receptor, kind in self._neighbours(metabolite, outgoing=True, other_class="Receptor", limit=10):
            rows += self._rows(metabolite, receptor, {kind})
        return rows

    def path(self, microbe: str, outcome: str) -> list[dict]:
        rows = []
        for metabolite, kind in self._neighbours(microbe, outgoing=True, kinds=INTO_METABOLITE,
                                                 other_class="Metabolite", limit=200):
            into_outcome = self._rows(metabolite, outcome)
            if into_outcome:
                rows += self._rows(microbe, metabolite, {kind}) + into_outcome
            if len(rows) >= MAX_ROWS:
                break
        return rows[:MAX_ROWS]

    def microbe_panel(self, microbes: list[str]) -> list[dict]:
        """Per microbe: produced metabolites (hop 1), what each engages (hop 2), and outcome
        associations of the microbe itself. Budgeted so every named microbe gets rows."""
        microbes = list(dict.fromkeys(microbes))[:MAX_PANEL_MICROBES]
        share = max(3, MAX_PANEL_ROWS // max(1, len(microbes)))
        rows = []
        for microbe in microbes:
            mine = []
            for metabolite, kind in self._neighbours(microbe, outgoing=True, kinds=INTO_METABOLITE,
                                                     other_class="Metabolite", limit=3):
                mine += self._rows(microbe, metabolite, {kind})
                for target, second in self._neighbours(metabolite, outgoing=True, limit=2):
                    mine += self._rows(metabolite, target, {second})
            for outcome, kind in self._neighbours(microbe, outgoing=True, kinds=OUTCOME_ASSOCIATION,
                                                  other_class="Outcome", limit=3):
                mine += self._rows(microbe, outcome, {kind})
            rows += mine[:share]
        return rows


# ── reference anchors: local, read-only dataset records beside served nodes ────────────────────
# Built by `scripts/build_reference_anchors.py` from HMDB/ChEBI (food) and DrugCentral + the FDA
# Orange Book (drugs); see `src/reference_anchors.py`. They carry dataset-record provenance, never a
# sentence, so they are never graph edges and never a routed tool: the router still picks ONE graph
# query, and `reference_anchors` attaches records for the entities that query and the question name.
# The narrator cites them as `[D#]` (resolved to `[FooDB: …]` / `[DrugCentral: …]`), a citation
# class separate from the `[E#]` sentence receipts; `ask_nl` checks each class against its own pool.
#
# The release ships the two files under `reference/`, mounted read-only into the ask worker only
# (`PUBLIC_REFERENCE_DIR`); the public app never sees them. Each file keeps its own licence (food:
# CC BY-NC 4.0, drug: CC BY-SA 4.0). An absent, oversized or unreadable file is `unavailable`,
# never "no food sources" or "no drugs", and never an error for the graph answer.
REFERENCE_DIR = Path(__file__).resolve().parents[2] / "data" / "reference"
FOOD_ANCHOR = "metabolite_food_anchor.json"
DRUG_ANCHOR = "target_drug_anchor.json"
MAX_ANCHOR_BYTES = 4 * 1024 * 1024
MAX_FOOD_ANCHORS = 8
MAX_DRUG_TARGETS = 6
MAX_DRUGS_PER_TARGET = 5
# Positive system: the words that make a question about diet or about drugs. Anchors are attached
# only when one of these occurs, so an ordinary mechanism question ("is butyrate an agonist of
# GPR43?") is narrated exactly as before. A modulator word counts only beside an approval word.
FOOD_INTENT = re.compile(r"\b(?:foods?|diets?|dietary|eat|eating|nutrition(?:al)?|nutrients?|fib(?:er|re)s?"
                         r"|prebiotics?|meals?)\b", re.I)
DRUG_WORDS = re.compile(r"\b(?:drugs?|medications?|medicines?|pharmaceuticals?|pharmacolog\w*|pharmacotherap\w*"
                        r"|fda|ema|marketed)\b", re.I)
APPROVAL = re.compile(r"\bapprov(?:ed|al)\b", re.I)
MODULATOR = re.compile(r"\b(?:agonists?|antagonists?|inhibitors?|modulators?|therapeutics?|therap(?:y|ies))\b", re.I)
TARGET_CLASSES = ("Receptor", "Transporter", "Cytokine")
# DrugCentral rows whose upstream source carries other terms (DrugBank: Cc by-nc; kegg: not openly
# licensed) are not served from the CC BY-SA file; a drug left with no row is not served. Measured
# isolation; the committed file itself is unchanged.
EXCLUDED_DRUG_SOURCES = frozenset({"DRUGBANK", "KEGG DRUG"})


def drug_intent(question: str) -> bool:
    return bool(DRUG_WORDS.search(question) or (APPROVAL.search(question) and MODULATOR.search(question)))


@lru_cache(maxsize=8)
def _anchor_index(path: str):
    """(index by node name and grounding, provenance) for one anchor file, or None when absent,
    oversized or malformed. Cached per path: release mounts are immutable."""
    file = Path(path)
    try:
        if file.is_symlink() or not file.is_file() or file.stat().st_size > MAX_ANCHOR_BYTES:
            return None
        payload = json.loads(file.read_text())
        index = {}
        for anchor in payload["anchors"]:
            index[anchor["node"].casefold()] = anchor
            index[anchor["grounding"].casefold()] = anchor
        provenance = payload["_provenance"]
        if not isinstance(provenance, dict) or not provenance.get("licence_of_this_file"):
            return None
        return index, provenance
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _lookup(entity, reference_dir, filename) -> dict:
    loaded = None if reference_dir is None else _anchor_index(str(Path(reference_dir) / filename))
    if loaded is None:
        return {"entity": entity, "status": "unavailable", "anchor": None, "provenance": None}
    index, provenance = loaded
    anchor = index.get(entity.strip().casefold()) if isinstance(entity, str) else None
    source = {k: provenance[k] for k in ("sources", "licence_of_this_file", "caveats", "not_included") if k in provenance}
    return {"entity": entity, "status": "anchored" if anchor else "not_anchored", "anchor": anchor, "provenance": source}


def lookup_food_sources(entity: str, *, reference_dir: Path = REFERENCE_DIR) -> dict:
    """FooDB compound IDs and HMDB-reported sources for a served Metabolite (name or CURIE).

    `hmdb_reported_in` lists organisms HMDB reports the compound in. Those are occurrences, not
    concentrations, and never patient exposure; FooDB food-by-food contents are not included."""
    return _lookup(entity, reference_dir, FOOD_ANCHOR)


def lookup_drug_interactions(entity: str, *, reference_dir: Path = REFERENCE_DIR) -> dict:
    """Approved drugs acting on a served Receptor/Transporter/Cytokine (name or CURIE).

    Each drug carries its approving agencies, US marketing status (FDA Orange Book), the kept
    DrugCentral evidence rows, and `endogenous_metabolite_node` when the "drug" is a served
    metabolite: an endogenous ligand such as acetic acid at FFAR2, not a therapeutic."""
    return _lookup(entity, reference_dir, DRUG_ANCHOR)


def _named_in(question: str, names, *, gene_symbols: bool = False) -> list[str]:
    """Anchor keys (served node names, and their explicit synonyms) the question writes as whole
    words. Exact strings only, never a fuzzy match. For drug targets (`gene_symbols`), a short
    alphabetic key (`met`, `ret`, `camp`, `fxr`) counts only when the question does not write it in
    lower case, because several such gene symbols are also English words; metabolite keys (`zinc`,
    `gaba`) are matched in any case."""
    found = []
    for name in names:
        for spelling in (name, TARGET_SYNONYMS.get(name)):
            if not spelling or len(spelling) < 3:
                continue
            for match in re.finditer(r"(?<![\w-])" + re.escape(spelling) + r"(?![\w-])", question, re.I):
                if (not gene_symbols or len(spelling) > 4 or not spelling.isalpha()
                        or match.group(0) != match.group(0).lower()):
                    found.append(name)
                    break
            if found and found[-1] == name:
                break
    return found


def _food_record(anchor: dict) -> dict:
    hmdb = anchor.get("hmdb") or [{}]
    reported = anchor.get("hmdb_reported_in") or {}
    return {"kind": "food", "metabolite": anchor["node"], "grounding": anchor["grounding"],
            "foodb_compound": anchor["foodb_compounds"][0],
            "hmdb": " ".join(str(hmdb[0].get(key) or "") for key in ("accession", "name")).strip(),
            "hmdb_sources": anchor.get("hmdb_sources") or [], "hmdb_food_listed": bool(anchor.get("hmdb_food_listed")),
            "reported_in_plants": reported.get("plant") or [], "reported_in_animals": reported.get("animal") or [],
            "reported_in_microbes": reported.get("microbe") or [],
            "meaning": "HMDB-reported occurrence of this compound itself. Not a concentration, not dietary "
                       "exposure, and not a substrate that gut microbes ferment into it."}


def _drug_records(anchor: dict) -> tuple[list[dict], int]:
    """At most `MAX_DRUGS_PER_TARGET` drugs, mechanism-of-action rows and US-marketed drugs first.
    Only a partial list carries `list_partial_total_drugs_for_target`: sending both counts on every
    record led the live narrator to call a complete 3-of-3 list "partial"."""
    drugs = []
    for drug in anchor.get("drugs") or []:
        rows = [row for row in drug.get("evidence") or [] if row.get("source") not in EXCLUDED_DRUG_SOURCES]
        if rows:
            drugs.append((drug, rows))
    drugs.sort(key=lambda item: (not any(row.get("moa") for row in item[1]),
                                 item[0].get("us_marketing_status") != "marketed", item[0]["drug"]))
    records = [{"kind": "drug", "target": anchor["node"], "target_class": anchor.get("node_class"),
                "drug": drug["drug"], "drugcentral_struct_id": drug["drugcentral_struct_id"],
                "approved_by": drug.get("approved_by") or [], "us_marketing_status": drug.get("us_marketing_status"),
                "endogenous_metabolite_node": drug.get("endogenous_metabolite_node"),
                **({"list_partial_total_drugs_for_target": len(drugs)} if len(drugs) > MAX_DRUGS_PER_TARGET else {}),
                "actions": [{key: row.get(key) for key in ("action_type", "act_type", "act_value", "source", "moa")}
                            for row in rows]}
               for drug, rows in drugs[:MAX_DRUGS_PER_TARGET]]
    return records, max(0, len(drugs) - MAX_DRUGS_PER_TARGET)


def reference_anchors(question: str, resolved: dict, rows: list[dict], node_class, *, reference_dir) -> dict:
    """Dataset records for a diet or drug question, beside the graph rows, never inside them.

    Entities are taken in order from the router's resolved arguments, the question's own words and
    the rows' endpoints; `node_class(name)` decides which lookup applies (Metabolite -> food,
    Receptor/Transporter/Cytokine -> drug). Each kind reports one status: `not_requested` (the
    question is not about it), `unavailable` (no readable file), `not_anchored` or `anchored`."""
    want = {"food": bool(FOOD_INTENT.search(question)), "drug": drug_intent(question)}
    result = {"status": {kind: "not_requested" for kind in want}, "food": [], "drug": [],
              "further_drugs": {}, "provenance": {}}
    if not any(want.values()):
        return result
    files = {"food": FOOD_ANCHOR, "drug": DRUG_ANCHOR}
    loaded = {kind: None if reference_dir is None else _anchor_index(str(Path(reference_dir) / files[kind]))
              for kind in want if want[kind]}
    names = [value for value in resolved.values() for value in (value if isinstance(value, list) else [value])]
    for kind, entry in loaded.items():
        if entry is not None:
            names += _named_in(question, sorted({anchor["node"] for anchor in entry[0].values()}),
                               gene_symbols=kind == "drug")
    names += [row[side] for row in rows for side in ("source", "target")]
    for kind in want:
        if not want[kind]:
            continue
        if loaded[kind] is None:
            result["status"][kind] = "unavailable"
            continue
        index, provenance = loaded[kind]
        result["provenance"][kind] = {key: provenance[key] for key in ("sources", "licence_of_this_file", "caveats", "what")
                                      if key in provenance}
        result["status"][kind] = "not_anchored"
        seen = set()
        for name in dict.fromkeys(names):
            anchor = index.get(name.casefold())
            if anchor is None or anchor["node"] in seen:
                continue
            try:   # one malformed record is skipped; it never costs the other records or kind
                if kind == "food" and node_class(anchor["node"]) == "Metabolite" and len(seen) < MAX_FOOD_ANCHORS:
                    result["food"].append(_food_record(anchor))
                elif kind == "drug" and node_class(anchor["node"]) in TARGET_CLASSES and len(seen) < MAX_DRUG_TARGETS:
                    records, further = _drug_records(anchor)
                    if not records:
                        continue
                    result["drug"] += records
                    if further:
                        result["further_drugs"][anchor["node"]] = further
                else:
                    continue
            except (KeyError, TypeError, IndexError, AttributeError):
                continue
            seen.add(anchor["node"])
        if seen:
            result["status"][kind] = "anchored"
    return result


def executors(tools: PublicGraphTools) -> dict:
    """The tools this worker can run, keyed as `PUBLIC_TOOLS` names them."""
    run = {"explore": tools.explore, "metabolite_outcome": tools.metabolite_outcome, "path": tools.path,
           "produces": tools.produces, "outcome": tools.outcome, "microbe_panel": tools.microbe_panel}
    assert set(run) == set(PUBLIC_TOOLS), "every public tool needs exactly one executor"
    return run
