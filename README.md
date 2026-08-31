# the evidence graph

**A provenance-gated evidence graph over the microbe-host interface.**

The evidence graph assembles a knowledge graph across the human microbiome, mycobiome and metabolite-host
signalling axis in which **every edge is built from a source sentence and carries that sentence
verbatim, together with its PMID and a content hash**. The graph organises published biology; it
does not generate it.

    Microbe -> Metabolite/Ligand -> Host Receptor -> Pathway -> Outcome/Disease

The maintained deployment sits behind an identity proxy and is not publicly reachable;
the instructions below build the graph and serve it locally.

---

## Why sentence-level provenance

Most biomedical knowledge graphs are assembled by harmonising databases, and the evidence behind an
edge collapses to a source-database tag. The evidence graph runs relation extraction over source sentences and
keeps the sentence, so a multi-hop answer can be checked hop by hop against the text that stated it.

Sentence-level provenance is **not** novel on its own, and this repository does not claim it is.
MINERVA, SemMedDB/SemRep, GNBR, INDRA and EVEX all retain source sentences per assertion, and the
Biolink Model already defines `biolink:supporting_text` for exactly this purpose. Two things are
distinctive here, both narrow and both stated as scope rather than priority:

1. **The layer it is applied to.** Per-edge verbatim-sentence provenance is carried into the
   **receptor-typed mechanistic interior** between microbe and disease -- metabolite, enzyme,
   transporter, receptor, cytokine, pathway. Existing microbiome graphs do not type that interior;
   MINERVA, for instance, holds Microbe and Disease nodes and no metabolite or receptor layer at
   all.
2. **Enforcement rather than possession.** `validate_edge` in `src/spine_ontology.py` **raises**
   unless an edge's `condition` span appears verbatim in the cited sentence. The standard declares a
   field for supporting text; here the build fails without it.

---

## Architecture

### 1. The 8-tier causal spine

Node classes are pinned to fixed height planes, so the evidence structure is physically legible
instead of rendering as a hairball. The index is the layer, top to bottom
(`app/frontend/src/lib/spine.ts`):

    Microbe -> Enzyme -> Metabolite -> Transporter -> Receptor -> Cytokine -> Pathway -> Outcome

The stack shows how the evidence is **organised**. It is not a proven causal flow: each multi-hop
path is an evidence-backed hypothesis in which every individual edge is PMID-cited and no single
paper asserts the whole chain. The full ontology carries 12 node classes and 24 edge types
(`src/spine_ontology.py`).

### 2. The two-channel edge model

Measured on the served payload (`/api/graph/full`, 16,509 nodes / 162,159 edges), edges separate not
by how many planes they span but by **where they land**:

| Channel | Edges | Behaviour |
|---|---|---|
| **mechanistic** | 26,708 | 99.7% stay in the interior; 0.3% reach Outcome |
| **association** | 135,451 | 89.9% terminate on Outcome; 10.1% stay in the interior |

So the graph is a **ladder plus a fan**: a mechanistic interior that never reaches the clinical
endpoint, and association edges arriving at Outcome directly from five different depths
(Microbe 63,402, Metabolite 19,474, Pathway 17,290, Receptor 13,817, Cytokine 7,794). The renderer
uses its single per-link colour channel for this route distinction.

### 3. Verifiable provenance (the PMID receipt)

Every served edge carries:

- the **PMID** of the source paper,
- the **verbatim source sentence** the relation was extracted from,
- a **SHA-1** over that evidence,
- `vocab_version`, `gate_stack_version` and `run_manifest_id`, so an edge identifies the exact
  pipeline configuration that produced it.

Grounding follows an **exact-match-or-null** contract: a surface with no entry in the grounding
mirror mints no node rather than a guessed identifier.

### 4. The GraphRAG ask layer

`/api/ask/*` and `/api/ask/nl` (`app/backend/ask_nl.py`) let a natural-language question route over a
fixed set of graph tools. The language model **routes and narrates; it never sources**. Answers are
written from returned rows only, so the model cannot introduce an edge the graph does not hold, and
entity resolution is delegated to the graph -- an unresolvable name produces a refusal, not a guess.

---

## Measured per-lane precision

Rendered from `data/lane_precision.json`, which is the single source of truth the backend serves.
Instruments and sample sizes are recorded per lane in that file.

| Lane | Precision | n | 95% CI |
|---|---|---|---|
| Microbe -> Metabolite | 96.1% | 77 | [89.2, 98.7] |
| Microbe -> Enzyme | 91.8% | 73 | [83.2, 96.2] |
| Metabolite -> Enzyme | 89.7% | 58 | [79.2, 95.2] |
| Cytokine -> Outcome | 87.1% | 70 | [77.3, 93.1] |
| Metabolite -> Outcome | 78.6% | 42 | [64.1, 88.3] |
| Receptor <-> Cytokine | 67.7% | 65 | [55.6, 77.8] |
| Pathway -> Outcome | 82.7% | 75 | [72.6, 89.6] |
| Receptor -> Outcome | 72.0% | 75 | [61.0, 80.9] |
| Receptor -> Pathway | 72.0% | 75 | [61.0, 80.9] |
| Metabolite -> Receptor | 74.7% | 75 | [63.8, 83.1] |
| Enzyme -> Metabolite | 80.0% | 75 | [69.6, 87.5] |
| Residual micro-lanes (Cytokine<->Cytokine, Cytokine->Pathway, Metabolite->Cytokine) | 63.6% | 44 | not computed |
| Microbe -> Outcome | 90.7% | 75 | [82.0, 95.4] |

