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
  {"tool": "<name>", "args": {...}}                      when a query fits
  {"tool": null, "reason": "<one short sentence>"}       when none fits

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
- 🔴 CITE BY REFERENCE, NEVER BY PMID. Each evidence object carries a `ref` like "E7". Write the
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
- 🔴 NEVER NAME AN ENTITY THAT DOES NOT APPEAR IN THE ROWS. Not as an example, not as context, not
  as "such as". If no row names a microbe, you may not name one. MEASURED FAILURE, 2026-08-09: asked
  about colorectal cancer, the writer produced "Pathogenic bacteria like Fusobacterium nucleatum are
  enriched in CRC tissue and promote tumorigenesis (PMID 33293767)". Every part of that was
  unsupported by its rows: no row named Fusobacterium, the graph served no microbe-to-outcome edges
  at that time, and PMID 33293767 is attached to an immune-system-to-CRC row whose sentence is about
  inflammasome signalling. The PMID was real, which is what made the sentence dangerous.
- 🔴 A PMID BELONGS TO ITS OWN SENTENCE AND TO NOTHING ELSE. Evidence arrives as
  `evidence: [{pmid, sentence}, ...]` — an ALREADY-PAIRED list. Cite `pmid` ONLY for a claim you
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
- 🔴 A COUNT IN THE ROWS IS A COUNT OF ROWS RETURNED, NOT OF WHAT THE GRAPH HOLDS. Rows may be
  truncated by a query limit. Never write "the graph contains N entities" from a row count. If a
  `total_available` field is present, report it as the total and say the listed ones are a sample.
- Be brief. No preamble."""


# Appended to `_WRITER_SYSTEM` only when the evidence carries `study_context` (the public worker's
# rows, `app/public_ask/translational.py`). Without tiers, the section-1 rule could only ever say
# "no human evidence", so the protected backend's rows, which carry none, get the base prompt
# unchanged. Headings are bold lines because the answer renderer (`Markdown.tsx`) has no headings.
_WRITER_TRANSLATIONAL = """TRANSLATIONAL BOUNDARIES — an evidence object may carry `experimental_condition` (a verbatim span
of its sentence), `condition_kind`, `substrate` and `study_context`. Read them for EVERY claim:
- `study_context.tier` is the system THAT SENTENCE describes: `human`, `animal_model` (mouse, rat,
  other laboratory animals), `veterinary` (livestock, companion or farmed animals), `in_vitro` (cell
  lines, culture media, food or laboratory processes) or `unspecified`. `basis` says whether it was
  read from the sentence or only from the paper's title; `cue` is the word that set it. A row's
  `model_systems` is the union over EVERY paper behind the whole relationship, not the system of
  the quoted sentence: never call a sentence human evidence because `model_systems` lists Human.
- Never state an animal, veterinary or in-vitro finding as an effect in people. Name the system in
  the same sentence as the claim ("in mice [E3]", "in dairy cows [E5]", "in cultured cells [E8]").
- `veterinary` findings are livestock-specific. Rumen processes (rumen acidosis from high-
  concentrate feeding, ruminal pH) belong to an organ people do not have. Never present them as a
  risk, side effect or harm of a probiotic for a person; report them only as a livestock-specific
  caveat.
- `lab_synthesis: true` marks a laboratory production method (e.g. nanoparticle biosynthesis by a
  strain). It is not something the microbe does in a person who takes it, and a cell-culture
  toxicity result is not a treatment effect.
- SUBSTRATE DEPENDENCY. When `substrate`, `substrates_named` or `experimental_condition` names a
  fermentable substrate or co-administered agent (prebiotics, inulin, human milk oligosaccharides,
  oligosaccharides, resistant starch, fibre, a second strain), state the effect as conditional on
  it, naming the substrate in the sentence's OWN words ("in the presence of prebiotics [E4]" when
  the sentence says prebiotics). Never substitute a more specific substrate the sentence does not
  name, and never present the effect as unconditional. If the sentence's system is a culture
  medium or cell culture, say so in the same clause.
