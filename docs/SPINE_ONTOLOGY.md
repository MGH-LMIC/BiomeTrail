# Spine Ontology — Metabolite–Receptor Spine

The schema contract for the evidence graph metabolite–receptor knowledge graph.
Executable form: `src/spine_ontology.py` (node/edge enums, edge grammar,
provenance validation). Tests: `tests/test_spine_ontology.py`.

## Node classes & grounding

| Class | Meaning | Grounding (primary first) | Examples |
| **Microbe** | producing / converting taxon | NCBITaxon · UMLS (T007/T194/T204) | *F. prausnitzii*, *Roseburia* |
| **Metabolite** | microbial product / host ligand | ChEBI · HMDB · PubChem | butyrate, propionate, TMAO, kynurenine |
| **Receptor** | host sensor / interface | UniProt · IUPHAR-GtoPdb · HGNC | FFAR2 (GPR43), ffar3, fxr, tgr5, ahR |
| **Pathway** | downstream process | GO · Reactome | GLP-1 secretion, Treg differentiation |
| **Outcome** | disease / phenotype | MONDO · DOID | MASLD, type 2 diabetes, obesity |
| **Drug** | xenobiotic / therapeutic (pharmaco lane,/32) | ChEBI · DrugBank · RxNorm | metformin, vancomycin, digoxin |
| **Enzyme** | microbial / host catalyst (protein-role split, | EC · KEGG_KO · UniProt · BRENDA | β-glucuronidase, BSH, CutC, FMO3 |
| **Transporter** | membrane carrier (≠ signaling receptor) | TCDB · UniProt · HGNC | MCT1 (SLC16A1), ASBT |
| **TranscriptionFactor** |  **FACET ONLY — heads NO admissible triple.** Carried as a Neo4j multi-label on Receptor nodes. The four TF lane triples were removed: 1,379 of 1,441 mirror TF accessions are TF-only and **0 of them fire**; all 56 that fire are dual-labelled Receptors. | UniProt · GtoPdb · JASPAR | PPARγ, FXR, AhR (NR facet) |
| **Host** | the human host organism — co-metabolism (2026-06-23 P2) | NCBITaxon · UMLS | *Homo sapiens* (NCBITaxon:9606) |
| **Cytokine** | immune mediator / signaling ligand — a source node AND a receptor ligand | UniProt · IUPHAR-GtoPdb · HGNC | IL-10 (P22301), tnf, il-6, ifn-γ, CXCL8, CCL2 |
| **Complex** | macromolecular assembly (2026-08-06, EXTERNAL-EXPERT evidence).  Admits ONLY the `GO:0032991` *protein-containing complex* subtree — GO cellular_component also holds cellular LOCATIONS (`membrane`, `cytosol`, `extracellular region`) and admitting all of CC reproduced the Pathway umbrella defect one class over (`'membrane' → 'healthy'`). A descendant threshold is REFUTED: `GO:0005576` *extracellular region* has 0 descendants, exactly like `GO:0072559` *NLRP3 inflammasome complex*. | GO (cellular_component, complex subtree) · ComplexPortal *(declared, 0 rows in the mirror)* | NLRP3/NLRP6/AIM2 inflammasome, immunoglobulin complex, pore complex |

> **TGF-β is NOT in the Cytokine lane.** The HGNC cytokine-ligand ingest **deferred** the TGF-β
> example row previously listed "TGF-β" here — removed. A mirror spot-check found `tgf-b`/`tgf-beta`/`tgf-β` had
> been grounded as **Metabolite → HMDB:HMDB0258952** (a cross-class mis-type from the bulk HMDB dump — TGF-β is a
> protein, never a metabolite); those 3 rows were **DENIED in mirror_v19** (`scripts/build_mirror_v19.py`,
> 2026-07-16, triple-keyed). KEPT (recall-safe): `bmp`→CHEBI:60815 (bis(monoacylglycero)phosphate lipid) + all
> tgf/bmp/gdf chemical inhibitors/antagonists (CHEBI); a full audit found no BMP/GDF **protein** surface mis-bound
> to Metabolite (only the 3 tgf rows). The host-side rows (`tgf-beta receptor`→Receptor/Enzyme, TGF-β
> diseases→Outcome via MONDO) are correct and stay.

### Grounding hierarchy — how each NodeClass resolves a colloquial phrase

Grounding is **surface → CURIE only** (an identity map). The one recurring hierarchy problem — a colloquial
surface the literature writes must resolve to the right ontology node — is solved differently per class, each
exploiting the relation its source ontology already encodes:

| NodeClass | Ontology structure exploited | Mechanism |
| **Microbe** | NCBITaxon **lineage tree** | Used as a **class filter** (keep only microbial-lineage taxa) + legacy-binomial surface aliases (NCBI reclassified *Bacteroides* → *Phocaeicola*, so the name the literature still writes is added as an alias). Not surface rollup — every taxon grounds to its own taxid. |
| **Metabolite** | ChEBI **conjugate acid↔base relation** | An **identity fold** (`parse_chebi_conjugate_relations`): each acid form folds onto its physiological base anion (butyric acid CHEBI:30772 → butyrate CHEBI:17968), applied at ground-time via the `canonical` table. Unifies identity without a surface add. |
| **Pathway** | GO **Biological-Process** terms + Reactome **parent-child** hierarchy | **GO already covers most colloquial phrasings** (`nf-κb signaling`→GO:0007249, `IL-10 production`→GO:0032613, `Th17 differentiation`→GO:0072539) — the BP branch is written in the vocabulary papers actually use. Reactome's parent-child hierarchy (`ReactomePathwaysRelation.txt`) fills the **few GO lacks** by mapping a colloquial surface to a **general parent** so the specific triggers stay its children (`glp-1 secretion`→R-HSA-381771). Canonical priority on a surface collision: **GO > Reactome > WikiPathways**. |
| **Receptor / Enzyme** | the **grounded id itself** | Subtype (GPCR/nuclear/PRR for a receptor; kinase EC 2.7.- vs phosphatase EC 3.1.3.- for an enzyme) is **read from the CURIE**, never a new node type — surfacing it in the app is a UX concern, not a schema one. |

**The pattern:** ground the surface the LITERATURE writes to the ontology node that carries the right identity,
using each ontology's own relational structure — a **tree** (NCBITaxon) for lineage-gating, an **equivalence
relation** (ChEBI conjugate) for identity-folding, a **process hierarchy** (GO/Reactome) for colloquial→general
rollup. (Measured 2026-07-16: 34/41 colloquial Pathway lexicon surfaces were already grounded, overwhelmingly via
GO-BP; Reactome hierarchy added 4 GO-gaps; 7 residual, of which 3 are diseases that belong in the Outcome lane.)

**Descriptions are NEVER ingested — confirmed the right call.** The mirror is a surface→CURIE
identity map; ingesting a node's text DESCRIPTION (Reactome/GO blurbs) would (a) **bloat** the mirror, (b) **blur
provenance** — our only evidence text is the extracted PMID sentence, and a DB blurb is a second, non-provenanced
text source that must never be mistaken for evidence or leak into surface matching, and (c) exceed the grounding
contract (identity resolution, not content). If a description is ever wanted (e.g. app display), it is a **runtime
crosswalk to the source API keyed by the CURIE**, never stored in the mirror.

## Edge grammar (allowed triples)

Only these `(src)-[type]->(dst)` triples are admissible; anything else is an
ontology-type error rejected by `validate_edge`.

This table is the prose mirror of `ALLOWED_EDGES` in `src/spine_ontology.py` — keep them
identical. **The code is authoritative.** `tests/test_spine_ontology.py::test_doc_table_matches_allowed_edges`
now parses THIS TABLE and fails the build if it drifts from `ALLOWED_EDGES` in either direction.

> **Parsing contract** (the drift test depends on it): each row is `| src | EDGE | dst | evidence |`.
> A ` / ` in the src, edge, or target cell expands to the **cartesian product** of that row. Edge names
> must be UPPER_SNAKE and **written in full** — the old `POSITIVELY_` / `NEGATIVELY_ASSOCIATED_WITH`
> shorthand is gone, because a table that a human can read but a test cannot is how this table silently
> drifted 5 triples behind the code (see below). Rows whose src cell is a bold section header are ignored.

**SYNCED 2026-07-14.** The table had drifted **5 triples** behind `ALLOWED_EDGES` (35 vs 40) — and the
drift was under-reported: the handoff recorded only the 3 `Receptor→Outcome` rows and had missed both
`Metabolite→Enzyme` rows entirely. Code unchanged; the doc was wrong. Now **45/45** (46 → 42 when the four TranscriptionFactor lane triples were removed 2026-08-05; 42 → 45 when the three `Complex→Outcome` triples were added 2026-08-06) (Cytokine lane +8, then −2 for the `INHIBITS`→Receptor pharmacology fix — 2026-07-15; the 2026-07-15 `INDUCES` split MOVED one triple, Receptor→Cytokine `PRODUCES`→`INDUCES`, so the count is unchanged), guarded by a test.

| Source | Edge | Target | Evidence |
| Microbe | `PRODUCES` / `CONVERTS` | Metabolite | text |
| Metabolite | `CONVERTED_TO` | Metabolite | text (substrate→product; carries the substrate that `CONVERTS`/`CATALYZES` drop — e.g. primary→secondary bile acid). Admissible-only |
| Metabolite | `ACTIVATES` / `BINDS` / `ANTAGONIZES` | Receptor | text — agonist=`ACTIVATES`, antagonist=`ANTAGONIZES`; a receptor is **antagonized, NOT inhibited** (`INHIBITS` is enzyme/growth only — 2026-07-15 pharmacology fix, `INHIBITS`→Receptor dropped) |
| Receptor | `TRIGGERS` / `MODULATES` | Pathway | text |
| Pathway / Metabolite / Microbe / Receptor | `ASSOCIATED_WITH` | Outcome | text |
| Microbe / Metabolite / Receptor | `POSITIVELY_ASSOCIATED_WITH` / `NEGATIVELY_ASSOCIATED_WITH` | Outcome | text (signed) |
| Metabolite / Microbe | `CORRELATES_WITH` | Outcome | figure-verified quantitative only.  **2026-07-26 grammar audit: ADMISSIBLE, with an emit-time `figure_id` guard already coded in `validate_edge`, for a producer that does not exist.** Do not describe it as "gated" — nothing generates it. **X7 GOVERNS.** |
| Receptor | `ASSOCIATED_WITH` / `POSITIVELY_ASSOCIATED_WITH` / `NEGATIVELY_ASSOCIATED_WITH` | Outcome | **2026-07-10 — DIRECT receptor→phenotype** (the FXR→NASH pattern: a paper names a host receptor + a disease with no intermediate pathway stated). Previously inexpressible without *fabricating* a Pathway node (a gate violation) or dropping the receptor. Signed menu mirrors Metabolite→Outcome; the entailment gate auto-covers it (`ENTAILMENT_LANES` keys on `dst=OUTCOME`). Mirrored in `lean4/Spine.lean`. **This is a SHORTCUT lane — see "Is the spine linear?" below** |
| Microbe | `METABOLIZES` / `INACTIVATES` | Drug | text (pharmacomicrobiomics — gut microbe acts on a drug) |
| Drug | `INHIBITS` / `PROMOTES` / `MODULATES` | Microbe | text (active drug-intervention; signed-causal). **Drug→Microbe is AUDIT-ONLY** — built + classified but not written as graph edges until the gemini re-probe clears P≥0.85 / resistance-FP≤5%. |
| **Protein-role + Host** (V2 / admissible — schema present; extraction only where noted "PAIR_CONFIG") | | | |
| Microbe | `ENCODES` | Enzyme | a taxon encodes a catalyst; in PAIR_CONFIG, unrun at scale) |
| Enzyme | `CATALYZES` | Metabolite | the catalyst *is* the production mechanism; in PAIR_CONFIG) |
| Metabolite | `TRANSPORTED_BY` | Transporter | uptake, NOT signal transduction; in PAIR_CONFIG) |
| **Host** | `ENCODES` | Enzyme | **host-finishing enzyme for co-metabolites** (FMO3: TMA→TMAO; SULT1A1: indole→indoxyl sulfate). **2026-06-23 P2**, admissible-only ($0/zero-extraction) |
| Metabolite | `SUPPRESSES` | Microbe | colonization resistance (secondary bile acids ⊣ *C. difficile*); admissible-only. **Own EdgeType, split from `INHIBITS`** so taxon growth-suppression is not disambiguated by dst class alone |
| **Domino-A missing lanes** (T12, 2026-07-01 — admissible-only, $0 / no PAIR_CONFIG until T9) | | | |
| Microbe | `CROSS_FEEDS` | Microbe | metabolic **jointness** — one taxon's product is another's substrate (acetate→butyrate cross-feeding guild). Stored directed (producer→cross-feeder).  **2026-07-26: `CROSS_FEEDS` has NO `PAIR_CONFIG` key at all — no candidate pair is ever generated. X5 GOVERNS (out of V1).** |
| Microbe | `CONSUMES` | Metabolite | **uptake / consumption** (row-14 *Roseburia* consumes lactate) — the direction-correct counterpart to `PRODUCES`.  **2026-07-26: a `PAIR_CONFIG` key exists but its menu is only PRODUCES/CONVERTS/none, and `edge_type_hint` is default-OFF *and never read by any emit path* — so `CONSUMES` cannot be emitted today. X5 GOVERNS (out of V1).** |
| Metabolite | `INHIBITS` | Enzyme | the **HDAC arm** — butyrate ⊣ histone deacetylase; a metabolite acting on an *enzyme*, mechanistically distinct from `Metabolite`-`INHIBITS`->`Receptor` (dst class disambiguates the two arms) |
| Metabolite | `ACTIVATES` / `MODULATES` | Enzyme | **2026-07-09 (no-V2 scope I2)** — the activating/modulating arms of the same metabolite→enzyme lane: imidazole propionate `ACTIVATES` p38γ → insulin resistance (Koh 2018, PMID 30340040). `dst=Enzyme` disambiguates from the Metabolite→Receptor arm. Mirrored in `lean4/Spine.lean::allowed`. **Was missing from this table until 2026-07-14** |
| **Immune-mediator (Cytokine) lane** (2026-07-15 — schema; extraction gated, no PAIR_CONFIG/lexicon yet → $0) | | | |
| Cytokine | `ACTIVATES` / `BINDS` / `ANTAGONIZES` | Receptor | the mediator-as-ligand hop (IL-10→IL-10R→STAT3) — structurally identical to Metabolite→Receptor (agonist / antagonist / neutral; no `INHIBITS`) |
| Cytokine | `ASSOCIATED_WITH` / `POSITIVELY_ASSOCIATED_WITH` / `NEGATIVELY_ASSOCIATED_WITH` | Outcome | cytokine↔disease (TNF-α→IBD; IL-10→protection). Mirrors Metabolite/Receptor→Outcome |

