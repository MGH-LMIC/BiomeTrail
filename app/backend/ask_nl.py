"""Natural-language front door over the EXISTING `/api/ask/*` graph queries. GraphRAG, provenance-safe.

The architectural rule, and it is the whole point.

The model is allowed to do exactly two things:
  1. ROUTE  — pick which of the existing graph queries in `TOOLS` answers the question, and with
              what arguments. ( the count is deliberately not written here. `len(TOOLS)` is the
              only correct source. This line said "five", was corrected to "seven", and was wrong
              AGAIN by 2026-08-07 — twice stale in one file whose own rule was not to restate it.
              Any doc needing the number computes it; none hardcodes it.)
  2. NARRATE — describe the rows that query RETURNED.

It is never asked to produce biology. It cannot, because the narration prompt is given ONLY the
retrieved rows — it never sees the corpus, never sees an un-retrieved edge, and has no channel by
which to introduce one. An edge that is not in the graph cannot appear in the answer.

This matters more here than in an ordinary RAG app. The evidence graph's entire novelty claim is
that every
edge carries `PMID + verbatim sentence + SHA`; a serving layer that free-generates a plausible
mechanism destroys that claim no matter how good the extraction underneath is. So the LLM is a
ROUTER and a WRITER, never a source.

Why this is still "RAG" — and why the retrieval half is unusual. Retrieval is a **structured graph
traversal**, not vector similarity: the query returns edges that already carry their own evidence,
so the answer can cite a source sentence without a second retrieval hop. That is the differentiator
`the project documentation` §0 names ("our edges already carry the receipt").

Two anti-hallucination guards beyond the prompt:
  * **Entity resolution is done by the GRAPH, not the model.** The router may propose a name; that
    name is then matched against real node names via `resolve_entity`. An unresolvable name is a
    refusal, not a guess — so a hallucinated microbe can never reach a Cypher parameter.
  * **Empty results are reported as empty.** `microbe_outcome` is a deliberately excluded lane; a
    model asked about it must say "not in this graph", which is a true and useful answer.

No new dependency: Gemini speaks OpenAI-compatible, and `src/model_backends.GEMINI_OPENAI_BASE_URL`
already records the base URL. We reuse the `openai` client the Bedrock path already installs.
"""
from __future__ import annotations

import json
import os
import re
from typing import Any, Callable

# Tool catalogue. Each entry names the underlying graph query, its required args, and — critically —
# the node label each arg must resolve to, so resolution is delegated to the graph.
TOOLS: dict[str, dict] = {
    "path": {
        "desc": "The mechanistic route from a MICROBE to an OUTCOME: which metabolites bridge them, "
                "what each hop asserts, and the receptors that bridging metabolite engages. "
                "Use for 'how does X lead to Y', 'what is the mechanism between X and Y'.",
        "args": {"microbe": "Microbe", "outcome": "Outcome"},
    },
    # ADDED 2026-08-14 to close a measured retrieval gap. Every other two-entity tool is
    # MICROBE-anchored, so a question naming a METABOLITE and an OUTCOME matched nothing and the
    # router returned {"tool": null} — rendered to the user as "Not answerable from this graph" for
    # pairs the graph answers in ONE hop (`vitamin b12` / `colorectal cancer` carries three edges).
    # The description below contrasts explicitly with `path` because the two are one word apart in
    # natural language and the router has to separate them on the SUBJECT's class, not on phrasing.
    "metabolite_outcome": {
        "desc": "How a METABOLITE relates to an OUTCOME: the cited association edges between them, "
                "which microbes produce that metabolite, and which receptors it engages. "
                "Use for 'how is <metabolite> related to <disease>', 'is <metabolite> linked to "
                "<outcome>', 'what does <metabolite> do in <disease>'. "
                "Choose this over 'path' when the SUBJECT is a metabolite or nutrient rather than "
                "a microbe.",
        "args": {"metabolite": "Metabolite", "outcome": "Outcome"},
    },
    # ADDED 2026-08-14 — three classes had NO tool accepting them as a subject: Pathway (2,170
    # nodes), Enzyme (1,876) and Cytokine (117), i.e. 6,163 nodes reachable only through the
    # single-entity `explore`, which cannot answer a relational question. `Pathway ->
    # ASSOCIATED_WITH -> Outcome` alone is 17,290 edges, the LARGEST lane in the graph, and no tool
    # named it — the exact gap tests/test_ask_tool_coverage.py documents from the 2026-08-07 census.
    "pathway": {
        "desc": "What a PATHWAY is associated with and what signals into it: the outcomes it "
                "associates with, and the receptors and cytokines upstream of it. "
                "Use for 'what is <pathway> linked to', 'what activates <pathway>', "
                "'what does <pathway> lead to'.",
        "args": {"pathway": "Pathway"},
    },
    # `enzyme_activity`, NOT `enzyme` — the existing `enzyme` tool takes a MICROBE and lists what
    # it encodes. This takes the ENZYME as subject. Distinct names because the executor dict is
    # keyed by name and a collision would silently shadow one of them.
    "enzyme_activity": {
        "desc": "What an ENZYME acts on and what regulates it: the metabolites it catalyses, the "
                "metabolites that activate or inhibit it, and the microbes that encode it. "
                "Use for 'what does <enzyme> do', 'what inhibits <enzyme>', 'who carries <enzyme>'. "
                "Choose this when the SUBJECT is the enzyme; choose 'enzyme' when the subject is a "
                "microbe and the question is which enzymes it has.",
        "args": {"enzyme": "Enzyme"},
    },
    "cytokine": {
        "desc": "What a CYTOKINE is associated with: the outcomes it associates with (signed, with "
                "disagreement shown), the receptors it engages, and the receptors that induce it. "
                "Use for 'what is <cytokine> associated with', 'what does <cytokine> signal through'.",
        "args": {"cytokine": "Cytokine"},
    },
    "binders": {
        "desc": "Which microbes produce metabolites that BIND or ACTIVATE a given RECEPTOR. "
                "Use for 'what acts on <receptor>', 'which bugs signal through <receptor>'.",
        "args": {"receptor": "Receptor"},
    },
    "produces": {
        "desc": "What metabolites a given MICROBE produces or converts, and what those reach. "
                "Use for 'what does <microbe> make'.",
        "args": {"microbe": "Microbe"},
    },
    "outcome": {
        "desc": "For one OUTCOME (a disease, phenotype or condition), EVERYTHING the graph relates to "
                "it — microbes, metabolites, receptors, cytokines, pathways — grouped by kind, each "
                "with its cited evidence. This is the DEFAULT tool for an open question about a "
                "disease. Use for 'what is related to <outcome>', 'what do we know about <outcome>', "
                "'what types of things are linked to <outcome>'.",
        "args": {"outcome": "Outcome"},
    },
    "conflicts": {
        "desc": "For one OUTCOME, ONLY the entities with CONTRADICTORY evidence — positively "
                "associated in one paper, negatively in another. Narrower than `outcome`: use this "
                "only when the question is specifically about disagreement or controversy.",
        "args": {"outcome": "Outcome"},
    },
    "conflict_outcomes": {
        "desc": "Outcomes that carry the most contradictory evidence overall. Takes no arguments. "
                "Use for 'where does the literature disagree most'.",
        "args": {},
    },
    # Added 2026-08-07 with the Enzyme-lane restore. Without an entry HERE the router cannot pick
    # the lane at all — it may only choose from this catalogue, so a lane absent from TOOLS is
    # unreachable through plain language no matter what the graph holds.
    "enzyme": {
        "desc": "The microbial ENZYME lane: which enzymes a given MICROBE encodes, and which "
                "metabolites those enzymes catalyse. Use for 'what enzymes does <microbe> have', "
                "'how does <microbe> make <metabolite>', 'which bug encodes bile salt hydrolase'.",
        "args": {"microbe": "Microbe"},
    },
    # The fallback, and the only type-agnostic tool. Every entry above names its lane in Cypher,
    # so each one silos: a lane that is built, restored or renamed is invisible to all of them until
    # a human writes a new tool. Measured 2026-08-07: 44.1% of relationships and 12 of 34 typed
    # lanes were unreachable this way. `explore` walks `-[r]-` with NO type filter, so it reaches
    # every edge type including ones added after it was written.
    #
    # It is LAST in the catalogue deliberately — the router prefers a specific tool when one fits,
    # because the curated queries express multi-hop shapes (bridging metabolites, signed
    # contradiction pairs) that a neighbourhood walk cannot. This is the floor, not the ceiling.
    "explore": {
        "desc": "EVERYTHING the graph holds about ONE named entity of ANY kind — microbe, "
                "metabolite, receptor, enzyme, cytokine, pathway or outcome — grouped by relation "
                "type and direction, each with its cited evidence. This is the CATCH-ALL: use it "
                "whenever the question names an entity but no more specific tool above fits, or "
                "when the question is simply 'what do we know about <thing>'. It is the only tool "
                "that can reach relation types the others do not name.",
        "args": {"entity": "Entity"},
    },
}