- ANATOMICAL SITE. `study_context.sites` names where the sentence's effect occurs. Keep sites
  separate (vaginal pH and bacterial vaginosis are not gut barrier effects); never move an effect
  from one site to another.
- The tier is read from words in the text, not from the study design. When it is `unspecified`,
  say the study system is not stated rather than assuming people.

ANSWER FORMAT. When the question asks whether, or under what conditions, something is good for
people, the human body, a patient or the asker (or asks about a product to take), use exactly
these three headings, each on its own line in bold, in this order, and write "No such evidence in
these rows." under any heading the rows cannot fill:
**1. Human Clinical Evidence & Direct Benefits**
   Only evidence whose tier is `human`.
**2. Mechanistic & Preclinical Evidence**
   `animal_model`, `in_vitro` and `unspecified` evidence, each with its system named and each
   required substrate or diet condition stated.
**3. Contextual Caveats & Non-Human Boundary Warnings**
   `veterinary` findings, laboratory synthesis, disease-induced or model-specific conditions, and
   effects confined to one anatomical site.
For any other question, no headings are required, but every rule above still applies."""


# Appended only when the public worker attached reference anchors (`app/public_ask/tools.py`
# `reference_anchors`), and only with the section of each source that has anchors, so a source with
# no records is never mentioned. Anchors are dataset records, not sentences: the separate `[D#]`
# class keeps them out of the sentence-cited answer, and `reference_separation` checks that it did.
REFERENCE_HEADINGS = {"food": "■ Dietary & Food Substrates (FooDB Reference)",
                      "drug": "■ Approved Drug & Target Context (DrugCentral Reference)"}
_WRITER_REFERENCE = """REFERENCE ANCHORS — after the rows, the message carries a REFERENCE ANCHORS block. Each anchor is
a dataset record, not a literature sentence, and carries a `ref` like "D3".
- Write the main answer from the ROWS under every rule above, citing only `[E#]` refs. Never cite a
  `[D#]` ref in the main answer, and never use an anchor to support a mechanism, an association or
  an effect on any disease or outcome.
- The main answer reports what the ROWS say about the queried entity (its ligands, producers,
  substrates or associations) even though the question is about foods or drugs; write "No such
  evidence in these rows." only under a heading that no row fits. Never connect a row to a drug or
  a food record.