### Direction convention (P1.3, 2026-06-29)

Every edge is **active-voice** (src is the agent of the verb) with **one exception**: `TRANSPORTED_BY`
is **passive-voice** — the `dst` (Transporter) is the agent that carries the cargo, the `src`
(Metabolite) is the object. Active-voice reading: *"Transporter TRANSPORTS Metabolite"*. **Traversal
hazard:** following outgoing edges from a Metabolite reaches its transporter, but following outgoing
edges from a Transporter reaches nothing transport-related. Kept passive to match source phrasing
("X is transported by Y"); a future active-voice `TRANSPORTS` rename is deferred. Codified at
`src/spine_ontology.py` (`EdgeType.TRANSPORTED_BY`).

## CONVENTION 1 — Grounding granularity: the ontology node is broader than the sentence

**The problem.** A sentence names a specific entity and the matched surface grounds to a broader
ontology node. This was the single largest source of disagreement in the 2026-07-26 three-way gold
adjudication — all 9 SPLIT items turned on it, and **61.1% of the 72 conceded gold errors were
grounding-sense errors** of this family (`artifacts/opus_reverification/threeway_adjudication_20260726.json`).

**THE RULE — split by CAUSE first, then by ARGUMENT POSITION.**

| # | Case | Verdict |
| 1 | **Span/mention defect** — a more specific entity is named IN the sentence and a different or broader token was grounded (`"Muribaculaceae, a family within the Bacteroidales order, is crucial for producing SCFAs"` → grounded `Bacteroidales`; `"Lactobacillus plantarum YS3"` → grounded genus `Lactobacillus`) | **WRONG.** Not a granularity question at all — the wrong words were matched. Deterministically fixable by longest-match + requiring the relation argument to be the sentence's actual named subject. |
| 2 | **Granularity ceiling, OBJECT position** — the text genuinely says no more, and the entity is the thing being acted on (`"produces short-chain fatty acids"` → `fatty acid`) | **CORRECT.** Generalisation in object position is truth-preserving: `X PRODUCES SCFAs` ⊨ `X PRODUCES fatty acids`. Information is lost; truth is not. |
| 3 | **Granularity ceiling, SUBJECT position** — the entity is the thing doing the acting | **CORRECT only if the text genuinely says no more — and the node reference MUST carry `rank`.** Never silently promote a species claim to a genus node. |
| 4 | **Promotion in SUBJECT position** — a species-level claim stored on a genus/family/order node | **WRONG.** This converts *some member of this taxon does X* into *this taxon does X* — a quantifier substitution that manufactures a claim no source sentence made. |