Read these as lane-specific. A single pooled precision figure would hide a spread from 63.6% to
96.1%.

## What this repository does not claim

- **`strength_tier` is a PMID support count, not a quality judgement.** `single` means "one PMID
  supports this edge". It does not mean weak or preliminary evidence. `strength_score` is
  corroboration count on a log scale; its intended experimental-design axis (`assay_tier`) is null
  on the currently served edges, so the formula collapses to its corroboration term. Neither field
  has been validated against an external outcome. Do not present either as a confidence measure.
- **Microbe -> Outcome is a coverage lane, not a novelty claim.** It is the largest single lane
  (63,402 edges) and it is also the layer prior microbiome graphs reached first; 92.9% of its
  microbes join to MINERVA on NCBITaxon. It is served because users ask direct microbe-disease
  questions, not because it is new.
- **There is no pair-level plausibility check.** Validation is per-endpoint, so it cannot reject a
  pair whose two endpoints are individually valid but jointly nonsensical.
- **Utility is unmeasured.** The ask layer answers cited multi-hop questions in about a second. No
  clinical task study has been run.

---

## Repository layout

    app/backend/        FastAPI serving layer, ask/GraphRAG routes, auth
    app/frontend/       React + Vite + three.js 3D spine explorer
    src/                extraction engine: NER, grounding, relation extraction, ontology, gates
    data/               hand-authored configuration, gate registries, lexicons, lane precision
    scripts/            Neo4j loaders, grounding-mirror builders, wiring sweep
    docs/               schema contract (SPINE_ONTOLOGY.md)

## Quickstart

Requires Docker, Python 3.10+ and Node 20+.

**1. Neo4j**

```bash
docker run -d --name evidence-graph-neo4j \
  -p 7474:7474 -p 7687:7687 \
  -e NEO4J_AUTH=neo4j/please-change-me \
  neo4j:5
```

**2. Backend**

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-serve.txt

export NEO4J_URI=neo4j://localhost:7687
export NEO4J_USER=neo4j
export NEO4J_PASSWORD=please-change-me
export GOOGLE_CLIENT_ID=""        # empty value disables the sign-in gate for local use

uvicorn app.backend.main:app --port 8078
```

`requirements-serve.txt` is the serving dependency set and is deliberately not `requirements.txt`
(the extraction pipeline's set, which pulls torch, transformers, spaCy and friends).

**3. Frontend**

```bash
cd app/frontend
npm install
EVIDENCE_GRAPH_DEV_API=http://127.0.0.1:8078 npm run dev     # dev server on :5273
```

For a production bundle, `npm run build` writes `app/frontend/dist/`, which the backend mounts and
serves directly -- so after a frontend change the bundle must be rebuilt for the change to be live.

**4. Graph data**

The Neo4j instance starts **empty**. `scripts/neo4j_load_spine.py` loads a verified-edge JSONL into
it, and `--dry-run` validates schema, gates, aggregation and paper coverage with no connection. The
built graph and the grounding mirror are **not redistributed in this repository** -- see `DATA.md`
for why and for how to rebuild them from primary sources. To explore the populated graph without
building it, use the live demo.

Optional environment variables: `EVIDENCE_GRAPH_MIRROR` (path to a grounding mirror SQLite file),
`GEMINI_API_KEY` or a user-supplied key for the ask layer, `ALLOWED_ORIGINS`, `REQUIRE_HTTPS`.
See `.env.example`.

## Data and licensing

Code is MIT (`LICENSE`). **The derived data artifacts are not covered by it**, because they are built
from third-party ontologies whose licenses travel with the derivative. `DATA.md` and `NOTICE` record
the measured source composition and the two live encumbrances (GtoPdb share-alike, HMDB
non-commercial). Read them before redistributing any data artifact.

## Authors

- **Junseong Lee** [1, 2]
- **Niranjan Kulkarni** [2]
- **Emma Skybova** [3, 4]
- **Victoria Kim** [2]
- **Jonathan Choi** [1]
- **Young-Tak Kim** [1]
- **Hyunji Kim** [1]
- **Synho Do** [1, 5, \*] *(Corresponding author: sdo@mgh.harvard.edu)*

*Author order for co-authors is provisional and will be finalized in the manuscript.*

### Affiliations

1. **Department of Radiology, Massachusetts General Hospital, Harvard Medical School**, Boston, MA, USA
2. **University of Illinois Urbana-Champaign**, Urbana, IL, USA
3. **Department of Surgery, Division of Surgical Sciences, Cancer Research Institute, Beth Israel Deaconess Medical Center, Harvard Medical School**, Boston, MA, USA
4. **Institute of Molecular Biomedicine, Faculty of Medicine, Comenius University**, Bratislava, Slovakia
5. **Kempner Institute for the Study of Natural and Artificial Intelligence, Harvard University**, Boston, MA, USA

## Citation

```bibtex
@software{evidence_graph2026,
  title  = {the evidence graph: a provenance-gated evidence graph over the microbe-host interface},
  author = {Lee, Junseong and Kulkarni, Niranjan and Skybova, Emma and Kim, Victoria and
            Choi, Jonathan and Kim, Young-Tak and Kim, Hyunji and Do, Synho},
  year   = {2026},
  url    = {https://github.com/MGH-LMIC/the evidence graph}
}
```

## License

MIT for code, see `LICENSE`. Data terms in `DATA.md` and `NOTICE`.