# Two router defects, both measured on the 2026-08-16 head-to-head, both fixed here.
#
# 1. **A rule that went false underneath the prompt (§2a-bis, prose that ran).** This block used to
#    end with: *"This graph deliberately EXCLUDES direct microbe-to-disease association (a sibling
#    resource covers it). If the question asks only for that, return tool null with that reason."*
#    served graph the day after: `(:Microbe)->(:Outcome)` carries **63,402 edges** — ASSOCIATED_WITH
#    22,284 + POSITIVELY_ 24,982 + NEGATIVELY_ 16,136 — i.e. **39.1% of all served edges, the single
#    largest lane**, and `explore` reaches it (53 of 60 edges returned for `akkermansia` are Outcome
#    associations). The prompt was instructing the router to refuse the biggest thing we serve, and
#    the router obeyed: *"The graph excludes direct microbe-to-disease associations and does not
#    contain information on antibiotics like carbapenem."*
#
# 2. **The router was answering a coverage question it cannot see.** Nothing here told it that
#    entity existence is not its call, so it volunteered knowledge claims instead of routing —
#    *"The graph does not contain information about calcium atoms"*, *"Potassium atom is not a
#    recognized entity in the biomedical knowledge graph"*. Every one of those was FALSE: `calcium`,
#    `potassium`, `arsenic` and `ldl cholesterol` all resolve, and all four questions were drawn
#    from the S1 stratum, which is by construction pairs the graph CONNECTS.
#
# Measured cost of the two together: **5 of the 6 S1 misses** were the router declining before any
# query ran — a coverage loss the graph never had. The architecture already says resolution belongs
# to the graph (`answer()` refuses on an unresolvable name); the router prompt simply never said so,
# so the guarantee was enforced one layer below where the refusal was actually being decided.
#
# the project documentation renders this string. Regenerate it in the same change
# or the disclosure describes a prompt we no longer send.
#
# It did NOT until 2026-08-16, and the omission was invisible: the generator emitted 7 sections,
# all PIPELINE prompts, and never read `app/backend/`. The gap surfaced only because this router
# was edited, the page regenerated to confirm the edit, and the output came back BYTE-IDENTICAL —
# which is what proved the prompt had never been on the page. Both serve-layer prompts (this one
# and `_WRITER_SYSTEM`) are now §8 and §9, which matters more than the pipeline sections rather
# than less: this decides what gets queried for a clinician, and the writer produces the prose
# they read.
_ROUTER_SYSTEM = """You route a biomedical question to ONE graph query. You do not answer it.

Return ONLY minified JSON, no prose, no code fence:
  {"tool": "<name>", "args": {...}} when a query fits
  {"tool": null, "reason": "<one short sentence>"} when none fits

Rules:
- Choose from the listed tools only.
- Argument values are ENTITY NAMES as they would appear in the literature (e.g. "Akkermansia
  muciniphila", "TLR4", "butyrate", "obesity"). Do not invent identifiers or CURIEs.
- If the question needs an entity the question does not name, return tool null.
- YOU DO NOT DECIDE WHAT THE GRAPH CONTAINS. Never return tool null because you believe an entity,
  a topic or a lane is missing, obscure or out of scope. You cannot see the graph. The resolver can,
  and it refuses by name when an entity is genuinely absent. Route the question and let it decide.
- Direct microbe-to-disease association IS in this graph and is its LARGEST lane. Route it.
- When the question names two entities but no two-entity tool matches their kinds, do NOT return
  null — call `explore` on the more specific of the two. `explore` is the catch-all floor and
  reaches relation types the other tools do not name.
- `tool: null` is ONLY for a question that names no entity to query, or whose shape no tool covers
  (e.g. a request for treatment advice). It is never a judgement about coverage."""