**Why the asymmetry is real, not a nuance.** Object-position generalisation is monotone; subject-position
generalisation is not. The field's own correction is the proof: *Lactobacillus* — 261 species,
"extremely diverse at phenotypic, ecological and genotypic levels" — was split into **25 genera**
(Zheng et al. 2020, IJSEM 70:2782, PMID 32293557). Every pre-2020 claim parked on that genus node now
spans 25 genera with divergent metabolism. Conspecific strains carry opposite disease associations
(PMC12504321).

**Schema consequence.** Subject-position node references carry a **`rank` / `granularity`** field so a
downstream query can filter. The "third category" earns its place as *metadata on a retained edge*,
never as a third scoring verdict — consistent with the field, where the only established third
categories are a graded similarity *score* (BioNLP BB) and an out-of-scope *exclusion* (S1000), neither
of which is a label admitting the edge at the general node.

> ### EVIDENCE NOTE — status upgraded 2026-07-26 after the disconfirmer was retrieved
> This was drafted as **The evidence graph policy** because the BioNLP Bacteria Biotope 2019 annotation guidelines
> were then retrieved** (Bossy, Nédellec, Jourde, Ba, Chaix, Deléger, INRA, 2019-05-29; linked from the
> BB-2019 task site) and they **support rules 1, 3 and 4 as FIELD CONVENTION**:
> - §2.3.2 *Partial coreference*: where a later mention uses a **higher and shorter taxon name** for an
>   organism named specifically earlier, the annotation takes **the specific antecedent's identifier**,
>   explicitly "and not the genus *Xanthomonas*." Normalisation tracks the organism denoted, not the
>   string's rank. Ancestor normalisation is an **error**, not an accepted alternative.
> - §2.3.1: the ONLY sanctioned ancestor fallback is a **strain absent from NCBI Taxonomy** → assign the
>   species. Falling back at species-or-higher is "exceptional and must be notified."
> - The semantic-similarity metric's leniency toward ancestor predictions is **scoring** leniency; the
>   *reference* holds the specific taxon.
> ** RULE 2 is not field convention and must not be cited as such.** BB's rule is per-entity-occurrence
> and makes **no subject/object distinction** — BB would score an object-position generalisation WRONG
> too. So rule 2 is a *deliberate the evidence graph leniency*, **more permissive than the field**, resting on a
> monotonicity argument constructed in-house from the GO true-path rule. No primary-source ChEBI/OBO
> policy on chemical class-vs-member annotation was found. If rule 2 is ever challenged, the fallback
> is "broader is always wrong", which would reclassify a further tranche of gold beyond the 72 conceded.
> Residual gap: the guidelines contain no BB-kb-specific normalisation section — BB-kb inherits the
> single corpus annotation rule rather than restating it.

