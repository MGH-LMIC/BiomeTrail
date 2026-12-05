# Data, grounding artifacts and licensing

## Preprint release terms

BiomeTrail source code and project-authored prompt templates are MIT-licensed. The identifier-only structural topology in `data/preprint_v1/byok-v14.topology.jsonl.gz` is provided for **non-commercial academic research**, subject to applicable upstream database and ontology terms. Other uses of third-party material require the permissions specified by the source. The MIT grant and the preprint release manifest are available in this repository. [MIT license](LICENSE) · [Release manifest](manifests/byok-v14.json)

The export contains directed endpoint identifiers and classes, a relation type, retained PubMed identifiers, an edge-level attribution flag and an assertion support count. It does not distribute passages from publications, ontology definitions, synonym tables or copies of the input databases. The PMIDs identify the publications that should be consulted and cited for individual findings.

### Upstream sources and attribution

| Resource | Contribution and applicable terms |
| --- | --- |
| Human Metabolome Database (HMDB) | Chemical identifiers. HMDB releases its data under CC BY-NC 4.0, requires separate permission for commercial use of its data, including commercial redistribution, and requests citation of its original publication. [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/) |
| IUPHAR/BPS Guide to Pharmacology (GtoPdb) | Receptor nomenclature used in grounding. GtoPdb identifies ODbL as its database license and CC BY-SA 4.0 as the license for its contents. Applicable attribution and share-alike conditions remain in force. [GtoPdb licensing](https://www.guidetopharmacology.org/about.jsp#license) · [GtoPdb access and reuse policy](https://www.guidetopharmacology.org/gtopdbAccessPolicy.jsp) |
| ChEBI and UniProt | Chemical identifiers and protein accessions, respectively. ChEBI specifies CC BY 4.0 and UniProt applies CC BY 4.0 to the copyrightable parts of its databases. [ChEBI terms](https://www.ebi.ac.uk/chebi/about) · [UniProt license](https://www.uniprot.org/help/license) |
| NCBI Taxonomy and PubMed | NCBI supplies taxon identifiers and PubMed record identifiers. Publications linked through PubMed retain the rights associated with each work. [NCBI Taxonomy](https://www.ncbi.nlm.nih.gov/datasets/taxonomy/) · [NCBI data policy](https://www.ncbi.nlm.nih.gov/home/about/policies/) |
| Mondo (MONDO), Human Phenotype Ontology (HPO) and Disease Ontology (DO) | Disease and phenotype identifiers. Mondo uses CC BY 4.0 and DO uses CC0. BiomeTrail uses HPO under the Human Phenotype Ontology Consortium's terms, including attribution and citation. The external comparison used HPO release 2026-06-06. [Mondo license](https://mondo.monarchinitiative.org/#license) · [HPO terms](https://human-phenotype-ontology.github.io/license.html) · [Disease Ontology license](https://www.disease-ontology.org/resources/do-resources/) |
| Gene Ontology (GO), Reactome and WikiPathways | Process and pathway identifiers. GO specifies CC BY 4.0. Reactome pathway data and WikiPathways pathway content use CC0. [Gene Ontology terms](https://geneontology.org/page/use-and-license) · [Reactome data license](https://reactome.org/license) · [WikiPathways terms](https://www.wikipathways.org/terms.html) |

The academic research designation describes this BiomeTrail compilation. It preserves the permissions upstream licensors grant for their own material. The public release includes the text-free topology and evaluated metrics. The grounding mirror and bulk ontology dumps remain separate.

## Grounding mirror and ontology dumps

### Licensing of the historical mirror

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

**HMDB.** HMDB is the second-largest source in this mirror. Under HMDB’s published terms, commercial use of HMDB material, including redistribution for commercial purposes, requires explicit permission.

**GtoPdb / IUPHAR.** Public distribution of a derivative database can trigger ODbL share-alike obligations. Roughly 2,428 GtoPdb-derived surfaces are involved, about 56% of them recoverable from HGNC
instead.

**Why a CURIE-prefix filter cannot find the GtoPdb rows.** The mirror schema is
`grounding(node_class, surface_lower, curie)` with **no source column**, so per-row license
provenance is not recorded anywhere in the artifact. GtoPdb was ingested as curated receptor-name
synonyms **re-keyed to `UniProtKB:` accessions**, so searching the mirror for a `GtoPdb:` CURIE
returns zero -- and that zero is what correct ingestion looks like, not evidence of absence.

**Removal is nonetheless tractable, because it runs on surfaces rather than identifiers.** The
GtoPdb-only surface set is recoverable by intersecting the mirror against the source vocabulary
(~2,779 surfaces, roughly 56% of them also derivable from HGNC), and downstream rows carry the
surface string, so the affected edges can be filtered without rebuilding anything. The open blocker
is therefore not technical. It is the legal question of whether re-keying a curated synonym
vocabulary onto third-party identifiers produces a Derivative Database under ODbL -- a judgement
this project has not yet obtained, and the reason the mirror is withheld rather than relicensed.

### File sizes of the historical inputs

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
   `scripts/build_mirror_v23.py`). Point the serving layer at the result with the `EVIDENCE_GRAPH_MIRROR`
   environment variable.
3. Load a graph with `scripts/neo4j_load_spine.py`. Use `--dry-run` first; it validates schema,
   gates, aggregation and paper coverage without connecting.

## Extracted sentences

Per-publication terms govern public display of individual source quotations in the explorer. The structural file stores PMID witnesses for each edge and contains no quotation text.

## Attribution

Any data release built from the sources above must carry their attribution text. `NOTICE` holds the
per-source record.