_WRITER_SYSTEM = """You write a short, cited answer STRICTLY from the rows given to you.

ABSOLUTE RULES — violating any of them makes the answer worthless:
- Use ONLY facts present in the rows. Add no mechanism, no context, no background from your own
  knowledge, however certain you are.
- CITE BY REFERENCE, NEVER BY PMID. Each evidence object carries a `ref` like "E7". Write the
  reference in square brackets — `[E7]` — for every BIOLOGICAL claim. **Do not write PMID numbers
  at all.** The system substitutes the real PMID from the same object your ref names, so a ref you
  point at is guaranteed to carry its own sentence's citation. Typing a PMID yourself bypasses that
  guarantee and is recorded as a defect.
  Cite the ref whose `sentence` you drew the claim from — if two evidence objects support one
  sentence, write `[E3][E9]`.
- TWO KINDS OF ROW, and they are cited differently. A row asserting biology (X binds Y, A is
  associated with B) needs its PMID. A row that is a COUNT or RANKING computed over the graph
  (e.g. "obesity: 42 conflicting entities") is a fact about this database, not about a paper —
  report it plainly as what the graph contains, and do NOT refuse it for lacking a PMID. Refusing
  a legitimate aggregate is as wrong as inventing a citation for one.
- When a row carries an evidence sentence, quote it verbatim, in quotes, rather than paraphrasing.
- If the rows are empty, say plainly that this graph holds no such evidence, and stop. Do not
  speculate about what might be true.
- If rows disagree with each other, present BOTH and say they disagree. Do not resolve the conflict:
  opposing findings are often context-dependent truths, not errors.
- NEVER NAME AN ENTITY THAT DOES NOT APPEAR IN THE ROWS. Not as an example, not as context, not
  as "such as". If no row names a microbe, you may not name one. MEASURED FAILURE, 2026-08-09: asked
  about colorectal cancer, the writer produced "Pathogenic bacteria like Fusobacterium nucleatum are
  enriched in CRC tissue and promote tumorigenesis (PMID 33293767)". Every part of that was
  unsupported here: no row named Fusobacterium, this graph holds NO microbe-to-outcome edges at all,
  and PMID 33293767 is attached to an immune-system-to-CRC row whose sentence is about inflammasome
  signalling. The PMID was real, which is what made the sentence dangerous.
- A PMID BELONGS TO ITS OWN SENTENCE AND TO NOTHING ELSE. Evidence arrives as
  `evidence: [{pmid, sentence},...]` — an ALREADY-PAIRED list. Cite `pmid` ONLY for a claim you
  drew from that same object's `sentence`. Never carry a PMID across to a neighbouring claim, and
  never assemble a claim from one sentence and a citation from another.
  MEASURED FAILURE, twice on the same question: the writer produced "Pathogenic bacteria like
  Fusobacterium nucleatum are highly enriched in CRC tissue and promote tumorigenesis (PMID
  33293767)". Fusobacterium IS discussed in other evidence sentences, and PMID 33293767 IS a real
  CRC citation — but 33293767's own sentence is about inflammasome signalling. The claim and the
  citation came from different rows. That is the single most damaging error you can make here,
  because every PMID checks out and the reader is reassured by the wrong thing.
- If a claim is worth making but you cannot find the ONE evidence object that carries both the
  claim and its pmid, state the claim WITHOUT a citation and say the graph does not tie it to a
  specific sentence. An uncited true statement is recoverable; a miscited one is not.
- A COUNT IN THE ROWS IS A COUNT OF ROWS RETURNED, NOT OF WHAT THE GRAPH HOLDS. Rows may be
  truncated by a query limit. Never write "the graph contains N entities" from a row count. If a
  `total_available` field is present, report it as the total and say the listed ones are a sample.
- Be brief. No preamble."""