## CONVENTION 2 — Antimicrobial resistance and susceptibility

`ALLOWED_EDGES` admits only `Drug→INHIBITS|MODULATES|PROMOTES→Microbe` and
`Microbe→INACTIVATES|METABOLIZES→Drug`. **No relation expresses "fails to inhibit"**, so a resistance
phenotype has no admissible target.

| What the sentence states | Verdict |
| **Resistance phenotype** — "*K. pneumoniae* was resistant to amikacin", "vancomycin-resistant *E. faecium*", "intrinsic resistance to penicillins" | **NOT admissible** — the negation of INHIBITS. |
| **Susceptibility / resistance PREVALENCE statistic** — "94% of isolates were susceptible", "resistance rates were 89.7%", disc-diffusion survey results | **NOT admissible** — a survey statistic over a strain collection, not a claim about the organism's biology. Same class as the epidemiological priors already ruled audit-only. |
| **Mechanistic inhibition** — "amikacin inhibited the growth of *E. coli*" | **`Drug INHIBITS Microbe`** |
| **Named enzymatic inactivation** — "a chromosomally encoded SHV-1 penicillinase … highly efficient at hydrolysing" | **`Microbe INACTIVATES Drug`** — admissible, but note the **direction reverses** relative to how such rows are usually proposed. |

**The refinement is load-bearing: do NOT blanket-reject resistance sentences.** A named enzyme acting
*on the drug* is a real edge. An insensitive *target* (e.g. a `dfr`-encoded DHFR that trimethoprim
cannot bind) is **not** — nothing acts on the drug. Measured on the gold: of 14 candidate rows,
**8 prevalence · 5 resistance-phenotype · 1 admissible** (`SBRE0269`, direction flipped);
`SBRE0241` is NOT admissible on exactly this target-vs-enzyme distinction.

## Coarse-graining notes (2026-06-24 direction review)

Explicit, named coarse-grainings — NOT silent defaults:
- **`MODULATES` is sign-unknown.** `Receptor-[MODULATES]->Pathway` and `Drug-[MODULATES]->Microbe`
  are the residual bucket for a causal claim whose sign the source sentence does not state. Prefer
  the signed verbs (`TRIGGERS`, `INHIBITS`/`PROMOTES`, `POSITIVELY_`/`NEGATIVELY_ASSOCIATED_WITH`)
  whenever the text carries a sign; `MODULATES` is the last resort, not a default.