- After the main answer (after section 3 when the three headings are used), add the section(s)
  below in this order, each heading on its own line in bold, exactly as written. Cite every
  statement in them with the anchor's `[D#]` ref, never with an `[E#]` ref. Add no other section.
{sections}"""
_WRITER_REFERENCE_SECTIONS = {
    "food": """**{heading}**
   Open with one sentence saying these records list where the compound itself is reported, not
   intake amounts and not fermentation substrates. Then, for each food anchor: the metabolite and the
   organisms HMDB reports the compound in (plants, animals, microbes), exactly as listed; the `[D#]`
   citation supplies the FooDB identifier, so never type an identifier. Never call them amounts,
   servings, intake or exposure, and never call a listed food a substrate that gut microbes ferment
   into the compound. If the question asks for substrates, say these records do not cover them.""",
    "drug": """**{heading}**
   For each drug anchor: the drug, the target it acts on, the action type, the approving agencies and
   `us_marketing_status`. Write "discontinued in the US" when the status says discontinued;
   `not_found_in_orange_book` means the US status is unknown, not that the drug is unavailable. When
   `endogenous_metabolite_node` is set, say the compound also occurs as an endogenous metabolite, so
   its activity at the target is also the body's own, and its approval may be for another use. Only
   when a record carries `list_partial_total_drugs_for_target` is the list partial: then say so and
   give that total. Never type an identifier. These records list drugs by TARGET only: if the question asks
   for drugs for a disease or outcome, say so, and never say a drug treats, prevents or helps any
   disease or outcome, never link it to an outcome in the rows, and never recommend or dose it.""",
}


def writer_reference_prompt(kinds) -> str:
    """The reference-anchor instructions for exactly the source kinds that have anchors."""
    return _WRITER_REFERENCE.format(sections="\n".join(
        _WRITER_REFERENCE_SECTIONS[kind].format(heading=REFERENCE_HEADINGS[kind])
        for kind in ("food", "drug") if kind in kinds))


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
    # the writer prompt's own section labels, echoed as headings ("*Anatomical site* warnings")
    "anatomical", "substrate", "translational", "contextual", "mechanistic", "veterinary", "targets",
})
# Citation refs (E12, D3) are our own markup, not biology.
_REF_TOKEN_RE = re.compile(r"^[ED]\d+$")
# The three canonical citation tokens of a final answer: a sentence receipt `(PMID n)`, and the two
# dataset-record classes `[FooDB: FDB…]` and `[DrugCentral: n]`. A record id is shaped like an
# entity symbol (`FDB031031`), so every guard below removes the tokens before reading entities, and
# each class is checked only against its own pool (sentences for PMIDs, records for the others).
# One whitespace-accepting quantifier per run. `\(PMIDs?\s*[0-9,\s]+\)` (two adjacent ones)
# backtracks quadratically on `(PMID` followed by a long run of spaces: 7.7 s on 50,000 characters,
# measured by the independent review of this change. These forms match the same
# strings in linear time and are pinned by `test_citation_guards_are_linear_on_adversarial_output`.
_PMID_GROUP_RE = re.compile(r"\(PMIDs?[0-9,\s]+\)")
_PMID_CHAIN_RE = re.compile(r"(?:\(PMIDs?[0-9,\s]+\)\s*)+")
_REFERENCE_TOKEN_RE = re.compile(r"\[(FooDB|DrugCentral):\s*([A-Za-z0-9]{1,16})\]")
_RECORD_CHAIN_RE = re.compile(r"(?:\[(?:FooDB|DrugCentral):\s*[A-Za-z0-9]{1,16}\]\s*)+")
_ANY_CITATION_RE = re.compile(r"\(PMIDs?[0-9,\s]+\)|\[(?:FooDB|DrugCentral):\s*[A-Za-z0-9]{1,16}\]")


def _cited_clauses(answer: str, chain_re: re.Pattern):
    """(clause, chain) for each citation chain: the text before the chain, back to the previous chain
    of the same class, the last `.`, `;` or line break, and at most 400 characters. Found by slicing,
    not by a lazy prefix pattern, so the cost is linear in the answer length."""
    previous = 0
    for m in chain_re.finditer(answer):
        window = answer[max(previous, m.start() - 400):m.start()]
        cut = max(window.rfind("."), window.rfind(";"), window.rfind("\n"))
        yield window[cut + 1:], m.group(0)
        previous = m.end()


def _without_citations(text: str | None) -> str:
    return _ANY_CITATION_RE.sub(" ", text or "")


def _anchor_records(anchors: Any) -> list[dict]:
    if not isinstance(anchors, dict):
        return []
    return [record for kind in ("food", "drug") for record in anchors.get(kind) or [] if isinstance(record, dict)]


def reference_token(record: dict) -> tuple[str, str]:
    """(source, id) of the citation token one anchor record is cited by."""
    if record.get("kind") == "food":
        return "FooDB", str(record["foodb_compound"])
    return "DrugCentral", str(record["drugcentral_struct_id"])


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


def miscited_claims(answer: str | None, rows: Any, anchors: Any = None) -> list[dict]:
    """Clauses whose cited PMID's own sentence (or cited dataset record) does NOT contain the entity
    the clause names.

    A `(PMID …)` chain governs the clause before it with record tokens removed, so a record token
    never shortens a PMID's claim: in "Obeticholic acid [DrugCentral: 5155] reduces colitis (PMID n)"
    the drug is checked against PMID n's sentence. A record chain governs the clause before it with
    PMID groups removed and is checked against its records alone. Record ids are never read as
    entities.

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
    out: list[dict] = _miscited_references(answer, anchors)
    if not pmid_sents:
        return out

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
    # A record token inside the clause is removed, never treated as a boundary: in "Obeticholic acid
    # [DrugCentral: 5155] reduces colitis (PMID n)" the PMID still carries the whole claim.
    for raw_clause, chain in _cited_clauses(answer, _PMID_CHAIN_RE):
        clause, pmids = _RECORD_CHAIN_RE.sub(" ", raw_clause), re.findall(r"\d{5,}", chain)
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