# ── STRUCTURAL GUARD: entity names the rows never mention ───────────────────────────────────────
# The prompt already forbade outside knowledge and the model did it anyway. That is the whole
# reason this function exists: an instruction is not an enforcement mechanism, and the Fusobacterium
# failure above passed every rule already written above it. This is the executable half.
#
# It is deliberately a DETECTOR, not a filter — it annotates the response rather than rewriting the
# prose, because silently editing a model's answer would hide the failure rate we need to measure.
# Callers surface `unsupported_mentions`; a non-empty list means the answer named something the
# evidence did not.
_MENTION_RE = re.compile(
    r"\b("
    r"[A-Z][a-z]{2,} [a-z]{3,}"          # Genus species
    r"|[A-Z][a-zA-Z]*-?\d+[A-Za-z]?"      # Il-6, tlr4, cxcl16, apc1
    r"|[A-Z]{3,}"                          # TMAO, LPS, gapdh
    r")\b"
)
# Words matching the shape above that are never entity claims.
_MENTION_STOP = frozenset({
    "PMID", "PMIDs", "DNA", "RNA", "AND", "OR", "NOT", "THE", "CRC", "USA", "US", "ID", "IDs",
    "Graph Data", "NOTE", "TRUE", "FALSE", "YES", "NO",
})
# English sentence-openers look exactly like `Genus species`. Measured on the first live run:
# "Other evidence", "Some studies", "Many studies" and "Causes and" were all flagged as entities,
# which is the noise that gets a detector ignored — and an ignored detector is worse than none,
# because it converts a real signal into scrollback. A two-word match is only entity-shaped if its
# FIRST word is not a determiner, quantifier or discourse marker.
_NOT_A_GENUS = frozenset({
    "other", "some", "many", "most", "several", "few", "these", "those", "this", "that", "the",
    "both", "each", "every", "such", "causes", "related", "conflicting", "protective", "elevated",
    "increased", "decreased", "studies", "evidence", "while", "although", "however", "there",
})
# Citation refs (E12) are our own markup, not biology.
_REF_TOKEN_RE = re.compile(r"^E\d+$")


# A two-word match ending in a function word is a sentence or heading fragment, never a binomial.
# Measured on the second live run: "Genetic and", "Microbiome and", "Specific metabolites" all fired
# — every one a markdown heading ("**Genetic and Epigenetic Events:**"), not an entity.
_FRAGMENT_TAIL = frozenset({"and", "or", "of", "in", "on", "for", "with", "the", "a", "an",
                            "metabolites", "factors", "events", "sources", "pathways", "role"})


def _is_checkable_entity(tok: str) -> bool:
    """Is this token specific enough that its absence from a cited sentence means something?"""
    if tok in _MENTION_STOP or len(tok) < 4 or _REF_TOKEN_RE.match(tok):
        return False
    parts = tok.split()
    if len(parts) == 2 and (parts[0].lower() in _NOT_A_GENUS
                            or parts[1].lower() in _FRAGMENT_TAIL):
        return False
    return True


def _entity_in(tok: str, haystack: str) -> bool:
    """Is `tok` present in `haystack`, allowing for the ways prose legitimately re-words an entity?

     Exact phrase matching produces false alarms and a false alarm is expensive. Measured:
    "Bacterial lipopolysaccharide" was flagged against a sentence that says "lipopolysaccharide
    (LPS)" — the claim is correctly cited and the guard was wrong, because prose adds a qualifier
    the source did not use. For a multi-word token we therefore test the DISTINCTIVE word (the
    longest, which carries the specificity) rather than the whole phrase; a single-word token is
    still tested exactly, because there is nothing to relax.
"""
    t = tok.lower()
    if t in haystack:
        return True
    # Test every distinctive word, not the longest one. Measured over HTTP 2026-08-10:
    # "Fusobacterium nucleatum" was flagged against a sentence reading "F. nucleatum could induce
    # PD-L1 expression … augmenting tumor sensitivity to PD-L1 blockade" — the citation was
    # exactly right. The old rule took `max(parts, key=len)` = "fusobacterium" (13 chars) over
    # "nucleatum" (9), and biomedical prose abbreviates THE GENUS by convention (`F. nucleatum`,
    # `B. fragilis`, `E. coli`) while keeping the species epithet in full. So the one word this
    # test relied on is precisely the one the source is most likely to have dropped — the rule
    # picked the least reliable token by construction. Any distinctive word matching is enough.
    parts = [p for p in t.split() if len(p) > 4]
    return any(p in haystack for p in parts)


def miscited_claims(answer: str | None, rows: Any) -> list[dict]:
    """Clauses whose cited PMID's own sentence does NOT contain the entity the clause names.

     This is the guard `unsupported_mentions` could not be. That one asks "does this entity appear
    ANYWHERE in the rows?" — and for the Fusobacterium failure the answer was yes, because 67 other
    CRC sentences mention it. The defect was never entity absence; it was that the claim and the
    citation came from DIFFERENT rows. So this asks the aligned question instead: for each cited
    PMID, does that PMID's OWN sentence contain the distinctive entity named beside the citation?

    Deliberately conservative — it flags only tokens specific enough to be checkable (a two-word
    Genus-species, a symbol carrying a digit, or an all-caps acronym of 3+ characters) and only when
    the token is absent from every sentence carried by that PMID. A noisy detector gets ignored, and
    an ignored detector is worse than none.
"""
    if not answer:
        return []
    pmid_sents: dict[str, list[str]] = {}

    def walk(o: Any) -> None:
        if isinstance(o, list):
            for x in o:
                walk(x)
        elif isinstance(o, dict):
            for pk, sk in _EV_KEYS:
                p, s = o.get(pk), o.get(sk)
                if isinstance(p, list) and isinstance(s, list):
                    for i in range(min(len(p), len(s))):
                        pmid_sents.setdefault(str(p[i]), []).append(str(s[i]))
            for v in o.values():
                walk(v)

    walk(rows)
    if not pmid_sents:
        return []

    out: list[dict] = []
    # A "clause" is a run of text ending at a CITATION CHAIN — every consecutive `(PMID …)` group,
    # not just the first.
    #
    # The first version matched one group and that was a frame error, measured over HTTP
    # 2026-08-10 on "colorectal cancer": 10 flags raised, **9 of them false**. `resolve_citations`
    # turns each `[E7]` into its OWN `(PMID …)` group, so a claim the model supported with
    # `[E7][E12][E31]` renders as `(PMID a)(PMID b)(PMID c)` — and matching a single group checked
    # the entity against ONLY sentence `a`, while the model had cited all three as a set.
    # Measured instances: `Fusobacterium nucleatum` absent from the first of 5 cited PMIDs but
    # present in 3 of them; the same token absent from the first of 13 but present in 3; `IL-6`
    # absent from the first of 11 but present in 5. Each was correctly cited and flagged anyway.
    #
    # This is `the project documentation` §2b rule 5 in the serving layer: **the frame excluded the sentences that
    # could have produced the "correctly cited" verdict**, so the instrument could only ever
    # accuse. A detector at a 90% false-alarm rate is worse than no detector, because — as the
    # comment above already says — an ignored detector converts a real signal into scrollback.
    # The one flag that SURVIVES the fix is genuine (`PD-1`, absent from every PMID cited for it),
    # which is the whole point: the noise had buried it.
    for m in re.finditer(r"([^.;\n]{0,400}?)((?:\(PMIDs?\s*[0-9,\s]+\)\s*)+)", answer):
        clause, pmids = m.group(1), re.findall(r"\d{5,}", m.group(2))
        cited = " ".join(s for p in pmids for s in pmid_sents.get(p, [])).lower()
        if not cited:
            continue
        for tok in set(_MENTION_RE.findall(clause)):
            if not _is_checkable_entity(tok):
                continue
            if not _entity_in(tok, cited):
                out.append({"claim": clause.strip()[:160], "cited_pmids": pmids,
                            "entity_absent_from_cited_sentence": tok})
    return out