- **Inverse-agonist folds into `INHIBITS`/`ANTAGONIZES`.** GtoPdb distinguishes a neutral antagonist
  from an inverse agonist (negative efficacy below basal); the spine coarse-grains both — acceptable
  for a literature spine, noted so it is a conscious choice.
- **`SUPPRESSES` vs `INHIBITS` — Microbe-growth overlap (RESOLVED 2026-07-15: KEEP DISTINCT).**
  `Metabolite-[SUPPRESSES]->Microbe` (taxon growth/germination suppression = colonization resistance) is
  its own EdgeType. Since the 2026-07-15 pharmacology fix, `INHIBITS` no longer attaches to a Receptor
  (receptor blockade is now `ANTAGONIZES`); `INHIBITS` is Enzyme-only **plus** `Drug-[INHIBITS]->Microbe`
  (growth inhibition). So "taxon growth ↓" is expressed TWO ways — but **deliberately**: `SUPPRESSES`
  (endogenous metabolite = colonization resistance) vs `INHIBITS` (exogenous **drug** intervention) are a
  different *mechanism* and *evidence class*, and the src class already disambiguates them. Kept as two

## Edge-grammar pharmacology/semantics audit (2026-07-15 — both rulings RESOLVED, grammar UPDATED)

Triggered by the `INHIBITS`→Receptor category error (a verb bound to the wrong node class, fixed 2026-07-15).
Every EdgeType's `(src → dst)` bindings were checked for loose verb-class pairings. The two open rulings
Cytokine **SPLIT to `INDUCES`** (grammar changed); (2) `INHIBITS`(Drug→Microbe) vs `SUPPRESSES`(Metabolite→
Microbe) **KEPT DISTINCT** with a documented rationale (no grammar change). `keep` = correct as-is.
(`MODULATES`-is-sign-unknown and inverse-agonist-folding are already conscious coarse-grainings, above —
not re-litigated.)

| EdgeType | `(src → dst)` bindings | verb correct here? | recommendation |
| `PRODUCES` | Microbe→Metabolite (only) | Microbe→Metabolite  literal synthesis. Receptor→Cytokine **moved out**. | ** RESOLVED 2026-07-15 — SPLIT DONE.** Added `EdgeType.INDUCES`; `(Receptor, INDUCES, Cytokine)` replaces `(Receptor, PRODUCES, Cytokine)` in `ALLOWED_EDGES` + `lean4/Spine.lean` + the PAIR_CONFIG receptor-output lane. `PRODUCES` is now Microbe→Metabolite ONLY. Direct Metabolite/Microbe→Cytokine induction: `INDUCES` is READY, triples stay a **documented V1 boundary** (not admitted). |
| `INHIBITS` | Metabolite→Enzyme; **Drug→Microbe** | Metabolite→Enzyme  enzyme inhibitor. **Drug→Microbe = growth inhibition** — surface-overlaps `SUPPRESSES`(Metabolite→Microbe) on "taxon growth ↓". | ** RESOLVED 2026-07-15 — KEEP DISTINCT.** Different *mechanism* and *evidence class*: `INHIBITS`(Drug→Microbe) = an **exogenous drug intervention** (pharmacomicrobiomics; metformin/antibiotic depletes a taxon); `SUPPRESSES`(Metabolite→Microbe) = **endogenous colonization resistance** (a host/microbial metabolite like a secondary bile acid germinating-suppresses *C. difficile*). Collapsing them would erase the drug-vs-endogenous distinction a clinician needs. Kept as two EdgeTypes; the src class (`Drug` vs `Metabolite`) already disambiguates. |
| `ACTIVATES` | Met→Receptor; Cytokine→Receptor (agonist); Met→Enzyme (catalytic); Receptor/Pathway→TF |  umbrella "turns on function," dst-disambiguated (agonism ≠ catalysis ≠ TF-activation). Mild hazard: mechanism only knowable from dst. | **keep** — dst-disambiguation is the repo convention; surface dst-class to any consumer that treats `ACTIVATES` uniformly. |
| `MODULATES` | Receptor→Pathway; Met→Enzyme; Drug→Microbe |  the deliberate "sign-unstated" residual (documented above). Not hiding a sign — signed verbs exist separately. | **keep**; *monitor* — a high `MODULATES` fraction is a measurement signal that signed extraction is missing stated signs, not a grammar error. |
| `ANTAGONIZES` | Met→Receptor; Cytokine→Receptor |  receptor blockade (the 2026-07-15 fix). | keep |
| `BINDS` | Met→Receptor; Cytokine→Receptor |  physical binding w/o activation claim; no overlap with statistical `ASSOCIATED_WITH`. | keep |
| `SUPPRESSES` | Metabolite→Microbe |  colonization resistance. | keep — but see the `INHIBITS` row (Microbe-growth overlap). |
| `PROMOTES` | Drug→Microbe |  taxon enrichment (signed counterpart to `INHIBITS`→Microbe). | keep |
| `CONVERTS` / `CONVERTED_TO` | Microbe→Metabolite; Met→Met |  product record + substrate→product. | keep |
| `CATALYZES` / `ENCODES` | Enzyme→Met; Microbe/Host→Enzyme |  | keep |
| `TRANSPORTED_BY` | Metabolite→Transporter |  but passive-voice (documented traversal hazard). | keep; active-voice `TRANSPORTS` rename already deferred. |
| `REGULATES` | TF→Pathway; TF→Outcome |  gene-expression executor, target-bounded. | keep |
| `TRIGGERS` | Receptor→Pathway |  cascade on. | keep |
| `ASSOCIATED_WITH` (+ signed) | Pathway/Met/Microbe/Receptor/Cytokine→Outcome |  statistical association, text-evidence. | keep |
| `CORRELATES_WITH` | Met/Microbe→Outcome |  figure-verified quantitative only — **but no producer exists (2026-07-26 audit); X7 below GOVERNS.** | admissible, unproduced |
| `METABOLIZES` / `INACTIVATES` | Microbe→Drug |  pharmacomicrobiomics. | keep |
| `CROSS_FEEDS` / `CONSUMES` | Microbe→Microbe; Microbe→Metabolite |  metabolic jointness / uptake — **but neither can be emitted today (2026-07-26 audit); X5 below GOVERNS.** | admissible, unproduced |