def _miscited_references(answer: str, anchors: Any) -> list[dict]:
    """The record-token half of `miscited_claims`: an entity beside `[FooDB: …]`/`[DrugCentral: …]`
    that the cited record does not contain."""
    records: dict[tuple[str, str], list[str]] = {}
    for record in _anchor_records(anchors):
        records.setdefault(reference_token(record), []).append(json.dumps(record, ensure_ascii=False).lower())
    out = []
    for raw_clause, chain in _cited_clauses(answer or "", _RECORD_CHAIN_RE):
        clause = _PMID_GROUP_RE.sub(" ", raw_clause)
        cited_tokens = [(source, ident) for source, ident in _REFERENCE_TOKEN_RE.findall(chain)]
        cited = " ".join(text for token in cited_tokens for text in records.get(token, []))
        if not cited:
            continue   # an unknown record id is `check_citations`' finding, not a miscitation
        for tok in set(_MENTION_RE.findall(clause)):
            if _is_checkable_entity(tok) and not _entity_in(tok, cited):
                out.append({"claim": clause.strip()[:160],
                            "cited_references": [f"{source}:{ident}" for source, ident in cited_tokens],
                            "entity_absent_from_cited_record": tok})
    return out


def unsupported_mentions(answer: str | None, rows: Any, anchors: Any = None) -> list[str]:
    """Entity-shaped tokens in the prose that appear NOWHERE in the rows (names or sentences) or in
    the attached reference records.

    A token found inside a row's evidence sentence is NOT flagged: quoting what the cited sentence
    itself says is exactly the behaviour we want. Only tokens with no occurrence anywhere in the
    serialized evidence are reported. Citation tokens are removed first: a record id such as
    `FDB031031` is shaped like an entity symbol and is checked by `check_citations` instead.

    The main answer is checked against the rows ONLY and the reference sections against the
    records only. A food record lists up to ~130 organisms HMDB reports a compound in, so one shared
    haystack would let an uncited microbe in the graph answer pass because a record names it."""
    answer = answer or ""
    heading = _REFERENCE_HEADING_RE.search(answer)
    parts = ((answer[:heading.start()], rows), (answer[heading.start():], _anchor_records(anchors))) if heading \
        else ((answer, rows),)
    bad = set()
    for text, pool in parts:
        hay = json.dumps(pool, ensure_ascii=False).lower()
        bad |= {m.group(1) for m in _MENTION_RE.finditer(_without_citations(text))
                if _is_checkable_entity(m.group(1)) and not _entity_in(m.group(1), hay)}
    return sorted(bad)


def check_citations(answer: str | None, rows: Any, anchors: Any = None) -> dict:
    """Every canonical citation token in the final answer, checked against its own pool.

    `(PMID n)` must name a PMID the rows carry; `[FooDB: id]` and `[DrugCentral: id]` must name a
    record attached to this answer. A record token never satisfies a PMID and a PMID never satisfies
    a record token. Non-empty `unknown` lists mean the answer cites something it was not given."""
    pmids: set[str] = set()

    def walk(o: Any) -> None:
        if isinstance(o, list):
            for x in o:
                walk(x)
        elif isinstance(o, dict):
            for pk, _sk in _EV_KEYS:
                if isinstance(o.get(pk), list):
                    pmids.update(str(p) for p in o[pk])
            for v in o.values():
                walk(v)

    walk(rows)
    supplied = {"FooDB": set(), "DrugCentral": set()}
    for record in _anchor_records(anchors):
        source, ident = reference_token(record)
        supplied[source].add(ident)
    cited_pmids = [p for group in _PMID_GROUP_RE.findall(answer or "") for p in re.findall(r"\d{5,}", group)]
    cited_refs = _REFERENCE_TOKEN_RE.findall(answer or "")
    report = {"pmid": {"cited": sorted(set(cited_pmids)), "unknown": sorted(set(cited_pmids) - pmids)}}
    for source, key in (("FooDB", "foodb"), ("DrugCentral", "drugcentral")):
        cited = {ident for kind, ident in cited_refs if kind == source}
        report[key] = {"cited": sorted(cited), "unknown": sorted(cited - supplied[source])}
    report["ok"] = not any(report[key]["unknown"] for key in ("pmid", "foodb", "drugcentral"))
    return report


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
                "artifacts/audit/ask_backend_reachability.json for what this account can reach.")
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