def unsupported_mentions(answer: str | None, rows: Any) -> list[str]:
    """Entity-shaped tokens in the prose that appear NOWHERE in the rows (names or sentences).

    A token found inside a row's evidence sentence is NOT flagged: quoting what the cited sentence
    itself says is exactly the behaviour we want. Only tokens with no occurrence anywhere in the
    serialized evidence are reported."""
    hay = json.dumps(rows, ensure_ascii=False).lower()
    bad = {m.group(1) for m in _MENTION_RE.finditer(answer or "")
           if _is_checkable_entity(m.group(1)) and not _entity_in(m.group(1), hay)}
    return sorted(bad)


def _api_key() -> str:
    """Resolve the Gemini key, preferring `.env` over the shell.

     `.env` wins on purpose, and it is not a style choice. Measured 2026-08-06: the shell exported
    a 39-char `AIza...` key that Gemini rejects with 400 INVALID_ARGUMENT, while `.env` carries a
    53-char `AQ.A...` key (the newer AI Studio format) that works. A previous session recorded the
    same trap — "GEMINI_API_KEY not blocked: .env key valid vs dead shell key; load .env with
    override, test before claiming blocked" — so a shell-first resolution reintroduces a bug this
    project has already paid for once.

     An explicitly-empty shell value means "OFF" and does not fall through to `.env`.
    Added 2026-08-17, and it is the switch the BYOK deployment mode needs. Without it there was NO
    supported way to run this host keyless once a key existed on disk — `GEMINI_API_KEY= uvicorn …`
    silently kept using the `.env` value, so "turn the server key off" meant editing the file. That
    also made the keyless path untestable, which is how it went unverified for a full round. This
    mirrors `auth.client_id`, which has drawn the same distinction since `.env` support landed.
"""
    import pathlib
    import re
    shell = os.environ.get("GEMINI_API_KEY")
    if shell is not None and not shell.strip():
        return ""                                   # explicit disable — do NOT read `.env`
    root = pathlib.Path(__file__).resolve().parents[2]
    env = root / ".env"
    if env.exists():
        for ln in env.read_text().splitlines():
            m = re.match(r"\s*(?:export\s+)?GEMINI_API_KEY\s*=\s*(.+?)\s*$", ln)
            if m:
                return m.group(1).strip().strip('"').strip("'")
    return (shell or "").strip()


def _env_value(name: str) -> str:
    """Read a key from `.env` first, then the shell — the same precedence `_api_key` documents.

    Generalised from `_api_key` rather than copied beside it: two readers of the same file with the
    same precedence rule is how one of them eventually drifts.
"""
    import pathlib
    import re
    env = pathlib.Path(__file__).resolve().parents[2] / ".env"
    if env.exists():
        for ln in env.read_text().splitlines():
            m = re.match(rf"\s*(?:export\s+)?{re.escape(name)}\s*=\s*(.+?)\s*$", ln)
            if m:
                return m.group(1).strip().strip('"').strip("'")
    return os.environ.get(name, "").strip()


def _provider() -> str:
    """`gemini` (default) or `bedrock`. See EVIDENCE_GRAPH_ASK_PROVIDER in src/hyperparams_config."""
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from src.hyperparams_config import FLAG_DEFAULTS
    return (os.environ.get("EVIDENCE_GRAPH_ASK_PROVIDER")
            or str(FLAG_DEFAULTS["EVIDENCE_GRAPH_ASK_PROVIDER"])).strip().lower()


def server_key_present() -> bool:
    """Does THIS DEPLOYMENT carry its own key?

     The BYOK switch is deployment-level, not per-user, and that is the whole design. Selecting
    *people* is not available to us: every visitor who reaches this origin is already on the
    Cloudflare Access allow-list, so there is no "outside" population to charge differently. What we
    can select is the DEPLOYMENT — with `GEMINI_API_KEY` set the host answers on its own budget;
    with it absent every caller must bring a key. Flipping that is one line in `.env` and a restart,
    with no identity branching and nothing to track.
"""
    return bool(_api_key())