**Two rulings — both RESOLVED 2026-07-15:** (1) `PRODUCES`→Cytokine **SPLIT to `INDUCES`** (new EdgeType;
grammar/Lean/PAIR_CONFIG/tests updated together — the count stays 46: one triple moved, not added); the
parked direct-induction flag is resolved as a *named V1 boundary* that `INDUCES` is now READY for. (2)
`INHIBITS`(Drug→Microbe) vs `SUPPRESSES`(Metabolite→Microbe) **KEPT DISTINCT** — drug intervention vs
endogenous colonization resistance, rationale in the table row above. Everything else: keep as-is.

## Deferred schema extension — N3 spatial context (NOT yet built)


The current `SpineEdge` carries no cell/tissue qualifier, so `FFAR2`-in-L-cell and `FFAR2`-in-adipocyte
are **one node** — a multi-hop traversal can silently cross cell-type boundaries (the "hairball" defect).
The decided remedy when this is built:
- **PRIMARY — edge-property facets:** add `cell_type` (→ **CL**) and `anatomy` (→ **UBERON**) CURIE
  qualifiers *on the relationship* (zero new nodes; context is low-cardinality ~hundreds, so no explosion
  risk — the explosion risk is n-ary reification, which is **rejected**). `BTO` is the enzyme-side bridge
  (BRENDA keys tissue on BTO).
- **SECONDARY (opt-in):** a small bounded `:CellType`/`:AnatomicalSite` node set for the few
  context-first queries ("everything in the hepatic portal vein").
- **Selectivity:** apply context **only at the hops where it changes the claim** (verbatim provenance is
  preserved — the source sentence states the locus).

## Scope boundary — V1 (decided 2026-06-16, interrogation verdict)

The Spine maps **microbe-derived ligand → host-receptor pharmacology**, not the
general biological interactome. The boundary is a **signaling paradigm**, not a
molecule-size cutoff:

- **IN (V1):** small-molecule microbial metabolites (dominant: SCFAs, secondary
  bile acids, indole/tryptophan derivatives, TMA/TMAO, polyamines) **plus** the
  bounded set of microbe-derived **peptide ligands** that bind host GPCR/nuclear
  receptors — N-formyl peptides / PSMs → FPR, microbial proteases → PAR. These
  peptides need **no schema change**: a ligand is a `Metabolite` node and e.g.
  fMLF grounds via ChEBI:53490, so `(Metabolite)-[BINDS]->(Receptor)` already
  admits it. Coverage is gated only by the grounding dictionary (HMDB add helps).
- **OUT (V1, named — not oversight):** (a) **pattern-recognition / MAMP sensing**
  (flagellin→TLR5, LPS→TLR4, peptidoglycan→NOD1/2) — a different signaling
  ontology (innate-immune danger sensing of glycolipids/peptidoglycan), a
  deliberate **V2 lane**; (b) **host intracellular information flow** (DNA→RNA→
  protein) and the general protein interactome — already curated at scale by
  STRING/BioGRID/IntAct/Reactome and not microbe→host-specific; (c) host peptide
  hormones as *microbial products* (e.g. IGF-1 is host-derived — microbes only
  modulate it indirectly via SCFAs; a `Microbe-[:PRODUCES]->IGF-1` edge is false).
- **EXCLUDED on evidence:** quorum-sensing peptides + bacteriocins as host-receptor
  ligands (they signal to *bacterial* receptors; the provenance gate would reject).

Disconfirmation (post-94k): if peptide-ligand→receptor edges exceed ~15% of all
`(Metabolite)-[ACTIVATES|BINDS]->(Receptor)` edges, peptides need a first-class

### Scope amendment — no-V2 thoroughness pass (2026-07-09, research + adversary-hardened)

**Constraint:** there is NO V2 — anything not in V1 is future work for an unknown team and likely never
ships. V1 turns ON every genuinely in-thesis microbe→host mechanism class that (a) grounds cleanly
(single existing authority, exact-match-or-null) AND (b) exercises the faithfulness gate (the claim can
be wrong/context-dependent — not textbook-invariant "provenance theater"). Full record + citations:

**IN V1 (lexicon + ≤4 PAIR_CONFIG keys + 2 grammar rows; 0 new NodeClass — the receptor lexicon was already deep):**
- **I1 Host→Enzyme co-metabolism** (`Host-ENCODES->Enzyme`, `Enzyme-CATALYZES->Metabolite`): TMA→FMO3→TMAO.
  `Microbe-PRODUCES-TMAO` is mechanistically WRONG without it (microbe makes TMA; host FMO3 makes TMAO).
- **I2 `Metabolite-[INHIBITS|ACTIVATES|MODULATES]->Enzyme`** (HDAC arm + imidazole-propionate→p38γ→T2D).
  **Microbe-derived-source fence:** the subject metabolite must trace to a `Microbe-PRODUCES` origin.
- **I3 gut-brain mechanistic `Metabolite->Receptor`** (GABA/tryptamine/histamine → their receptors; lexicon fill).
- **I4 AhR/PXR indole + RORγt bile-acid** are EXPLICITLY IN as direct-ligand→Receptor (ride Met→Rec via the
  NR/TF multi-label) — NOT the fenced signal-dependent-TF lane.