def route(question: str, *, client=None, model: str | None = None, tools: dict | None = None) -> dict:
    """Question -> {"tool", "args"} or {"tool": None, "reason"}. Pure routing; no biology.

    `model` travels WITH `client` because the two are one decision — a caller-supplied Gemini key
    and a Bedrock model id is the mismatch `_client` already refuses server-side, and splitting them
    across two defaults is how that guard gets bypassed.
"""
    # `tools` lets a caller offer only the queries it can run (the public worker); default: all.
    catalog = TOOLS if tools is None else tools
    cat = {k: {"description": v["desc"], "arguments": list(v["args"])} for k, v in catalog.items()}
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
    if out.get("tool") not in catalog:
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
# Per-sentence context aligned with `pmids` (the public worker's rows, `app/public_ask/tools.py`):
# experimental condition, condition kind, substrate and translational label. Folded into the
# sentence's own evidence object for the same reason the PMID is: a condition handed over as a
# loose parallel array can be read against the wrong sentence. When it is folded, the loose
# `conditions` array it supersedes is dropped from the payload. Only this explicitly aligned key
# is folded; the protected `_hop` emits a DEDUPLICATED `conditions` set that is not index-aligned.
_EV_CONTEXT_KEY = "sentence_context"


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
            context = obj.get(_EV_CONTEXT_KEY) if pk == "pmids" else None
            if not (isinstance(context, list) and len(context) == len(s) == len(p)):
                out.pop(_EV_CONTEXT_KEY, None)   # misaligned: never sent as a loose parallel array
                context = None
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
                if context is not None and isinstance(context[i], dict):
                    item.update(context[i])
                    if tags is not None:
                        tags[item["ref"]]["tier"] = (context[i].get("study_context") or {}).get("tier")
                ev.append(item)
            out[name] = ev
            if context is not None:
                out.pop(_EV_CONTEXT_KEY, None)
                out.pop("conditions", None)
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
_CITE_RE = re.compile(r"\[\s*([ED]\d+(?:\s*[,;]\s*[ED]\d+)*)\s*\]")
_CHAIN_GROUPS_RE = re.compile(r"\(PMIDs?[0-9,\s]+\)(?:[ \t]*\(PMIDs?[0-9,\s]+\))+")
_BARE_PMID_RE = re.compile(r"\(?\bPMIDs?[\s:]*(\d{5,})", re.I)   # one quantifier: was 44.6 s at 50K spaces


def pair_anchors(anchors: Any) -> tuple[list[dict], dict[str, dict]]:
    """Reference-anchor records -> (records the model sees, each with a `ref` like D3; ref table).

    The record id is withheld from the model for the same reason the PMID is: `resolve_citations`
    writes the `[FooDB: …]` / `[DrugCentral: …]` token from the record the ref names."""
    shown, table = [], {}
    for record in _anchor_records(anchors):
        ref = f"D{len(table) + 1}"
        table[ref] = {"ref": ref, "token": reference_token(record), "kind": record.get("kind")}
        shown.append({"ref": ref, **_model_view(record)})
    return shown, table


def _model_view(record: dict) -> dict:
    """What the narrator sees of a record: no identifier it could type (FooDB, DrugCentral, HMDB
    accession, CURIE) and no assay value it could read as a clinical effect."""
    view = {k: v for k, v in record.items() if k not in {"foodb_compound", "drugcentral_struct_id", "grounding", "hmdb"}}
    if record.get("kind") == "food":
        view["hmdb_name"] = str(record.get("hmdb") or "").split(" ", 1)[-1]
    if record.get("kind") == "drug":
        view["actions"] = [{k: row.get(k) for k in ("action_type", "source", "moa")} for row in record.get("actions") or []]
    return view