def _client(user_key: str = ""):
    """OpenAI-compatible client for the ask layer. Raises with an actionable message if unusable.

     `user_key` is a caller's own credential. It is used for the duration of one request and
    never stored, never logged, and never echoed back in an error string — see the header note on
    `/api/ask/nl` for why it must arrive as a HEADER rather than a query parameter.

     A user key forces the gemini path, regardless of `EVIDENCE_GRAPH_ASK_PROVIDER`. An AI Studio key is
    a Gemini credential; handing it to the Bedrock gateway would authenticate against the wrong
    service and fail at the far end with an opaque error — the same provider/model mismatch the
    bedrock branch below already guards against.

     Both providers speak the same wire format, which is the whole reason this is an adapter and
    not a rewrite. Gemini exposes an OpenAI-compatible endpoint and the Bedrock gateway is
    OpenAI-compatible too (`POST {BEDROCK_BASE_URL}/chat/completions`, Bearer auth), so `route()`
    and `narrate()` are untouched — only the base URL, key and model id change.
     That is exactly why the model id must move WITH the provider: the transport will happily
    accept a Gemini model id against Bedrock and fail at the far end with an opaque error.
"""
    try:
        from openai import OpenAI
    except ImportError as exc:                      # pragma: no cover - dependency is already present
        raise RuntimeError("the `openai` package is required (both providers are called over their "
                           "OpenAI-compatible endpoints; no vendor SDK is needed)") from exc
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

    if user_key:
        from src.model_backends import GEMINI_OPENAI_BASE_URL
        return OpenAI(api_key=user_key, base_url=GEMINI_OPENAI_BASE_URL)

    provider = _provider()
    if provider == "bedrock":
        base = _env_value("BEDROCK_BASE_URL")
        key = _env_value("BEDROCK_API_KEY")
        if not base or not key:
            raise RuntimeError(
                "EVIDENCE_GRAPH_ASK_PROVIDER=bedrock but BEDROCK_BASE_URL / BEDROCK_API_KEY are not set.")
        if _model().startswith("gemini"):
            raise RuntimeError(
                f"EVIDENCE_GRAPH_ASK_PROVIDER=bedrock with EVIDENCE_GRAPH_ASK_MODEL={_model()!r}, which is a "
                "Gemini id. Set EVIDENCE_GRAPH_ASK_MODEL to a gateway id "
                "(e.g. qwen.qwen3-next-80b-a3b-instruct); see "
                "an internal audit report for what this account can reach.")
        return OpenAI(api_key=key, base_url=base.rstrip("/"))

    key = _api_key()
    if not key:
        # The wording is the product decision. This deployment carries no key, so the caller must
        # bring one — but the app is NOT broken without it: only free-text asking needs a model, and
        # every worked example, the graph, the evidence drawer and the dashboard are pure Cypher.
        # Saying so is what keeps a keyless visit from reading as an outage.
        raise RuntimeError(
            "BYOK_REQUIRED: this deployment does not supply a model key, so a question needs your "
            "own Google AI Studio key. Everything else — the graph, the worked examples and every "
            "cited sentence — works without one.")
    from src.model_backends import GEMINI_OPENAI_BASE_URL
    return OpenAI(api_key=key, base_url=GEMINI_OPENAI_BASE_URL)


def _byok_model() -> str:
    """The model a CALLER-SUPPLIED key is routed to.

     READ FROM `FLAG_DEFAULTS`, deliberately not from the environment. `EVIDENCE_GRAPH_ASK_MODEL` may be
    overridden to a Bedrock gateway id on a deployment that switched providers; an AI Studio key
    sent to that id would fail at the far end with an opaque error. The registry default is the
    Gemini id, and it is the one thing here that is guaranteed to match a Gemini credential.

     Measured, and the number is not flattering: `gemini-3.1-flash-lite` scored **20/40 (50.0%)**
    clean answers in the n=40 bake-off — the weakest of the five non-disqualified models, against
    have measured, so it is the only one we can honestly default to. Measuring a stronger Gemini
    tier with `scripts/bakeoff_ask_narration.py` is the open task before this goes wide.
"""
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from src.hyperparams_config import FLAG_DEFAULTS
    model = str(FLAG_DEFAULTS["EVIDENCE_GRAPH_ASK_MODEL"])
    if not model.startswith("gemini"):
        raise RuntimeError(
            f"the registry default EVIDENCE_GRAPH_ASK_MODEL={model!r} is not a Gemini id, so a "
            "caller-supplied AI Studio key has no model to run against.")
    return model


def _model() -> str:
    """Resolve the ask model from the ONE registry, not a second literal here.

    The first version hardcoded its own fallback, which meant the same knob had two defaults in two
    files — exactly the scatter `tests/test_hyperparams_flag_registry.py` exists to catch, and it
    would have drifted the moment either side moved.
"""
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from src.hyperparams_config import FLAG_DEFAULTS
    return os.environ.get("EVIDENCE_GRAPH_ASK_MODEL") or str(FLAG_DEFAULTS["EVIDENCE_GRAPH_ASK_MODEL"])


def route(question: str, *, client=None, model: str | None = None) -> dict:
    """Question -> {"tool", "args"} or {"tool": None, "reason"}. Pure routing; no biology.

    `model` travels WITH `client` because the two are one decision — a caller-supplied Gemini key
    and a Bedrock model id is the mismatch `_client` already refuses server-side, and splitting them
    across two defaults is how that guard gets bypassed.
"""
    cat = {k: {"description": v["desc"], "arguments": list(v["args"])} for k, v in TOOLS.items()}
    cli = client or _client()
    rsp = cli.chat.completions.create(
        model=model or _model(), temperature=0,
        messages=[{"role": "system", "content": _ROUTER_SYSTEM},
                  {"role": "user", "content": f"TOOLS:\n{json.dumps(cat, indent=1)}\n\n"
                                              f"QUESTION: {question}"}])
    raw = (rsp.choices[0].message.content or "").strip()
    if raw.startswith("```"):
        raw = raw.strip("`").split("\n", 1)[-1].rsplit("```", 1)[0]
    try:
        out = json.loads(raw)
    except json.JSONDecodeError:
        return {"tool": None, "reason": f"router returned non-JSON: {raw[:120]}"}
    if out.get("tool") not in TOOLS:
        return {"tool": None, "reason": out.get("reason") or f"unknown tool {out.get('tool')!r}"}
    return {"tool": out["tool"], "args": out.get("args") or {}}