- **I5 protease→PAR / N-formyl-peptide & PSM→FPR** (instantiate the already-named-IN peptide/protease lane).
- **I6 `Metabolite-[CONVERTED_TO]->Metabolite` + `Metabolite-[SUPPRESSES]->Microbe`** (secondary bile-acid
  completeness + colonization resistance).
- **I7 MAMP→PRR (FULL — corrected 2026-07-09)** — microbe-derived molecule → host pattern-recognition receptor:
  LPS→TLR4 (CHEBI:16412), flagellin→TLR5, MDP→NOD2, iE-DAP→NOD1, LTA→TLR2, β-glucan→Dectin-1, c-di-GMP→STING1.
  Macromolecular MAMPs ground at **class level** (LPS→CHEBI:16412 already in the mirror, like SCFA/bile-acid) —
  they are the INTERFACE (see the boundary principle below), so they are IN. Rides the `(Metabolite,Receptor)` lane.
  **Convergence-node invariant:** the sign rides a signed `Receptor-[MODULATES]->Pathway` edge onto a SHARED
  coarse pathway node (e.g. GO:0038061), never a relay node.

**The boundary principle (the axis that decides IN vs OUT — corrected 2026-07-09).** The line is
**INTERFACE vs DOWNSTREAM**, NOT obvious-vs-non-obvious:
- **INTERFACE (IN):** a microbe-derived MOLECULE meets a host FIRST-CONTACT sensor (receptor/enzyme). LPS→TLR4 is
  here — microbe-specific (the LPS↔TLR4 pairing IS the contact point). Include **comprehensively**, obvious or not.
- **DOWNSTREAM (OUT, X1):** the intracellular relay TLR4→MyD88→NF-κB — the SAME machinery whether the trigger is
  LPS, IL-1, or a bruise. Not microbe-specific; fully mapped by Reactome/STRING. Out because it is not the
  interface + is someone else's map — NOT because it is "obvious."
The gate is a **TRUST layer over the whole interface map**, not a difficulty filter: it verifies EVERY edge's
PMID+verbatim provenance (obvious edges pass easily but are still verified + present = comprehensive; hard edges
get discriminating work). `corroboration_tier`/`evidence_level` already tier canonical-scaffold vs hard-won-jewel
for app surfacing. So the evidence graph harmonizes obvious + differentiated by **comprehensive-at-the-interface +
provenance-gated-everywhere**, not by excluding the obvious.

**SUPERSEDED 2026-08-20 — re-measured: 12 declared node classes but **8 SERVED**; **45** admissible triples, **30** produced (960,321 rows, 9 bake dirs, 0 violations at emit), **30** served. The 46/19/11 below was the 2026-07-26 census and every number in it has moved. an internal audit artifact · `the project documentation` §7.**

**46-Triple grammar census (2026-07-26, $0).** Of the 46 admissible triples, **19 have ever been
produced · 11 appear in the served graph · 8 have NO pair-generation path**; 34 of 46 *could* be written by
shipped code. Breakdown: 11 LIVE · 8 produced-elsewhere · 3 audit-only · 15 wired-never-produced · 1
zero-pool · 8 admissible-only. **Where this doc and the exclusion list disagree, the exclusion list (X5,
X7) GOVERNS** — the two rows above are annotated accordingly.

**The converting microbe's identity is lost and unrepresentable.** `SpineEdge` has **no agent/catalyst
field**, so the ternary fact *(microbe M converts A to B)* splits across two binary edges each dropping a
different third element. Recovering it post hoc by joining on the product gives a **mean 42.45-way
ambiguity (max 96)**; a co-sentence join measured **1/10 co-occurring, and that one semantically
misaligned → 0/10 correct**. The claim is at the CODE level — the field does not exist — so it is
frame-independent. **`Metabolite→Metabolite` is 57.2% of the pool, exactly the lane where the agent is
dropped: every `CONVERTED_TO` edge the next bake produces will be organism-anonymous, permanently.**
§3.4).

**`Host→Enzyme` is the only TRUE zero-denominator** — wired end-to-end, **0 candidates in 8,552,068**,
because NER emits no Host spans. **`Metabolite-INHIBITS→Receptor` has 226 edges ON DISK** from before
its 2026-07-15 retirement in favour of `ANTAGONIZES`; **if a stale artifact reaches the bake,
`validate_edge` will RAISE.**


**OUT of V1 — permanently, for the future team (with the disconfirmation that flips each):**
- **X1 intracellular signaling relay** (MyD88/IKK/NF-κB as protein NODES) — generic, Reactome/STRING-owned; the
  microbe datum rides the signed MODULATES edge. Flip: never.
- **X2 signal-dependent-TF executor nodes** (NF-κB/STAT3/Nrf2). Direct-ligand AhR/PXR/RORγt are IN (I4).
- **X3 enzyme-resolved bacterial→Drug metabolism** — AGORA2/VMH own it; keep the coarse `Microbe-METABOLIZES-Drug` wedge.
- **X4 MR1→MAIT / CD1d→iNKT** — needs a new NodeClass; coarse-grain asserts a false same-cell hop (type error).
- **X5 CROSS_FEEDS / CONSUMES** — microbe-internal ecology, not the host interface.
- **X6 barrier/tight-junction as a node lane** — already composable via Pathway/Outcome.
- **X7 CORRELATES_WITH figure lane** — orthogonal figure-extraction pipeline.
- **X8 RETRACTED:** macromolecular MAMPs (LPS→TLR4, flagellin→TLR5, β-glucan→Dectin-1) are now **IN (I7)**.
  The earlier exclusion drew the line on the wrong axis (obvious-vs-not) and on a FALSE grounding premise — LPS→CHEBI:16412,
  LTA→HMDB, peptidoglycan→CHEBI:8005, β-glucan→CHEBI:28793, TLR4/5→UniProt are all already grounded (class-level). They are
  the microbe→host INTERFACE (per the boundary principle above), so they belong IN a comprehensive map; the gate verifies
  them like every edge. Only the DOWNSTREAM relay (X1) stays out.