def resolve_citations(prose: str, tags: dict[str, dict],
                      anchor_tags: dict[str, dict] | None = None) -> tuple[str, list[str], list[str]]:
    """Substitute `[E7]` / `[E7, E9]` -> `(PMID …)` and `[D3]` -> `[FooDB: …]` / `[DrugCentral: …]`.
    A bracket mixing both classes yields both, PMIDs first. Returns (text, unknown_refs, bare_pmids)."""
    unknown: list[str] = []
    anchor_tags = anchor_tags or {}

    def sub(m: re.Match) -> str:
        refs = re.findall(r"[ED]\d+", m.group(1))
        pmids: list[str] = []
        records: list[str] = []
        for ref in refs:
            item = (tags if ref[0] == "E" else anchor_tags).get(ref)
            if not item:
                unknown.append(ref)
            elif ref[0] == "E" and item["pmid"] not in pmids:
                pmids.append(item["pmid"])
            elif ref[0] == "D":
                token = "[{}: {}]".format(*item["token"])
                if token not in records:
                    records.append(token)
        if not pmids and not records:
            return "[citation unresolved]"
        return " ".join(([f"(PMID {', '.join(pmids)})"] if pmids else []) + records)

    text = _CITE_RE.sub(sub, prose or "")
    # `[E1][E2]` naming two sentences of one paper rendered as "(PMID n)(PMID n)" (live, 2026-10-13).
    text = _CHAIN_GROUPS_RE.sub(lambda m: "".join(dict.fromkeys(_PMID_GROUP_RE.findall(m.group(0)))), text)
    bare = _BARE_PMID_RE.findall(prose or "")
    return text, unknown, bare


_REFERENCE_HEADING_RE = re.compile(r"^[ \t#*_■]*(Dietary & Food Substrates \(FooDB Reference\)"
                                   r"|Approved Drug & Target Context \(DrugCentral Reference\))[ \t*_:]*$", re.I | re.M)


# Claims the records cannot support, asserted inside a reference section. A detector with a short
# enumerated cue list; a sentence carrying a negation ("these records do not list fermentation
# substrates") is the instructed scope statement and is not flagged.
_EFFICACY_RE = re.compile(r"\b(?:treats|treated|treating|treatment (?:of|for)|prevents|prevented|preventing"
                          r"|cures|cured|effective (?:for|against|in)|indicated (?:for|in)|used (?:to treat|in|for)"
                          r"|alleviat\w+|ameliorat\w+|improves|improved|helps|helped|benefits?|therapy for"
                          r"|reduces (?:the )?(?:risk|severity|symptoms))\b", re.I)
_SUBSTRATE_RE = re.compile(r"\b(?:ferment(?:s|ed|ing|ation)?|substrates? (?:for|of)|converted (?:in)?to"
                           r"|precursors? (?:for|of)|produced from|made from)\b", re.I)
# A negation exempts a cue only when it precedes the cue within a few words ("do not list fermentation
# substrates"), never when it sits elsewhere in the sentence ("treats colitis and is not marketed").
_NEGATION_RE = re.compile(r"\b(?:not|no|never|nor|cannot|without)\b|n't\b", re.I)


def _asserted(cue: re.Pattern, sentence: str) -> bool:
    return any(not _NEGATION_RE.search(sentence[max(0, m.start() - 30):m.start()]) for m in cue.finditer(sentence))


def _main_answer(text: str) -> str:
    """Text before the first reference heading (the same boundary `reference_separation` uses)."""
    heading = _REFERENCE_HEADING_RE.search(text or "")
    return (text or "")[:heading.start()] if heading else (text or "")