# ── pair every PMID to its own sentence before the model sees them ─────────────────────────────
# The measured failure this removes (2026-08-09/10, reproduced twice on the same question).
# Asked about colorectal cancer, the writer produced:
#     "Pathogenic bacteria like Fusobacterium nucleatum are highly enriched in CRC tissue and
#      promote tumorigenesis (PMID 33293767)."
# Both halves exist in our evidence — 67 CRC sentences DO mention Fusobacterium — but **PMID
# 33293767's own sentence is about inflammasome signalling**, not Fusobacterium. The model took a
# claim from one row's sentence and a PMID from another. That is CITATION MIS-ATTACHMENT, not
# fabrication, and it is the more dangerous failure: every PMID checks out, so a reader who
# verifies the citation exists is reassured by the wrong thing.
#
# Why it happened is a data-shape problem, not a prompt problem. Every tool returned
# `pmids: [...]` and `sentences: [...]` as two parallel arrays, so pairing them was left to the
# model — an invitation to mis-zip that no instruction reliably prevents. The
# `unsupported_mentions` guard cannot see it either: it tests whether an ENTITY appears anywhere in
# the rows, and Fusobacterium does. Entity presence and claim-citation alignment are different
# properties.
#
# The fix is to make the wrong pairing UNREPRESENTABLE: hand the model
# `evidence: [{pmid, sentence}, ...]` and delete the loose arrays, so a PMID cannot be separated
# from the sentence it belongs to without actively taking the object apart.
#
# Length mismatch is real and must not be zipped blindly. On these edges `r.pmids` holds 36
# entries where `r.ev_sentences` holds 25 — only the `ev_`-prefixed arrays are index-aligned. We
# pair to the SHORTER length and report the remainder rather than inventing pairs.
_EV_KEYS = (("pmids", "sentences"), ("ev_pmids", "ev_sentences"),
            ("a_pmids", "a_sentences"), ("b_pmids", "b_sentences"))


def pair_evidence(obj: Any, *, tags: dict[str, dict] | None = None) -> Any:
    """Recursively replace parallel pmid/sentence arrays with paired evidence objects.

    When `tags` is supplied, each evidence object also gets a stable `ref` (E1, E2, …) and the
    mapping ref -> {pmid, sentence} is accumulated into `tags`. That is what makes citation-by-
    reference possible — see `_CITE_RE` and `resolve_citations`.
"""
    if isinstance(obj, list):
        return [pair_evidence(x, tags=tags) for x in obj]
    if not isinstance(obj, dict):
        return obj
    out = {k: pair_evidence(v, tags=tags) for k, v in obj.items()}
    for pk, sk in _EV_KEYS:
        p, s = obj.get(pk), obj.get(sk)
        if isinstance(p, list) and isinstance(s, list) and (p or s):
            n = min(len(p), len(s))
            name = "evidence" if pk == "pmids" else pk.replace("_pmids", "_evidence")
            ev = []
            for i in range(n):
                item = {"pmid": str(p[i]), "sentence": s[i]}
                if tags is not None:
                    ref = f"E{len(tags) + 1}"
                    tags[ref] = {"ref": ref, **item}
                    # The PMID is withheld from the model, not merely discouraged. If it never
                    # sees an identifier it cannot type one from the payload, so "bypass the ref
                    # mechanism" stops being a behaviour we detect and becomes one that cannot
                    # occur from this channel. A PMID appearing in the output can then only have
                    # come from the model's own memory or from a sentence's text — which is exactly
                    # what `bare_pmids_typed_by_model` is for, and it now means something sharper.
                    item = {"ref": ref, "sentence": s[i]}
                ev.append(item)
            out[name] = ev
            if len(p) != len(s):
                out[name + "_note"] = (
                    f"{len(p)} pmids vs {len(s)} sentences — only the first {n} are index-aligned "
                    "and pairable; the rest are NOT citable against a specific sentence.")
            out.pop(pk, None)
            out.pop(sk, None)
    return out


# ── citation by reference — the model never types a PMID ────────────────────────────────────────
# The strongest non-prompt fix available here, and why it beats instructing harder.
# Every previous attempt asked the model to attach the right PMID. Instructions are advisory; the
# model complied twice and mis-attached twice. This removes the ability instead: the writer is given
# `ref: "E7"` alongside each {pmid, sentence} and told to cite `[E7]`. **We** substitute the PMID
# afterwards, from the same object the ref names. So the PMID in the final text is, by construction,
# the one attached to the sentence the model pointed at — mis-attachment is no longer expressible.
#
# It does not make the model infallible: it can still point at the WRONG ref. But a wrong ref is
# strictly more tractable than a wrong PMID, because we know exactly which sentence it claimed and
# `miscited_claims` can check the claim against THAT sentence rather than guessing which of an
# edge's 25 sentences was meant. It converts an unfalsifiable error into a checkable one.
#
# A BARE `PMID 12345678` in the output is itself a defect and is reported: it means the model
# bypassed the mechanism and typed an identifier from memory or from a sentence's own text.
# The bracket may hold several refs. Measured on the first live run: the model wrote
# `[E112, E250]` and `[E352, E433, E446]` — a perfectly reasonable format the first version of this
# regex (`\[(E\d+)\]`, one ref only) did not match. Consequence was silent and bad: unmatched
# brackets passed through into the answer as raw `[E112, E250]`, and because NOTHING matched,
# `unknown_refs` came back EMPTY — the integrity report said clean while the output was broken.
# The single-ref path worked, which is exactly why unit tests built on single refs missed it.
# Lesson recorded rather than just patched: a citation mechanism must be tested on the format the
# MODEL chooses, not the one the author imagined.
_CITE_RE = re.compile(r"\[\s*(E\d+(?:\s*[,;]\s*E\d+)*)\s*\]")
_BARE_PMID_RE = re.compile(r"\(?\bPMIDs?\s*:?\s*(\d{5,})", re.I)


