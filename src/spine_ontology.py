"""Metabolite-Receptor Spine ontology — node classes, edge grammar, grounding
namespaces, and the typed provenance-bearing edge record.

This is the schema contract for the spine knowledge graph. Every edge that
reaches Neo4j must satisfy two load-bearing gates:

  1. **Ontology grammar** — the (src_class, edge_type, dst_class) triple must be
     in ``ALLOWED_EDGES``. Anything else is an entity-type error and is rejected.
  2. **Provenance** — PMID + the verbatim source sentence must be present.
     Relation extraction runs on source sentences, never on an LLM distillation;
     this is the protected-novelty guarantee.

See `the schema contract` for the design rationale. Live grounding adapters
(ChEBI / UniProt / GtoPdb / MONDO) are declared here as a Protocol but are NOT
yet wired — the PoC carries surface forms + existing UMLS grounding;
namespace resolution is the next implementation pass.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Optional, Protocol

from src.provenance_atom import sentence_matches_sha1


class NodeClass(str, Enum):
    MICROBE = "Microbe"
    METABOLITE = "Metabolite"
    RECEPTOR = "Receptor"
    PATHWAY = "Pathway"
    OUTCOME = "Outcome"
    DRUG = "Drug"  # reserved for the pharmacomicrobiomics fan-out (not in PoC)
    # The host/microbial protein KINDS share a single UniProt identity; the role is a FACET,
    # not a separate identity (PPARγ moonlights as :Receptor:TranscriptionFactor — a Neo4j
    # multi-label accrued at MERGE; see scripts/neo4j_load_spine.py). These are the coarse
    # NER/grammar routing lanes for the roles RECEPTOR does not already cover. ENZYME and
    # TRANSPORTER are in V1 scope; TRANSCRIPTION_FACTOR grammar is admissible-only, with
    # extraction gated (see the ALLOWED_EDGES fence). Adding members is inert: nothing PRODUCES
    # these types until a NER lexicon + spine_relation.PAIR_CONFIG entry exist.
    ENZYME = "Enzyme"                            # catalyst; EC+KEGG-KO typed (reaction, not sequence)
    TRANSPORTER = "Transporter"                  # membrane carrier; TCDB typed (≠ signaling receptor)
    TRANSCRIPTION_FACTOR = "TranscriptionFactor"  # intracellular gene-expression executor
    # --- Host co-metabolism (audit 2026-06-23, P2) -----------------------------------------------
    # The HUMAN HOST as a distinct producing organism, parallel to Microbe. Load-bearing because a
    # major class of spine metabolites are HOST-FINISHED co-metabolites: the microbe makes a
    # PRECURSOR and a HOST enzyme catalyzes the bioactive final molecule — TMA →(host FMO3)→ TMAO
    # (cardiovascular hero), indole →(host SULT1A1)→ indoxyl sulfate (gut-kidney V1), p-cresol →(host)→
    # p-cresyl sulfate. Without it the grammar can only assert a mechanistically-WRONG
    # `Microbe-PRODUCES->TMAO` (the microbe makes TMA, not TMAO) or strand TMA/TMAO as disconnected
    # nodes. ADMISSIBLE-grammar only (no PAIR_CONFIG/lexicon yet → $0 / zero extraction), like the
    # other protein-role lanes; activation (a host-enzyme lexicon + PAIR_CONFIG + the co-metabolite
    # fence) is a separate cost-gated decision.
    HOST = "Host"                                # the human host organism (Homo sapiens, NCBITaxon:9606)
    # --- Immune-mediator lane (2026-07-15, operator-directed) ------------------------------------
    # Cytokines/chemokines are UniProt-grounded signaling PROTEINS with a DUAL graph role: an OUTPUT
    # (produced downstream of receptor signaling — AhR->IL-22) AND a LIGAND (acts on its own receptor —
    # IL-10->IL-10R, structurally identical to Metabolite->Receptor). ONE identity, ONE UniProt id, ONE
    # node; the dual role is carried by two edge directions, not a multi-label facet (the facet is only
    # for shared-UniProt-identity proteins like Receptor:TranscriptionFactor). Fixes the ~9,803 cytokine
    # mentions currently mis-typed as Metabolite (mis-grounded to ChEBI/HMDB). See
    # the project documentation. Extraction gated (no PAIR_CONFIG/lexicon yet -> $0).
    CYTOKINE = "Cytokine"
    # --- Macromolecular complex lane (2026-08-05, external expert evidence) ---------------------
    # pathologist). Three items and one direct question drove it:
    #   E062 'inflammasomes'      -> Reactome:R-HSA-622312 : "inflammasomes are multiprotein complexes"
    #   E129 'NLRP3) inflammasome': "NLRP3 inflammasome = protein complex"
    #   E070 'NLRP3'              : "nlrp3 is intracellular sensor"
    # and verbatim: "How do you have categorized pattern recognition receptors (PRRs)? = they are
    # not receptors but sensors functioning like receptors."
    #
    # Sized before adding (an internal audit artifact, full 612,606-row
    # census): 2,212 Receptor endpoints are immediately followed by 'inflammasome|complex' in
    # their own sentence — 'inflammasome' alone accounts for 1,689. So the class is POPULATED by
    # re-typing edges we ALREADY extract, not by a new extraction lane. That is the whole reason
    # it is admissible here: the project documentation records 46 admissible triples of which only 19 were ever
    # produced, and an unwired class repeats that.
    #
    # Vocabulary already exists and is currently mis-filed. scripts/build_grounding_mirror.py
    # ingests the WHOLE Gene Ontology as NodeClass.PATHWAY because parse_obo_names filters on the
    # CURIE PREFIX ("GO") and never reads the OBO's own `namespace:` field. That puts 4,075
    # cellular_component terms — 'NLRP3 inflammasome complex', 'phosphatidylinositol 3-kinase
    # complex' — into Pathway. They are Complexes. (Latent, not realized: 0 of 193,606 served
    # Pathway endpoints are CC today, because those surfaces do not occur in the corpus.)
    COMPLEX = "Complex"                          # macromolecular assembly (GO cellular_component)


# NODE FACETS — a second Neo4j label accrued at MERGE, NOT a separate identity or lane.
# A facet is the right shape when ONE entity with ONE identifier carries a second ROLE. Compare
# TranscriptionFactor (PPARgamma is :Receptor:TranscriptionFactor) which was demoted from a lane
# to a facet on 2026-08-05 after measuring that 0 of 1,379 TF-only accessions ever fire.
#
# SENSOR answers the external expert's question without inventing a lane. A pattern-recognition
# receptor (nlrp3, nod1, nod2, aim2) is an INTRACELLULAR sensor rather than a cell-surface
# receptor, but it occupies the same position in the mechanism chain — ligand binds it, signaling
# follows — so splitting it into its own class would fork every Metabolite->Receptor lane for a
# distinction that changes no traversal. Recording it as a facet keeps her correction visible in
# the graph and costs zero extraction.
NODE_FACETS: dict[str, str] = {
    "Sensor": "Intracellular pattern-recognition sensor (NLR/ALR family). Functions as a receptor "
              "in the mechanism chain but is not a cell-surface receptor. External-expert "
              "correction, Emma 2026-08-05, items E070/E129.",
    "TranscriptionFactor": "Gene-expression executor sharing a UniProt identity with its Receptor "
                           "role (PPARgamma). Demoted from lane to facet 2026-08-05.",
}


class EdgeType(str, Enum):
    PRODUCES = "PRODUCES"
    CONVERTS = "CONVERTS"
    ACTIVATES = "ACTIVATES"
    BINDS = "BINDS"
    INHIBITS = "INHIBITS"
    ANTAGONIZES = "ANTAGONIZES"
    TRIGGERS = "TRIGGERS"
    MODULATES = "MODULATES"
    PROMOTES = "PROMOTES"  # : Drug->Microbe enrich/increase a taxon (signed counterpart to INHIBITS)
    ASSOCIATED_WITH = "ASSOCIATED_WITH"
    POSITIVELY_ASSOCIATED_WITH = "POSITIVELY_ASSOCIATED_WITH"
    NEGATIVELY_ASSOCIATED_WITH = "NEGATIVELY_ASSOCIATED_WITH"
    CORRELATES_WITH = "CORRELATES_WITH"  # figure-verified quantitative only
    METABOLIZES = "METABOLIZES"
    INACTIVATES = "INACTIVATES"
    ENCODES = "ENCODES"                # Microbe -> Enzyme (a taxon encodes a catalyst)
    CATALYZES = "CATALYZES"            # Enzyme  -> Metabolite (the catalyst IS the PRODUCES mechanism)
    # DIRECTION CONVENTION (P1.3, 2026-06-29): TRANSPORTED_BY is the ONLY passive-voice edge in an
    # otherwise active-voice grammar. The dst (Transporter) is the AGENT (it carries the cargo across a
    # membrane); the src (Metabolite) is the OBJECT. Active-voice reading: "Transporter TRANSPORTS
    # Metabolite". Traversal hazard: following OUTGOING edges from a Metabolite reaches its transporter,
    # but following outgoing edges from a Transporter reaches nothing transport-related. Kept passive to
    # match source phrasing ("X is transported by Y"); a future active-voice TRANSPORTS rename is deferred.
    TRANSPORTED_BY = "TRANSPORTED_BY"  # Metabolite -> Transporter (uptake, NOT signal transduction)
    REGULATES = "REGULATES"            # TranscriptionFactor -> Pathway|Outcome (gene-expression executor)
    SUPPRESSES = "SUPPRESSES"          # Metabolite -> Microbe (taxon growth-suppression; split from INHIBITS)
    CONVERTED_TO = "CONVERTED_TO"      # Metabolite -> Metabolite (substrate -> product; carries the CONVERTS/CATALYZES substrate)
    # --- Domino-A ontology completion (T12, 2026-07-01) ---------------------------------------------
    # Two lanes the grammar previously could not express (see ALLOWED_EDGES below). ADMISSIBLE-grammar
    # only — nothing PRODUCES these until T9 wires a PAIR_CONFIG entry + a consumption-verb detector,
    # so adding them is inert / $0 (positive enumeration of what is admissible, not what is extracted).
    CROSS_FEEDS = "CROSS_FEEDS"        # Microbe -> Microbe (metabolic jointness / cross-feeding guild)
    CONSUMES = "CONSUMES"              # Microbe -> Metabolite (uptake/consumption; row-14 Roseburia consumes lactate)
    # A receptor does NOT *synthesize* a cytokine (that is PRODUCES = literal chemical synthesis,
    # reserved for Microbe->Metabolite); its signaling INDUCES cytokine expression. Split out of the
    # PRODUCES overload so the verb-class matches the mechanism — the same category of fix as
    # INHIBITS->Receptor -> ANTAGONIZES. Admits Receptor->Cytokine now; the direct Metabolite->Cytokine /
    # Microbe->Cytokine induction lanes are READY for this type but stay a documented V1 boundary
    INDUCES = "INDUCES"                # Receptor -> Cytokine (signaling induces the mediator; e.g. AhR -> IL-22)


# Grounding namespace(s) per node class; the first entry is the primary.
NODE_GROUNDING: dict[NodeClass, tuple[str, ...]] = {
    NodeClass.MICROBE: ("NCBITaxon", "UMLS"),
    NodeClass.METABOLITE: ("CHEBI", "HMDB", "LIPIDMAPS", "PUBCHEM"),
    NodeClass.RECEPTOR: ("UNIPROT", "GtoPdb", "HGNC"),
    NodeClass.PATHWAY: ("GO", "REACTOME", "WikiPathways"),
    NodeClass.OUTCOME: ("MONDO", "DOID", "HP"),
    # ChEBI, and a drug in the microbe-metabolism lane IS a chemical substrate, so ChEBI unifies it with
    # the Metabolite id-space (the spine's core). DrugBank/RxNorm kept as SECONDARY pharmacology
    # cross-refs. The declaration now matches reality (was DRUGBANK/RXNORM-only while every row is ChEBI).
    NodeClass.DRUG: ("CHEBI", "DRUGBANK", "RXNORM"),
    # V2 protein-role split — primary first. Enzymes are reaction-typed (EC) + ortholog-typed
    # (KEGG_KO) because a microbial enzyme like BSH is a function carried across many taxa; the
    NodeClass.ENZYME: ("EC", "KEGG_KO", "UNIPROT", "BRENDA"),
    NodeClass.TRANSPORTER: ("TCDB", "UNIPROT", "HGNC"),
    NodeClass.TRANSCRIPTION_FACTOR: ("UNIPROT", "GtoPdb", "JASPAR"),
    # Host co-metabolism (P2): the host organism, grounded like Microbe (Homo sapiens NCBITaxon:9606).
    NodeClass.HOST: ("NCBITaxon", "UMLS"),
    # Immune mediators ground to UniProt (the protein identity), like the Receptor side they signal to;
    # GtoPdb catalogs them as peptide ligands, HGNC as the gene. NEVER ChEBI — that WAS the mis-grounding
    # this lane fixes (grounding_namespace_ok enforces it).
    NodeClass.CYTOKINE: ("UNIPROT", "GtoPdb", "HGNC"),
    # Complexes are GO cellular_component terms ('NLRP3 inflammasome complex'). ComplexPortal is
    # the purpose-built resource and is declared SECONDARY, but note it is NOT in the mirror today
    # (measured 2026-08-05: ComplexPortal=0, HGNC=0, NCBIGene=0, GtoPdb=0 rows). Declaring a
    # namespace the mirror cannot serve is how NODE_GROUNDING drifted before — GtoPdb/HGNC are
    # declared on RECEPTOR above and neither has ever grounded a row, because GtoPdb was ingested
    # as surfaces RE-KEYED to UniProtKB ( the framing protocol #19). GO is the only live one here.
    NodeClass.COMPLEX: ("GO", "ComplexPortal"),
}


# The spine's edge grammar: the only admissible (src, type, dst) triples.
# An edge outside this set is an ontology-type error.
ALLOWED_EDGES: frozenset[tuple[NodeClass, EdgeType, NodeClass]] = frozenset(
    {
        (NodeClass.MICROBE, EdgeType.PRODUCES, NodeClass.METABOLITE),
        (NodeClass.MICROBE, EdgeType.CONVERTS, NodeClass.METABOLITE),
        # Substrate->product conversion (2026-06-24 direction review): CONVERTS/CATALYZES record only
        # the PRODUCT and drop the SUBSTRATE; this edge carries the lost half (primary->secondary bile
        # acid; cholesterol->coprostanol). Admissible-only ($0, no PAIR_CONFIG).
        (NodeClass.METABOLITE, EdgeType.CONVERTED_TO, NodeClass.METABOLITE),
        (NodeClass.METABOLITE, EdgeType.ACTIVATES, NodeClass.RECEPTOR),
        (NodeClass.METABOLITE, EdgeType.BINDS, NodeClass.RECEPTOR),
        # 2026-07-15 PHARMACOLOGY FIX: a RECEPTOR is blocked by an ANTAGONIST, never an "inhibitor"
        # (INHIBITS is reserved for Enzymes + Microbe growth). A sentence's "inhibits/blocks the receptor"
        # normalizes to ANTAGONIZES, which already covers antagonist + inverse-agonist. INHIBITS->Receptor
        # was a Task-1 category error (dropped); agonist=ACTIVATES, antagonist=ANTAGONIZES, neutral=BINDS.
        (NodeClass.METABOLITE, EdgeType.ANTAGONIZES, NodeClass.RECEPTOR),
        (NodeClass.RECEPTOR, EdgeType.TRIGGERS, NodeClass.PATHWAY),
        (NodeClass.RECEPTOR, EdgeType.MODULATES, NodeClass.PATHWAY),
        # Outcome lane — all ASSOCIATED_WITH triples (unsigned)
        (NodeClass.PATHWAY, EdgeType.ASSOCIATED_WITH, NodeClass.OUTCOME),
        (NodeClass.METABOLITE, EdgeType.ASSOCIATED_WITH, NodeClass.OUTCOME),
        (NodeClass.MICROBE, EdgeType.ASSOCIATED_WITH, NodeClass.OUTCOME),
        # Signed Microbe->Outcome (pre-existing)
        (NodeClass.MICROBE, EdgeType.POSITIVELY_ASSOCIATED_WITH, NodeClass.OUTCOME),
        (NodeClass.MICROBE, EdgeType.NEGATIVELY_ASSOCIATED_WITH, NodeClass.OUTCOME),
        # Task 2: signed Metabolite->Outcome (new)
        (NodeClass.METABOLITE, EdgeType.POSITIVELY_ASSOCIATED_WITH, NodeClass.OUTCOME),
        (NodeClass.METABOLITE, EdgeType.NEGATIVELY_ASSOCIATED_WITH, NodeClass.OUTCOME),
        # 2026-07-10: Receptor->Outcome DIRECT phenotype (the FXR->NASH pattern — a paper names a host
        # receptor + a disease with no intermediate pathway stated; previously inexpressible without
        # fabricating a Pathway node (gate violation) or dropping the receptor). Signed menu mirrors
        # Metabolite->Outcome; the entailment gate auto-covers it (ENTAILMENT_LANES keys on dst=OUTCOME).
        # Grounds cleanly (Receptor->UniProt/GtoPdb, Outcome->MONDO/DOID). Mirrored in lean4/Spine.lean.
        (NodeClass.RECEPTOR, EdgeType.ASSOCIATED_WITH, NodeClass.OUTCOME),
        (NodeClass.RECEPTOR, EdgeType.POSITIVELY_ASSOCIATED_WITH, NodeClass.OUTCOME),
        (NodeClass.RECEPTOR, EdgeType.NEGATIVELY_ASSOCIATED_WITH, NodeClass.OUTCOME),
        # --- Complex -> Outcome (2026-08-05, external-expert evidence) -------------------------
        # These three triples are a RE-TYPING of edges the bake already produces, not a new lane.
        # 2,212 served Receptor endpoints are immediately followed by 'inflammasome|complex' in
        # their own sentence; today they are emitted as Receptor->Outcome. After the mirror fix
        # they resolve to Complex->Outcome and keep the SAME edge_type, the SAME sentence and the
        # SAME provenance. No PAIR_CONFIG entry and no new Stage-B call is required for them.
        # Deliberately NOT added, so this stays a positive enumeration of what we produce:
        #   Metabolite -ACTIVATES-> Complex   (real biology — metabolites activate NLRP3 — but no
        #                                      edge in the current bake resolves to it, so adding
        #                                      it would be admissible-not-produced)
        #   Complex    -TRIGGERS->  Pathway   (same reason)
        (NodeClass.COMPLEX, EdgeType.ASSOCIATED_WITH, NodeClass.OUTCOME),
        (NodeClass.COMPLEX, EdgeType.POSITIVELY_ASSOCIATED_WITH, NodeClass.OUTCOME),
        (NodeClass.COMPLEX, EdgeType.NEGATIVELY_ASSOCIATED_WITH, NodeClass.OUTCOME),
        # figure-verified quantitative correlation (numeric-claim gate only):
        (NodeClass.METABOLITE, EdgeType.CORRELATES_WITH, NodeClass.OUTCOME),
        (NodeClass.MICROBE, EdgeType.CORRELATES_WITH, NodeClass.OUTCOME),
        # Task 3: pharmacomicrobiomics Drug lane (Microbe acts ON Drug — drug metabolism)
        (NodeClass.MICROBE, EdgeType.METABOLIZES, NodeClass.DRUG),
        (NodeClass.MICROBE, EdgeType.INACTIVATES, NodeClass.DRUG),
        # : active drug-intervention lane (Drug acts ON Microbe) — signed-causal.
        # INHIBITS (deplete) + PROMOTES (enrich) are distinct: drug-induced taxon enrichment
        # (metformin->Akkermansia) is mechanism-of-action, not noise; MODULATES is the residual.
        (NodeClass.DRUG, EdgeType.INHIBITS, NodeClass.MICROBE),
        (NodeClass.DRUG, EdgeType.PROMOTES, NodeClass.MICROBE),
        (NodeClass.DRUG, EdgeType.MODULATES, NodeClass.MICROBE),
        # Admissibility is NOT extraction: a lane goes live only when its (src,dst) is added to
        # spine_relation.PAIR_CONFIG (+ a NER lexicon). None of these are in PAIR_CONFIG yet, so
        # this is $0 / zero-extraction grammar — positive enumeration of what is ADMISSIBLE;
        #
        # N5 fix — reify the opaque Microbe-PRODUCES->Metabolite edge through its catalyst:
        (NodeClass.MICROBE, EdgeType.ENCODES, NodeClass.ENZYME),
        (NodeClass.ENZYME, EdgeType.CATALYZES, NodeClass.METABOLITE),
        # Host co-metabolism (audit 2026-06-23, P2): the HOST encodes the finishing enzyme that
        # completes a microbial precursor into the bioactive co-metabolite (FMO3: TMA->TMAO;
        # SULT1A1: indole->indoxyl sulfate). Reuses Enzyme-CATALYZES->Metabolite for the catalytic
        # step, so the full biogenesis reads Microbe-PRODUCES->precursor, Host-ENCODES->enzyme,
        # Enzyme-CATALYZES->final. Admissible-grammar only (no PAIR_CONFIG/lexicon yet -> $0).
        (NodeClass.HOST, EdgeType.ENCODES, NodeClass.ENZYME),
        # N2 fix — a carrier moves a molecule across a membrane; it is NOT a signaling receptor and
        # (by deliberate omission) NEVER reaches a Pathway. Uptake only:
        (NodeClass.METABOLITE, EdgeType.TRANSPORTED_BY, NodeClass.TRANSPORTER),
        # The four TF lane triples that stood here are REMOVED. They were admitted "for schema
        # coherence" and no bake ever produced one, so the grammar was asserting a capability the
        # pipeline did not have — the doc-code drift this project keeps paying for, in the ontology
        # itself.
        #
        # What the measurement says (an internal audit artifact + frame check):
        #   * mirror holds 1,441 TranscriptionFactor accessions; 1,379 are TF-ONLY.
        #   * of the accessions that actually FIRE in the 10.4M-row pool, there are 56 — and ALL 56
        #     are dual-labelled Receptors. TF-only rows in the pool: 0.
        #   * so TF contributes NO accession that is not already served as a Receptor: no new
        #     vocabulary, no new grounding, no reachable new connection.
        # The edge-level NEW_CONNECTION=0 result is a STRUCTURAL zero and is NOT the evidence —
        # every accession that can trigger a TF lane also satisfies the Receptor lane on the same
        # row, so that frame could not have returned anything else. The vocabulary count above is
        # the finding, and it is a number the frame could have falsified.
        #
        # What replaces the lane: the facet that already existed. Nuclear receptors (PPARγ/FXR/AhR)
        # carry :TranscriptionFactor as a Neo4j MULTI-LABEL on the Receptor node (see the NodeClass
        # comment above), which is where the moonlighting identity belongs — one protein, one node,
        # two facets. Signal-dependent TFs (NF-κB/STAT3/Nrf2) remain OUT of V1 as super-nodes.
        #
        # STILL OPEN, and NOT decided by this removal: 5,703 distinct (src,dst) pairs would carry a
        # second, differently-typed edge (REGULATES vs MODULATES). Whether REGULATES is separately
        # assertable is a RELATION-TYPE question; re-admitting the grammar requires answering it,
        # plus the positive allow-list of named executors the old comment demanded and never got.
        # --- Colonization resistance, the project documentation → Research Scope) ----------
        # A microbial metabolite can SUPPRESS a taxon: secondary bile acids (DCA/LCA) inhibit
        # Clostridioides difficile spore germination / outgrowth — the CDI colonization-resistance
        # mechanism. This is the signed-causal Metabolite->Microbe counterpart to the existing
        # Drug->Microbe intervention lane; text-evidence only. Admissibility for the V1 CDI lane —
        # no PAIR_CONFIG entry yet, so it is $0 / zero-extraction until a teacher prompt is wired.
        # 2026-06-24 direction review: split from INHIBITS into its OWN EdgeType (SUPPRESSES) so a
        # taxon growth-suppression edge is not disambiguated only by dst class from receptor antagonism.
        (NodeClass.METABOLITE, EdgeType.SUPPRESSES, NodeClass.MICROBE),
        # --- Domino-A: missing lanes (T12, 2026-07-01) — admissible grammar only ($0, no PAIR_CONFIG) ---
        # CROSS_FEEDS (Microbe->Microbe): metabolic jointness — one taxon's product is another's
        # substrate (Bifidobacterium acetate -> Faecalibacterium butyrate). The Microbe<->Microbe lane
        # the grammar previously lacked, so a cross-feeding guild could only be forced into a mis-typed
        # binary edge. Stored DIRECTED (producer -> cross-feeder) even though the biology is a mutualism;
        # a symmetric read is a query-time concern, not a second stored edge.
        (NodeClass.MICROBE, EdgeType.CROSS_FEEDS, NodeClass.MICROBE),
        # CONSUMES (Microbe->Metabolite): a taxon takes UP / consumes a metabolite (row-14 Roseburia
        # consumes lactate) — the uptake counterpart to PRODUCES. Without its own type, consumption was
        # mis-asserted as a backwards PRODUCES (wrong direction of matter flow). Distinct dst-shared key
        # with PRODUCES/CONVERTS; T9 adds the consumption-verb detector so the teacher can emit it.
        (NodeClass.MICROBE, EdgeType.CONSUMES, NodeClass.METABOLITE),
        # INHIBITS (Metabolite->Enzyme): the HDAC arm — butyrate inhibits histone deacetylase; a
        # metabolite acting on an ENZYME, mechanistically distinct from the Metabolite->Receptor
        # antagonism INHIBITS already covers. dst class disambiguates the two arms of one EdgeType.
        (NodeClass.METABOLITE, EdgeType.INHIBITS, NodeClass.ENZYME),
        # 2026-07-09 (no-V2 scope I2): the ACTIVATES/MODULATES enzyme arms — imidazole propionate
        # ACTIVATES p38gamma -> insulin resistance (Koh 2018 PMID 30340040). dst=ENZYME disambiguates
        # from the Metabolite->Receptor arm. Mirrored in lean4/Spine.lean `allowed`.
        (NodeClass.METABOLITE, EdgeType.ACTIVATES, NodeClass.ENZYME),
        (NodeClass.METABOLITE, EdgeType.MODULATES, NodeClass.ENZYME),
        # --- Immune-mediator (Cytokine) lane — the metabolite->receptor->CYTOKINE->outcome
        # motif a receptor-only spine could not express.
        # Schema only: no PAIR_CONFIG/lexicon yet, so this is $0 / zero-extraction until wired.
        #
        # OUTPUT side — a receptor's activation INDUCES the cytokine (indole->AhR->IL-22). 2026-07-15
        # reserved for literal Microbe->Metabolite synthesis) — it is its own INDUCES EdgeType, the same
        # verb-class correction as INHIBITS->Receptor -> ANTAGONIZES. Direct Metabolite/Microbe->Cytokine
        # INDUCTION (no named receptor) is a DELIBERATE V1 boundary: INDUCES is now READY for it, but the
        # (Metabolite,INDUCES,Cytokine)/(Microbe,INDUCES,Cytokine) triples are NOT admitted until a named
        (NodeClass.RECEPTOR, EdgeType.INDUCES, NodeClass.CYTOKINE),
        # LIGAND side — the mediator acts on its own receptor (IL-10->IL-10R->STAT3), structurally
        # identical to the Metabolite->Receptor ligand edges: agonist=ACTIVATES, neutral=BINDS,
        # antagonist=ANTAGONIZES. NO INHIBITS — a receptor is antagonized, not inhibited.
        (NodeClass.CYTOKINE, EdgeType.ACTIVATES, NodeClass.RECEPTOR),
        (NodeClass.CYTOKINE, EdgeType.BINDS, NodeClass.RECEPTOR),
        (NodeClass.CYTOKINE, EdgeType.ANTAGONIZES, NodeClass.RECEPTOR),
        # OUTCOME side — cytokine<->disease association (TNF-a->IBD; IL-10->protection). Mirrors the
        # Metabolite/Receptor->Outcome menu (unsigned + signed).
        (NodeClass.CYTOKINE, EdgeType.ASSOCIATED_WITH, NodeClass.OUTCOME),
        (NodeClass.CYTOKINE, EdgeType.POSITIVELY_ASSOCIATED_WITH, NodeClass.OUTCOME),
        (NodeClass.CYTOKINE, EdgeType.NEGATIVELY_ASSOCIATED_WITH, NodeClass.OUTCOME),
    }
)


class OntologyError(ValueError):
    """Raised when an edge violates the spine grammar or provenance contract."""


@dataclass(frozen=True)
class SpineNode:
    node_id: str  # canonical id; ideally a grounded CURIE (e.g. "CHEBI:17968")
    node_class: NodeClass
    name: str  # surface form
    grounding: Optional[str] = None  # resolved CURIE; None until grounded


@dataclass(frozen=True)
class SpineEntitySpan:
    """A typed surface-form mention of a spine node detected in a source sentence.

    The provenance contract is positional: ``text`` is the verbatim substring at
    ``[start:end]`` of the sentence it came from, so ``sentence[start:end] == text``
    always holds — this is what makes dictionary NER provenance-safe. ``grounding``
    is the resolved CURIE (e.g. "CHEBI:17968") or ``None`` until the stage-8
    grounding adapter runs; the NER never injects an unverified id.