## Provenance (load-bearing)

Every edge MUST carry `pmid` + the **verbatim source sentence**. Relation
extraction runs on source sentences — never on an LLM distillation/summary, which
would inject hallucination at the layer we gate it and sever provenance. This is
the protected-novelty guarantee; `validate_edge` rejects any edge missing it.
`CORRELATES_WITH` additionally requires a `figure_id` (figure-derived only).

### Text-traceability vs evidence-traceability (P2, citation provenance)

`pmid` + verbatim sentence guarantees **text-traceability** — you can locate the
exact sentence in the cited paper. It does NOT, by itself, guarantee
**evidence-traceability** — that the cited PMID is where the *evidence* originated.
A sentence that ATTRIBUTES a claim to other work ("Smith et al. reported that X
activates Y", "previous studies have shown …") is a SECONDARY restatement: it is
text-traceable to the citing paper but the mechanistic evidence lives in the cited
reference, not at this PMID. Counting such a sentence as primary evidence inflates
corroboration — one finding restated across N reviews reads as N independent edges.

`src/citation_attribution.classify_sentence_provenance` classifies each source
sentence PRIMARY (the citing paper's own finding) vs SECONDARY (attributed) by
ATTRIBUTIVE STRUCTURE (reporting verbs / named-author / "previous studies …"), not
by the mere presence of a citation marker. At load
(`neo4j_load_spine.aggregate_edges`) every aggregated edge gets:
- `provenance` = `primary` iff ≥1 supporting sentence is a primary finding, else `secondary`;
- `primary_support` = count of distinct PMIDs carrying a primary sentence (the
  corroboration that is NOT citation-inflated; compare against `pmid_support`).

Attributed-only (`provenance = secondary`) triples are **diverted from the
primary-evidence graph to audit-only** (`*.secondary_attributed.jsonl`), never
silently dropped — the bridge-hypothesis audit-only discipline applied to the
citation axis (`--no-provenance-gate` loads them anyway, still flagged). Per-edge
JATS `xref`→PMID resolution (routing a secondary edge to its originating PMID via
`extract_jats_citation_map`) is the remaining step.

## Edge confidence — study-quality (descriptive, never a gate)

Each aggregated edge carries a **descriptive** study-quality attribute computed at
load time (`src/study_quality.py`, set in `neo4j_load_spine.merge_statement`).
It is metadata for ranking/disclosure — it **never filters an edge** (the
sentence-bound provenance gate stays the sole acceptance gate) — and explicitly
**does NOT use impact factor** (answers the MINERVA source-credibility critique
without repeating its impact-factor mistake). No new LLM calls. Edge properties:

| Property | Source | Notes |
| `pmid_support` | distinct PMIDs per edge (free, already aggregated) | corroboration count |
| `corroboration_tier` | A ≥3 PMIDs · B =2 · C =1 · none =0 | primary signal |
| `study_type_rank` | PubMed MeSH publication type (RCT/meta-analysis > cohort > in-vitro) | **pluggable** — needs an efetch enrichment pass to populate |
| `max_sample_size` | conservative regex over source sentences | best-effort; ignores years/p-values/doses |
| `study_quality_tier` | composite: corroboration, bumped one level iff RCT+ or n≥500 | never above A; 0 PMIDs stays "none" |

## First PoC traversal (metabolic axis)

F. prausnitzii / Roseburia
  --PRODUCES-->          Butyrate
    --ACTIVATES-->       FFAR2 (GPR43) / FFAR3 (GPR41)
      --TRIGGERS-->      GLP-1 / PYY secretion
        --ASSOCIATED_WITH--> Type 2 Diabetes / MASLD


`HP:` identifiers appear in `NODE_GROUNDING[NodeClass.OUTCOME]` and in the
Outcome grounding mirror. **Usage scope is strictly name→CURIE reference index:**
we store HP: identifiers and surface forms only so a phenotype mention in text can
resolve to a stable identifier; we do **not** redistribute HPO's ontology
structure, hierarchy, axioms, or cross-references.

HPO's license is the **HPO Consortium custom license** (not CC0). The
name→CURIE-index-only usage is the compliant scope under that license. Any
downstream use that traverses the HPO class hierarchy or exports HPO structural
data must be re-evaluated against the HPO Consortium terms before proceeding.

## Grounding adapters — status

`NODE_GROUNDING` declares the namespace per class. Grounding is **wired and is the
production path**: an offline SQLite mirror (`src/grounding_mirror.py` →
`sqlite_adapters`, gated by `src/hybrid_ner.GroundingGate`) resolves each surface form
to a verified CURIE under an **exact-match-or-null** contract — a miss yields no node,
never a guessed id. Canonical mirror: `artifacts/grounding/mirror_v3.sqlite` (~2.78M
rows; Microbe→NCBITaxon, Metabolite→ChEBI/HMDB/LIPIDMAPS/PubChem, Outcome→MONDO/DOID/HP,
Pathway→GO/Reactome/WikiPathways, Receptor→UniProt + live GtoPdb name fallback, Drug→ChEBI
role-discriminated). The dictionary-first NER emits already-grounded spans (a hit carries
its CURIE). The `GroundingAdapter` Protocol stub in `spine_ontology.py` predates the mirror
and is no longer the integration point. Remaining: null-recovery for unmatched surfaces