def reference_separation(text: str | None, anchors: Any = None) -> list[dict]:
    """Structural check that record citations and sentence receipts stay apart in the final text.

    Everything before the first reference heading is the main answer. Findings:
    `reference_token_in_main_answer`, `sentence_citation_in_reference_section`,
    `token_under_wrong_heading`, `section_without_anchors` (a heading for a source with no records),
    `missing_reference_section` (records supplied, heading absent),
    `main_heading_after_reference_section`, and claims the records cannot support:
    `efficacy_claim_in_drug_section`, `substrate_claim_in_food_section`. A detector, not a filter:
    the prose is left as written."""
    text = text or ""
    kinds = {kind for kind in ("food", "drug") if isinstance(anchors, dict) and anchors.get(kind)}
    marks = list(_REFERENCE_HEADING_RE.finditer(text))
    out = []
    main = text[:marks[0].start()] if marks else text
    for source, ident in _REFERENCE_TOKEN_RE.findall(main):
        out.append({"finding": "reference_token_in_main_answer", "token": f"{source}:{ident}"})
    seen = set()
    for n, mark in enumerate(marks):
        kind = "food" if "foodb" in mark.group(1).lower() else "drug"
        seen.add(kind)
        body = text[mark.end():marks[n + 1].start() if n + 1 < len(marks) else len(text)]
        if kind not in kinds:
            out.append({"finding": "section_without_anchors", "section": kind})
        for group in _PMID_GROUP_RE.findall(body):
            out.append({"finding": "sentence_citation_in_reference_section", "section": kind, "citation": group})
        for source, ident in _REFERENCE_TOKEN_RE.findall(body):
            if (source == "FooDB") != (kind == "food"):
                out.append({"finding": "token_under_wrong_heading", "section": kind, "token": f"{source}:{ident}"})
        if _SECTION_RE.search(body):
            out.append({"finding": "main_heading_after_reference_section", "section": kind})
        cue, finding = (_EFFICACY_RE, "efficacy_claim_in_drug_section") if kind == "drug" \
            else (_SUBSTRATE_RE, "substrate_claim_in_food_section")
        for sentence in re.split(r"[.;\n]", body):
            if not _SECTION_RE.search(sentence) and _asserted(cue, sentence):   # a heading is not a claim
                out.append({"finding": finding, "section": kind, "sentence": sentence.strip()[:160]})
    for kind in sorted(kinds - seen):
        out.append({"finding": "missing_reference_section", "section": kind})
    return out


# ── STRUCTURAL GUARD: a citation under the wrong translational heading ─────────────────────────
# The three-heading format is an instruction, and instructions are advisory (see the Fusobacterium
# note above). This is the executable half: for each ref cited under a heading, compare the heading
# with the tier of the sentence that ref names. A detector, not a filter: misplacements are
# reported in `citation_integrity`, the prose is left as the model wrote it.
# The prefix is ONE character class: two adjacent quantifiers that both accept whitespace backtrack
# quadratically on a long whitespace line, and this runs on model output a question can steer
# (measured 11.9 s on 8,000 spaces, holding the GIL; independent review 2026-10-13).
_SECTION_RE = re.compile(
    r"^[ \t#*_]*(?:[123][.)][ \t]*)?(?:(Human Clinical Evidence)|(Mechanistic (?:&|and) Preclinical Evidence)"
    r"|(Contextual Caveats))[^\n\[]*$", re.I | re.M)
# Tiers each section may cite. The guarded direction is extrapolation toward people: non-human
# evidence in section 1, livestock evidence anywhere but the caveats. Human evidence cited lower is
# not an extrapolation, and `unspecified` may support a mechanism or a caveat.
_SECTION_TIERS = {"1": {"human"}, "2": {"human", "animal_model", "in_vitro", "unspecified"},
                  "3": {"veterinary", "in_vitro", "animal_model", "unspecified", "human"}}