"""

    text: str  # verbatim matched substring (provenance)
    start: int  # char offset into the source sentence
    end: int
    node_class: NodeClass
    canonical: str  # lexicon canonical name for the matched entity
    grounding: Optional[str] = None  # resolved CURIE; None until grounded (stage 8)
    matched_synonym: Optional[str] = None  # normalized lexicon surface form that matched
    score: float = 1.0  # 1.0 for an exact dictionary match


@dataclass(frozen=True)
class SpineEdge:
    src: SpineNode
    edge_type: EdgeType
    dst: SpineNode
    pmid: str  # provenance — REQUIRED
    sentence: str  # verbatim source sentence span — REQUIRED
    confidence: float = 0.0
    figure_id: Optional[str] = None  # only for CORRELATES_WITH
    r_value: Optional[float] = None  # only for CORRELATES_WITH
    # P2 (citation provenance, 2026-06-24): is the SOURCE SENTENCE the citing paper's OWN finding
    # ("primary"), or an ATTRIBUTED restatement of another paper's finding ("secondary")? A secondary
    # sentence is TEXT-traceable (PMID + verbatim span) but NOT EVIDENCE-traceable — the stamped PMID
    # is the citing paper, not the evidence origin. Set from src.citation_attribution; kept distinct so
    # attributed claims can be flagged/separated and never inflate corroboration. Defaults "primary".
    provenance: str = "primary"  # "primary" | "secondary"
    # P1.2 (sentence->paper fidelity, 2026-06-29): content anchor for the verbatim sentence.
    # ``sentence_sha1`` is the SHA-1 of the exact sentence bytes (set at emit); a drifted cited span
    # no longer matches and is rejected by ``validate_edge``. ``doc_version`` is the optional JATS
    # document version the span was split from (None until the fetch records it). Together they let a
    # future construction-time gate re-fetch the named JATS and assert the span is present + hashes equal.
    sentence_sha1: Optional[str] = None
    doc_version: Optional[str] = None
    # Organism / evidence-context metadata. A nullable, UNORDERED set of MeSH-derived
    # model-system tags ({"Human", "Animal", "Mouse", "Rat", "In vitro", ...}) answering "what system
    # produced this claim?" — the UNION over the edge's supporting papers (src.evidence_level.
    # model_system_tags / edge_model_systems), computed POST-HOC from each paper's MeSH check-tags,
    # NEVER at extraction (None until a MeSH-tagging pass fills it). It is DESCRIPTIVE metadata: it does
    # NOT gate, filter, or rank edges. A ``frozenset`` deliberately — unordered, so no credibility tier is
    # even representable (human is not "better" than mouse; a translational study is BOTH). The retired
    # ``assay_tier`` stays retired; ordering/ranking of evidence lives ONLY in study_quality.py. Serialize
    # to a sorted list at the wire boundary (see scripts/tag_edges_evidence.py) — the sort is for stable
    # output, NOT a ranking. Coverage is ~48.6% of pool edges (nullable by design where MeSH is absent).
    model_systems: Optional[frozenset[str]] = None
    # BUILD PROVENANCE — which VOCABULARY GENERATION produced this edge. Nullable and
    # stamped at emit, exactly like ``doc_version`` above; no extraction-time support is required
    # because a vocabulary version is a property of the RUN, not of the sentence.
    #
    # Why edge-scoped and not just a run manifest: ``src/run_manifest.py`` records one manifest per
    # execution, on disk. It does NOT travel into Neo4j. Once edges from several runs coexist in one
    # graph, only a field on the edge can answer "which mirror/automaton produced THIS edge" — which
    # is what diffing and supersession need. ``run_manifest_id`` is the pointer back into the full
    # record, so the two are complementary rather than redundant.
    #
    # This must be stamped before the a* BAKE. The bake IS the emit; edges written without it can
    # never be retro-attributed, and the diff/supersede capability is lost permanently.
    vocab_version: Optional[str] = None        # e.g. "mirror_v19+automaton_v25"
    gate_stack_version: Optional[str] = None   # e.g. "v23-stack:spec+clause+classgate"
    run_manifest_id: Optional[str] = None      # -> artifacts/run_manifests/<stage>_<run_id>.json

    # The biological context the relation DEPENDS ON — a host state (germ-free, obese), a model
    # system (in vitro, gnotobiotic mouse), an intervention/dose, or a physiological condition
    # (hypoxia, fasting). Nullable and stamped at emit, exactly like ``doc_version`` above: no
    # extraction-time support is required for the FIELD to exist, so it is safe to add before the
    # producer lands. ``condition_kind`` is the controlled facet over the free-text span.
    #
    # ``condition`` must be a verbatim span of ``sentence`` — enforced in ``validate_edge``.
    # That one check is the whole reason this field is admissible on a provenance-gated graph.
    # Without it, `condition` is the only field on SpineEdge that would be unfalsifiable LLM prose:
    # every other field is either a CURIE (checkable against an ontology), a PMID, or the verbatim
    # sentence itself. A paraphrased condition ("under low-oxygen conditions" for a sentence that
    # said "anaerobically") reads as evidence and is not.
    #
    # The cue screen was dropped, deliberately. The recorded 5.35% deterministic cue
    # screen has no surviving implementation, so its recall could never be measured on the
    # removes an unmeasurable recall risk. Do NOT re-introduce a cue gate here without measuring
    # BOTH arms on the gate that actually ships.
    condition: Optional[str] = None            # VERBATIM span of `sentence`, or None
    condition_kind: Optional[str] = None       # host_state | model_system | intervention | physiological

    # Two mirror-image ternary losses, one fix. A chemical transformation is ternary —
    # (agent, substrate, product) — but every SpineEdge is binary, so each conversion lane drops a
    # DIFFERENT third participant:
    #
    #   Metabolite-CONVERTED_TO->Metabolite   has substrate + product, loses the AGENT
    #   Microbe-CONVERTS->Metabolite          has agent + product,     loses the SUBSTRATE
    #
    # Recovering either by joining after the fact does not work: the product-join on CONVERTED_TO
    # measured a mean 42.45-way agent ambiguity and the co-sentence join resolved 0/10.
    # Measured EXPOSURE for the A* bake: `metabolic_direction` fires CONVERTS on 8,915 / 604,565 =
    # 1.47% of pool Microbe->Metabolite candidates (upper bound; pass-2 can type fewer, never more).
    # Small — but a bake writes these edges permanently, and 30 lines now beats a re-bake later.
    # Both nullable, both stamped at emit, no extraction change required for the field to exist.
    agent: Optional[str] = None                # the converting organism/enzyme (CONVERTED_TO lane)
    substrate: Optional[str] = None            # the consumed substrate (CONVERTS lane)

    @property
    def triple(self) -> tuple[NodeClass, EdgeType, NodeClass]:
        return (self.src.node_class, self.edge_type, self.dst.node_class)


# Controlled facet for `SpineEdge.condition_kind`. Positive-system enumeration: these four are the
# categories the 2026-07-16 condition survey found; anything else must be added here deliberately,
# not invented by a model at pass-2. The free-text `condition` span carries the specifics.
CONDITION_KINDS: frozenset[str] = frozenset(
    {"host_state", "model_system", "intervention", "physiological"}
)


def edge_grammar_ok(
    src_class: NodeClass, edge_type: EdgeType, dst_class: NodeClass
) -> bool:
    return (src_class, edge_type, dst_class) in ALLOWED_EDGES


# Namespace-prefix aliases -> the canonical token used in NODE_GROUNDING (matched case-insensitively).
_NAMESPACE_ALIASES = {"UNIPROTKB": "UNIPROT"}


def grounding_namespace_ok(node_class: NodeClass, grounding: str) -> bool:
    """True iff ``grounding``'s CURIE namespace is admitted for ``node_class`` in ``NODE_GROUNDING``.

    The invariant ``NODE_GROUNDING`` declared but nothing enforced (Q4, 2026-07-15): the declared
    namespaces are load-bearing — a grounded CURIE whose prefix is NOT allow-listed on its class is a
    mis-grounding. The Cytokine lane exists precisely because ~9,803 cytokines were grounded to ChEBI,
    which this predicate rejects (``grounding_namespace_ok(CYTOKINE, "CHEBI:...")`` is False). Prefix
    match is case-insensitive with a small alias map (``UniProtKB`` -> ``UNIPROT``). Returns False for an
    empty or prefix-less string. Inert until wired into a grounding gate (build-time enforcement is the
    ``test_grounding_namespace_ok_*`` CI check today).