def resolve_citations(prose: str, tags: dict[str, dict]) -> tuple[str, list[str], list[str]]:
    """Substitute `[E7]` / `[E7, E9]` -> `(PMID …)`. Returns (text, unknown_refs, bare_pmids)."""
    unknown: list[str] = []

    def sub(m: re.Match) -> str:
        refs = re.findall(r"E\d+", m.group(1))
        pmids: list[str] = []
        for ref in refs:
            item = tags.get(ref)
            if not item:
                unknown.append(ref)
            elif item["pmid"] not in pmids:
                pmids.append(item["pmid"])
        if not pmids:
            return "[citation unresolved]"
        return f"(PMID {', '.join(pmids)})"

    text = _CITE_RE.sub(sub, prose or "")
    bare = _BARE_PMID_RE.findall(prose or "")
    return text, unknown, bare


def narrate(question: str, tool: str, rows: Any, *, client=None,
            model: str | None = None) -> tuple[str, dict]:
    """Rows -> a cited answer. The model sees ONLY these rows; it has no other channel.

    Returns (prose, report). `report` carries the citation-integrity findings: refs the model
    invented, and PMIDs it typed directly instead of using a ref.

     The guards stay server-side, and that is why a caller's key transits this host rather than
    The browser calling the model directly. `pair_evidence` builds the ref table, `resolve_citations`
    substitutes only refs it can resolve, and the caller then runs `unsupported_mentions` and
    `miscited_claims` over the result. Those checks ARE the provenance guarantee; moving the model
    call into the page would move them somewhere the user can skip."""
    cli = client or _client()
    tags: dict[str, dict] = {}
    payload = json.dumps(pair_evidence(rows, tags=tags), ensure_ascii=False)[:120_000]
    rsp = cli.chat.completions.create(
        model=model or _model(), temperature=0.1,
        messages=[{"role": "system", "content": _WRITER_SYSTEM},
                  {"role": "user", "content": f"QUESTION: {question}\n\nGRAPH QUERY: {tool}\n\n"
                                              f"ROWS (the ONLY admissible evidence):\n{payload}"}])
    raw = (rsp.choices[0].message.content or "").strip()
    text, unknown, bare = resolve_citations(raw, tags)
    return text, {"unknown_refs": unknown, "bare_pmids_typed_by_model": bare,
                  "n_evidence_refs": len(tags)}


def answer(question: str, *, executors: dict[str, Callable], resolve_entity: Callable,
           client=None, user_key: str = "") -> dict:
    """Full pipeline. `executors` maps tool name -> callable; `resolve_entity(name, label)` must
    return a REAL node name from the graph or None.

    Returns the routing decision, the resolved arguments, the raw rows and the prose — all four, so
    a caller can render the citations itself and never has to trust the prose alone.

     `user_key` is used for this call and then dropped. It is never written to disk, never logged,
    and never placed in a returned field — the client already has it, so echoing it back would add
    exposure and buy nothing. The ONE client is built here and threaded into both model calls, so
    routing and narration cannot end up on different credentials or different models.
"""
    if client is None and user_key:
        client, model = _client(user_key), _byok_model()
    else:
        model = None

    r = route(question, client=client, model=model)
    if not r.get("tool"):
        return {"ok": False, "stage": "route", "reason": r.get("reason"), "answer": None, "rows": []}

    tool = r["tool"]
    spec, resolved = TOOLS[tool], {}
    for arg, label in spec["args"].items():
        proposed = (r["args"] or {}).get(arg)
        if not proposed:
            return {"ok": False, "stage": "resolve", "tool": tool,
                    "reason": f"the question does not name a {label.lower()}", "rows": []}
        # The graph resolves the name, not the model. An unresolvable name is a refusal.
        real = resolve_entity(str(proposed), label)
        if not real:
            return {"ok": False, "stage": "resolve", "tool": tool,
                    "reason": f"'{proposed}' is not a {label} in this graph", "rows": []}
        resolved[arg] = real

    rows = executors[tool](**resolved)
    prose, cite_report = narrate(question, tool, rows, client=client, model=model)
    # Detect, do not rewrite. A non-empty list means the prose named something the evidence never
    # silently scrubbing it would destroy the only signal we have about how often it happens.
    unsupported = unsupported_mentions(prose, rows)
    miscited = miscited_claims(prose, rows)
    return {"ok": True, "tool": tool, "args": resolved, "rows": rows,
            "answer": prose,
            "unsupported_mentions": unsupported,
            "miscited_claims": miscited,
            # A NON-EMPTY `bare_pmids_typed_by_model` means the model bypassed the ref mechanism
            # and typed an identifier from memory or from a sentence's own text — the exact move
            # that produced the Fusobacterium miscitation. Surfaced, never silently accepted.
            "citation_integrity": cite_report,
            "_note": "every claim in `answer` must be traceable to `rows`; render citations from "
                     "`rows`, never from the prose. `unsupported_mentions` lists entity-shaped "
                     "tokens in the prose that appear nowhere in `rows` — non-empty means the "
                     "answer went beyond its evidence."}