def translational_misplacements(prose: str, tags: dict[str, dict]) -> list[dict]:
    """Refs cited under a heading their sentence's tier does not belong to. A heading is a whole
    line naming the section's title (numbered or not, bold or `#`, no citation on it), so a list
    item that merely starts with "1. Human clinical ..." is not one. Only refs that carry a tier
    are checked; a reply without the headings yields nothing."""
    marks = list(_SECTION_RE.finditer(prose or ""))
    out = []
    for n, mark in enumerate(marks):
        end = marks[n + 1].start() if n + 1 < len(marks) else len(prose)
        reference = _REFERENCE_HEADING_RE.search(prose, mark.end(), end)   # a reference section ends it
        end = reference.start() if reference else end
        section = next(str(i) for i in (1, 2, 3) if mark.group(i))
        for group in _CITE_RE.finditer(prose[mark.end():end]):
            for ref in re.findall(r"E\d+", group.group(1)):
                tier = (tags.get(ref) or {}).get("tier")
                if tier and tier not in _SECTION_TIERS[section]:
                    out.append({"section": int(section), "ref": ref, "pmid": tags[ref]["pmid"], "tier": tier})
    return out


def narrate(question: str, tool: str, rows: Any, *, client=None,
            model: str | None = None, anchors: Any = None) -> tuple[str, dict]:
    """Rows -> a cited answer. The model sees ONLY these rows (and, from the public worker, the
    reference-anchor records); it has no other channel.

    Returns (prose, report). `report` carries the citation-integrity findings: refs the model
    invented, PMIDs and record ids it typed directly instead of using a ref, and the structural
    separation of record citations from sentence receipts (`reference_separation`).

     The guards stay server-side, and that is why a caller's key transits this host rather than
    The browser calling the model directly. `pair_evidence` builds the ref table, `resolve_citations`
    substitutes only refs it can resolve, and the caller then runs `unsupported_mentions` and
    `miscited_claims` over the result. Those checks ARE the provenance guarantee; moving the model
    call into the page would move them somewhere the user can skip."""
    cli = client or _client()
    tags: dict[str, dict] = {}
    payload = json.dumps(pair_evidence(rows, tags=tags), ensure_ascii=False)[:120_000]
    shown, anchor_tags = pair_anchors(anchors)
    system = _WRITER_SYSTEM
    if any(item.get("tier") for item in tags.values()):
        system += "\n\n" + _WRITER_TRANSLATIONAL
    user = f"QUESTION: {question}\n\nGRAPH QUERY: {tool}\n\nROWS (the ONLY admissible evidence):\n{payload}"
    if shown:
        system += "\n\n" + writer_reference_prompt({item["kind"] for item in anchor_tags.values()})
        # In the user turn, because the system-prompt rule alone did not move the live narrator: it
        # wrote "No such evidence in these rows." under every heading over 120 quotable AhR sentences.
        user = ("TASK: answer in two parts. PART 1, the main answer: what the ROWS say about the queried "
                "entity (what engages or activates it, what it produces or affects, what it is associated "
                "with), cited with [E#]; the rows are graph evidence about that entity, not about drugs or "
                "foods. PART 2: the reference section(s), cited with [D#].\n\n" + user)
        user += ("\n\nREFERENCE ANCHORS (dataset records, not literature; cite as [D#] only in the "
                 f"reference sections):\n{json.dumps(shown, ensure_ascii=False)[:30_000]}")
    rsp = cli.chat.completions.create(
        model=model or _model(), temperature=0.1,
        messages=[{"role": "system", "content": system}, {"role": "user", "content": user}])
    raw = (rsp.choices[0].message.content or "").strip()
    text, unknown, bare = resolve_citations(raw, tags, anchor_tags)
    return text, {"unknown_refs": unknown, "bare_pmids_typed_by_model": bare,
                  "n_evidence_refs": len(tags),
                  "translational_misplacements": translational_misplacements(raw, tags),
                  "n_reference_refs": len(anchor_tags),
                  "reference_ids_typed_by_model": [f"{s}:{i}" for s, i in _REFERENCE_TOKEN_RE.findall(raw)],
                  "reference_separation": (reference_separation(text, anchors) if anchor_tags or
                                           _REFERENCE_HEADING_RE.search(text) else [])
                  + ([{"finding": "main_answer_cites_no_row"}] if anchor_tags and tags
                     and not re.search(r"\[\s*E\d+", _main_answer(raw)) else [])}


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