"""
    if not grounding or ":" not in grounding:
        return False
    prefix = grounding.split(":", 1)[0].strip().upper()
    prefix = _NAMESPACE_ALIASES.get(prefix, prefix)
    return prefix in {ns.upper() for ns in NODE_GROUNDING.get(node_class, ())}


def validate_edge(edge: SpineEdge) -> None:
    """Raise ``OntologyError`` if the edge violates grammar or provenance.

    Both gates are load-bearing:
      1. grammar — the (src, type, dst) triple must be in ``ALLOWED_EDGES``.
      2. provenance — PMID + a non-empty verbatim sentence must be present.
    ``CORRELATES_WITH`` additionally requires a ``figure_id`` (figure-derived only).
"""
    if not edge_grammar_ok(edge.src.node_class, edge.edge_type, edge.dst.node_class):
        raise OntologyError(
            f"illegal edge {edge.src.node_class.value} "
            f"-[{edge.edge_type.value}]-> {edge.dst.node_class.value}"
        )
    # 3. NODE-CLASS / NAMESPACE INVARIANT — organisms ground to NCBITaxon, diseases to
    #    DOID/MONDO/HP, and so on per NODE_GROUNDING.
    #
    # DECLARED-NOT-WIRED #9, FOUND 2026-08-10. `NODE_GROUNDING` has been declared since the
    # ontology was written and `grounding_namespace_ok` has existed, been documented as the
    # enforcer ("NEVER ChEBI — that WAS the mis-grounding this lane fixes
    # (grounding_namespace_ok enforces it)") and been unit-tested — while **`validate_edge` never
    # called it**. Its only production reader was `scripts/build_mirror_v14.py`, a one-off
    # migration. So the invariant was enforced at mirror-BUILD time for one historical rebuild and
    # nowhere on the live edge path: an edge whose endpoint carried a namespace its class does not
    # admit would validate clean. Exactly the shape the project documentation catalogues — correct code that
    # nothing calls, invisible to review because the code was right and the CALL was missing.
    #
    # Safe to turn on, measured before wiring: **0 of 12,140** served nodes violate it
    # (an internal audit artifact). Reported as 0/12,140 rather than "clean" —
    # Wilson upper bound ~0.03%.
    #
    # And it would **NOT** Have caught the `vibrio cholerae` DEFECT. State that plainly, because
    # wiring this in response to that bug and implying it fixes it would be the more damaging
    # error. There the node was `Outcome` grounded `DOID:1498`, and DOID **is** admitted for
    # Outcome — the namespace was valid and the SURFACE was an organism name. That class of defect
    # is surface-level, sentence-dependent, and is handled by
    # `data/organism_outcome_collisions.json` + `tests/test_organism_outcome_collisions.py`.
    # This check closes a different, real hole: a class/namespace mismatch, e.g. a Cytokine
    # grounded to ChEBI.
    for role, node in (("src", edge.src), ("dst", edge.dst)):
        if node.grounding and not grounding_namespace_ok(node.node_class, node.grounding):
            raise OntologyError(
                f"edge {role} {node.name!r} is typed {node.node_class.value} but grounds to "
                f"{node.grounding!r}, whose namespace is not admitted for that class "
                f"(NODE_GROUNDING permits {NODE_GROUNDING.get(node.node_class, ())})")
    # 4. TAUTOLOGICAL SELF-ASSOCIATION — an entity cannot be associated with itself.
    #
    #     Pathway 'arrhythmogenic right ventricular cardiomyopathy' [WikiPathways:WP2118]
    #       -ASSOCIATED_WITH-> Outcome 'arvc' [DOID:0050431]
    # Both endpoints denote the SAME DISEASE. The edge carries a real PMID, a real verbatim
    # sentence and a valid SHA-1, so every provenance check passes on a claim with no content.
    #
    # ROOT CAUSE, and it is upstream of us: **WikiPathways and GO contain disease-NAMED entries**
    # (`bladder cancer` WP2828, `fanconi anemia` WP5465, `cholestasis` WP5238, `hypersensitivity`
    # GO:0002524). A disease surface therefore has a legitimate Pathway-class grounding AND a
    # legitimate Outcome-class grounding. Neither binding is individually wrong — which is exactly
    # why no grounding gate catches this. The defect only exists at the PAIR level, and
    # `the project documentation` §7 already records that Tier-2 is a per-endpoint validator that "structurally
    # cannot reject a pair whose endpoints are individually valid but jointly nonsense". This is
    # the cheapest decidable member of that class.
    #
    # Why this is an ontology rule and not a mirror deny. Denying `bladder cancer ->
    # WikiPathways:WP2828` would delete a REAL pathway map that legitimately carries that name.
    # The identifier is fine; pairing it with its own disease is not. So the check belongs on the
    # EDGE, where the tautology actually lives.
    #
    # Measured before shipping: 14 served edges assert `src.name == dst.name` across a class
    # boundary, and 130 Pathway->Outcome edges (0.75% of 17,290) have a disease-shaped Pathway
    # names differ (`arrhythmogenic right ventricular cardiomyopathy` vs `arvc`), so exact-name
    # matching misses every abbreviation-linked pair. The true population is larger by an unknown
    # amount, which is why this raises on what it CAN decide and the project documentation carries the
    # residual rather than the docstring implying coverage it does not have.
    _sn = (edge.src.name or "").strip().lower()
    _dn = (edge.dst.name or "").strip().lower()
    if _sn and _sn == _dn:
        raise OntologyError(
            f"tautological self-association: {edge.src.node_class.value} {edge.src.name!r} "
            f"-[{edge.edge_type.value}]-> {edge.dst.node_class.value} {edge.dst.name!r} — both "
            f"endpoints name the same concept ({edge.src.grounding} / {edge.dst.grounding}); an "
            f"entity cannot be associated with itself")
    if edge.src.grounding and edge.src.grounding == edge.dst.grounding:
        raise OntologyError(
            f"tautological self-association: both endpoints carry {edge.src.grounding!r}")
    if not edge.pmid or not str(edge.pmid).strip():
        raise OntologyError("edge missing PMID provenance")
    if not edge.sentence or not edge.sentence.strip():
        raise OntologyError("edge missing verbatim source sentence")
    # P1.2 sentence->paper fidelity: when a content anchor is present it MUST match the sentence, so a
    # silently-drifted cited span fails loud instead of riding through with a real PMID. Absent anchor
    # (sentence_sha1 is None) is backward-compatible — the check is a no-op until the anchor is stamped.
    if edge.sentence_sha1 and not sentence_matches_sha1(edge.sentence, edge.sentence_sha1):
        raise OntologyError("edge sentence does not match its sentence_sha1 anchor (provenance drift)")
    if edge.edge_type is EdgeType.CORRELATES_WITH and not edge.figure_id:
        raise OntologyError("CORRELATES_WITH requires a figure_id (figure-derived only)")
    if edge.provenance not in ("primary", "cited_proxy", "secondary"):
        raise OntologyError(
            f"edge provenance must be 'primary', 'cited_proxy', or 'secondary', got {edge.provenance!r}"
        )
    # Condition verbatim-span gate. `condition` is free text produced by an LLM at
    # pass-2; unlike every other field on this edge it has no ontology to check it against. The
    # verbatim-span requirement is the substitute: a condition that is not literally present in the
    # cited sentence is a paraphrase or an invention, and on a provenance-gated graph those are the
    # same thing. Absent condition (None) is a no-op, so this is backward-compatible with every
    # edge written before the field existed.
    if edge.condition is not None:
        if not edge.condition.strip():
            raise OntologyError("edge condition must be a non-empty verbatim span, or None")
        if edge.condition not in (edge.sentence or ""):
            raise OntologyError(
                f"edge condition is not a verbatim span of its sentence: {edge.condition!r}"
            )
    if edge.condition_kind is not None and edge.condition_kind not in CONDITION_KINDS:
        raise OntologyError(
            f"edge condition_kind must be one of {sorted(CONDITION_KINDS)}, got {edge.condition_kind!r}"
        )
    if edge.condition_kind is not None and edge.condition is None:
        raise OntologyError("edge condition_kind set without a condition span")
    # AGENT / SUBSTRATE — same rule, same reason: both name a participant the sentence must
    # actually mention, and neither is checkable any other way.
    for field, value in (("agent", edge.agent), ("substrate", edge.substrate)):
        if value is None:
            continue
        if not value.strip():
            raise OntologyError(f"edge {field} must be a non-empty verbatim span, or None")
        if value not in (edge.sentence or ""):
            raise OntologyError(
                f"edge {field} is not a verbatim span of its sentence: {value!r}"
            )


# --- Biolink interop layer ---------------------------------------------------------
# We keep our microbiome-specific vocabulary as the INTERNAL traversal language and emit a Biolink
# projection only at the EXPORT boundary. This is dual-mapping, and it is precedent-backed rather
# than merely reasoned: OptimusKG (Zitnik lab, arXiv 2604.27269) carries 23 pharmacological relation
# values that overlap ours almost 1:1 and deliberately does NOT express them as Biolink predicates —
# it maps the coarse edge to `physically interacts with` and keeps the real semantics in a native
# `relation` field, because Biolink cannot express them. Adopting Biolink names wholesale would
# collapse SEVEN of our types into `affects` and destroy the traversal ergonomics that are the
# product.
#
# Verified against biolink-model **v4.4.3** parsed from source. The structural lesson: Biolink moved
# SIGN out of predicate names into QUALIFIERS (`positively/negatively regulates` removed,
# `increases/decreases amount or activity of` deprecated, `binds` deprecated). Nine of our fourteen
# types encode direction in the label — the pattern Biolink retired and OptimusKG also retained.
#
# NOTE: a Biolink badge is NOT a correctness claim. OptimusKG maps GO-annotation edges to
# `biolink:regulates`, which Biolink defines as requiring a biologically evolved control mechanism —
# a cellular component does not regulate a gene. Conformance != semantics.
@dataclass(frozen=True)
class BiolinkTerm:
    """How one of our EdgeTypes projects into Biolink at the export boundary.

    ``predicate`` None means NO faithful Biolink predicate exists (stated explicitly rather than
    left absent). ``collision`` marks a term Biolink ALSO uses but with DIFFERENT semantics — the
    failure mode that silently corrupts interoperability, so it is flagged in data, not prose."""
    predicate: Optional[str]
    qualifiers: tuple = ()
    collision: bool = False
    note: str = ""


BIOLINK_MAPPING: dict = {
    # --- exact alignments: claim these ---
    EdgeType.PRODUCES: BiolinkTerm(
        "biolink:produces", note="RO:0003000; 'generated through the functioning of the material entity'."),
    EdgeType.CONVERTED_TO: BiolinkTerm(
        "biolink:has_metabolite",
        note="EXACT: 'the second one is derived from the first as a product of metabolism'."),
    EdgeType.CORRELATES_WITH: BiolinkTerm(
        "biolink:correlated_with",
        note="RO:0002610; ours is STRICTER (figure-verified quantitative only)."),
    # --- rename: the term we used is deprecated or wrong ---
    EdgeType.BINDS: BiolinkTerm(
        "biolink:directly_physically_interacts_with",
        note="`biolink:binds` carries deprecated:'true' in v4.4.3. Do not emit it."),
    EdgeType.TRIGGERS: BiolinkTerm(
        "biolink:regulates",
        note="Legitimate here: receptor->pathway IS an evolved control mechanism."),
    EdgeType.MODULATES: BiolinkTerm(
        "biolink:affects", note="`modulates` is not a Biolink predicate; affects is the canonical "
                                "direction-agnostic term. Readers may otherwise import the CHEMBL allosteric sense."),
    # --- reshape: sign/aspect must move into qualifiers, not the predicate name ---
    EdgeType.ACTIVATES: BiolinkTerm(
        "biolink:affects",
        (("object_aspect_qualifier", "activity"), ("object_direction_qualifier", "increased")),
        note="No agonist/activates predicate exists in Biolink."),
    EdgeType.ANTAGONIZES: BiolinkTerm(
        "biolink:affects",
        (("object_aspect_qualifier", "activity"), ("object_direction_qualifier", "decreased"))),
    EdgeType.INHIBITS: BiolinkTerm(
        "biolink:affects", (("object_direction_qualifier", "decreased"),),
        note="No `inhibits` predicate exists."),
    EdgeType.SUPPRESSES: BiolinkTerm(
        "biolink:affects", (("object_direction_qualifier", "decreased"),),
        note="Biolink explicitly bars `regulates` for exogenous chemicals acting on an organism."),
    EdgeType.INDUCES: BiolinkTerm(
        "biolink:affects",
        (("qualified_predicate", "causes"), ("object_aspect_qualifier", "expression"),
         ("object_direction_qualifier", "increased")),
        note="The canonical Biolink qualifier case."),
    # --- DANGEROUS COLLISIONS: same word, different meaning ---
    EdgeType.ASSOCIATED_WITH: BiolinkTerm(
        None, collision=True,
        note="DO NOT map to biolink:associated_with. Theirs is symmetric:true AND requires "
             "demonstrated statistical dependence; ours is DIRECTED and text-evidence — divergent on "
             "two axes. Emit as a Statement with knowledge_level=text_co_occurrence instead."),
    EdgeType.POSITIVELY_ASSOCIATED_WITH: BiolinkTerm(
        "biolink:associated_with_increased_likelihood_of", collision=True,
        note="NEVER biolink:correlated_with — 'was enriched in' does not meet Biolink's "
             "demonstrated-correlation bar."),
    EdgeType.NEGATIVELY_ASSOCIATED_WITH: BiolinkTerm(
        "biolink:associated_with_decreased_likelihood_of", collision=True,
        note="NEVER biolink:correlated_with; see the positive sibling."),
    # --- no faithful equivalent: stated, not omitted ---
    EdgeType.CONVERTS: BiolinkTerm(
        None, note="Biolink has no binary form: this is a TERNARY fact (microbe, substrate, product) "
                   "flattened to a binary edge, and the substrate is lost. Closest partial forms are "
                   "catalyzes / has_substrate. Reshape needed before export."),
}
# Every EdgeType not enumerated above still needs an explicit decision — filled defensively so the
# 'no silent drop at export' test is meaningful as the vocabulary grows.
for _et in EdgeType:
    BIOLINK_MAPPING.setdefault(_et, BiolinkTerm(
        None, note="No Biolink decision recorded yet — must be ruled before this type is exported."))


# --- The elastic-spine invariant ---------------------------------------------------
# What this graph IS, stated as an enforceable rule rather than left implicit.
#
# The pipeline enforces per-edge type safety (Node-Edge-Node), NOT completion of a linear
# Microbe->Metabolite->Receptor->Pathway->Outcome path. Nothing in ALLOWED_EDGES references a path;
# `four_hop`/`scfa_chain` are QUERY-time constructs in spine_graph_queries.py, and 11 of the 46
# admissible triples deliberately SKIP spine nodes. That elasticity is the design: a mechanism is
# often only known at coarse resolution, and forcing a fabricated intermediate would be worse than
# recording the coarse claim honestly.
#
# The discipline that keeps elasticity from becoming mush: Mechanistic maturity is encoded in the
# EDGE-TYPE VOCABULARY. A shortcut may be asserted, but only as an ASSOCIATION. A mechanistic verb
# spanning a skipped node would claim a mechanism the sentence cannot carry -- exactly the
# unfaithful-edge class the faithfulness gate exists to block, promoted to the schema level.
#
# Measured on the shipped grammar before this was written: adjacent edges 8 mechanistic / 1
# association; shortcut edges 0 mechanistic / 11 association. The invariant already HELD -- it was
# simply unenforced, so nothing stopped a future contributor adding (microbe, produces, outcome).
SPINE_ORDER: tuple[NodeClass, ...] = (
    NodeClass.MICROBE, NodeClass.METABOLITE, NodeClass.RECEPTOR,
    NodeClass.PATHWAY, NodeClass.OUTCOME,
)
_SPINE_INDEX: dict[NodeClass, int] = {c: i for i, c in enumerate(SPINE_ORDER)}

# Edge types that assert CO-OCCURRENCE / STATISTICAL DEPENDENCE rather than a mechanism. Only these
# may span a skipped spine node. Everything else in EdgeType is mechanistic by default -- a
# positive-system enumeration, so a NEW edge type is mechanistic (the restrictive reading) until
# someone deliberately lists it here.
ASSOCIATION_EDGE_TYPES: frozenset = frozenset({
    EdgeType.ASSOCIATED_WITH,
    EdgeType.POSITIVELY_ASSOCIATED_WITH,
    EdgeType.NEGATIVELY_ASSOCIATED_WITH,
    EdgeType.CORRELATES_WITH,
})


def mechanistic_shortcut_violations(edges=None) -> list:
    """Triples that assert a MECHANISM across a skipped spine node — the elastic-spine violation.

    Returns a sorted list of offending ``(src_class, edge_type, dst_class)``; empty means the
    grammar is clean. Defaults to the shipped ``ALLOWED_EDGES``.

    Scope is deliberately narrow. A triple is judged only when BOTH endpoints sit on the 5-node
    spine — the off-spine lanes (Cytokine, Enzyme, Drug, Transporter, Host, TranscriptionFactor)
    have no adjacency to violate and are exempt. Distance is ABSOLUTE, so a one-step reverse edge
    is legal: ``Metabolite-SUPPRESSES->Microbe`` walks the spine backwards and is real
    colonization-resistance biology. A same-class lane (``Metabolite-CONVERTED_TO->Metabolite``)
    has distance 0 and is not a shortcut at all."""
    offenders = []
    for src, edge_type, dst in (ALLOWED_EDGES if edges is None else edges):
        if src not in _SPINE_INDEX or dst not in _SPINE_INDEX:
            continue                                    # off-spine lane: no adjacency to violate
        if edge_type in ASSOCIATION_EDGE_TYPES:
            continue                                    # associations may span any gap
        if abs(_SPINE_INDEX[dst] - _SPINE_INDEX[src]) > 1:
            offenders.append((src, edge_type, dst))
    return sorted(offenders)


# Fail FAST at import: a contributor who adds a mechanistic shortcut breaks the build here rather
# than silently shipping an edge that overclaims. This is the hook-enforced form of the rule — a
# guardrail wired to nothing is inert.
_SHORTCUT_VIOLATIONS = mechanistic_shortcut_violations()
if _SHORTCUT_VIOLATIONS:  # pragma: no cover - defensive; the shipped grammar is clean
    raise OntologyError(
        "elastic-spine invariant violated — a MECHANISTIC edge type may not span a skipped spine "
        f"node (only {sorted(e.value for e in ASSOCIATION_EDGE_TYPES)} may): "
        + ", ".join(f"({s.value})-[{e.value}]->({d.value})" for s, e, d in _SHORTCUT_VIOLATIONS)
    )


class GroundingAdapter(Protocol):
    """Resolve a surface form to a grounded CURIE for a node class.

    Not yet wired to live services. Implementations return a CURIE string
    (e.g. "CHEBI:17968") or None if no confident match. The PoC pipeline carries
    surface forms + UMLS grounding; ChEBI/UniProt/GtoPdb/MONDO live lookups are
    the next implementation pass.
"""

    namespace: str

    def ground(self, surface_form: str, node_class: NodeClass) -> Optional[str]:
        ...
