# Data, grounding artifacts and licensing

**The code in this repository is MIT. The bulk data artifacts are not shipped with it, and this file
explains exactly why.** Two independent blockers apply, and either one alone is sufficient.

## 1. Licensing: the derived mirror is not MIT-redistributable

Measured directly from `artifacts/grounding/mirror_v22.sqlite` at export time (2,807,342 surface rows).

| Source | Rows | Share | Terms | Redistribution |
|---|---|---|---|---|
| NCBI Taxonomy | 1,272,165 | 45.32% | public domain (US Government) | free |
| HMDB | 717,010 | 25.54% | CC BY-NC 4.0 | NON-COMMERCIAL ONLY |
| ChEBI | 500,585 | 17.83% | CC BY 4.0 | free with attribution |
| MONDO | 88,719 | 3.16% | CC BY 4.0 | free with attribution |
| Gene Ontology | 79,709 | 2.84% | CC BY 4.0 | free with attribution |
| LIPID MAPS | 49,702 | 1.77% | CC BY 4.0 (verify per release) | attribution |
| Human Phenotype Ontology | 39,266 | 1.40% | HPO license (free, attribution) | attribution |
| Enzyme Commission / ExplorEnz | 22,819 | 0.81% | CC BY 4.0 | attribution |
| Disease Ontology | 12,441 | 0.44% | CC0 | free |
| UniProt | 11,933 | 0.43% | CC BY 4.0 | free with attribution |
| UniProt (re-keyed; see the GtoPdb note) | 9,380 | 0.33% | CC BY 4.0 / see note | CONDITIONAL |
| Reactome | 2,676 | 0.10% | CC0 | free |
| WikiPathways | 937 | 0.03% | CC0 | free |

Approximately **25.9%** of the mirror's surface rows sit behind terms that MIT cannot express.
Two encumbrances are live:

**HMDB, CC BY-NC 4.0.** HMDB is the second-largest source. Academic use and publication are fine;
commercial redistribution is not, and that cannot be patched after a release. Resolution: license
HMDB directly, or substitute ChEBI groundings for HMDB-only metabolites.

**GtoPdb / IUPHAR, ODbL plus CC BY-SA 4.0 (share-alike).** ODbL share-alike propagates to a derived
database, which would require the derived mirror to be released under ODbL -- a term MIT cannot
satisfy. Roughly 2,428 GtoPdb-derived surfaces are involved, about 56% of them recoverable from HGNC
instead.

**Why the GtoPdb rows cannot simply be filtered out.** The mirror schema is
`grounding(node_class, surface_lower, curie)` with **no source column**, so per-row license
provenance is only inferable from the CURIE prefix. GtoPdb was ingested with its surfaces **re-keyed
to `UniProtKB:`**, which is why searching the mirror for a `GtoPdb:` CURIE returns zero -- that zero
is what correct ingestion looks like, not evidence of absence. The GtoPdb-derived rows are therefore
indistinguishable from natively-UniProt rows after the fact. Separating them requires re-running
ingestion **with source tracking**, not a post-hoc filter.

## 2. Mechanics: the two bulk files exceed the remote's per-file limit

| Artifact | Size | Status |
|---|---|---|
| `artifacts/grounding/mirror_v22.sqlite` | 214 MB | over GitHub's 100 MB hard per-file limit |
| `artifacts/grounding/dumps/chebi.obo` | 248 MB | over GitHub's 100 MB hard per-file limit |

A push carrying either file is rejected by the remote regardless of licensing. Distributing them
would require Git LFS or an external release host, which is a separate decision from the license
question above.

## What runs without them

The serving backend degrades cleanly rather than failing:

- `app/backend/chebi_roles.py` returns empty indices when the ChEBI OBO dump is absent, so the
  chemical-role feature turns off.
- `app/backend/entity_resolution.py` fails open: a missing or unreadable mirror contributes nothing
  and the resolution cascade proceeds to its earlier behaviour.
- `app/backend/main.py` reports an explicit "not present on this host" message for optional
  precomputed analytics rather than raising.

`data/lane_precision.json` **is** required and **is** shipped: the backend reads it directly.

## How to obtain or rebuild the grounding layer

1. Download the primary sources yourself under their own terms: NCBI Taxonomy, ChEBI, MONDO, GO,
   LIPID MAPS, HPO, ExplorEnz, Disease Ontology, UniProt, Reactome, WikiPathways -- and HMDB and
   GtoPdb only if their terms fit your use.
2. Build the mirror with `scripts/build_grounding_mirror.py` (see also
   `scripts/build_mirror_v23.py`). Point the serving layer at the result with the `SANOMAP_MIRROR`
   environment variable.
3. Load a graph with `scripts/neo4j_load_spine.py`. Use `--dry-run` first; it validates schema,
   gates, aggregation and paper coverage without connecting.

## Extracted sentences

Each retained sentence is a short verbatim quotation from a cited PMID, kept so that provenance can
be checked per edge. Redistributing a full sentence corpus is a separate question from
redistributing graph structure, and it is not settled here.

## Attribution

Any data release built from the sources above must carry their attribution text. `NOTICE` holds the
per-source record.
