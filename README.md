# BiomeTrail

Source for the public, permission-filtered BiomeTrail application and its MINERVA integration preparation.

[Open BiomeTrail](https://biometrail.com/)

This repository contains the October public application, the reviewed MINERVA integration foundation, and the November optional browsing-only interface and camera/rendering fixes. The November application update did **not** publish the research corpus, graph database, quotations, private evaluations or manuscript. Existing protected/research code remains as a historical software surface; it is **not** the MINERVA backend and is not refreshed or validated as a complete protected deployment by this update.

## Reproduce the preprint

The [public explorer](https://biometrail.com) serves the v1 evidence graph. This companion release provides the frozen schema, provenance identifiers, question pool and coded judgments needed to check the reported results offline. The source release is `byok-v14`.

| Path | Contents |
| --- | --- |
| `schema/` | Eight entity classes, identifier namespaces, and the directed relation grammar |
| `prompts/` | Extraction and verification templates, four-arm generation and judgment instructions, and an offline request renderer |
| `manifests/` | Exact PubMed query, ordered July PMID list, release and corpus checksums, Phase 1–3 metric files, and the 55-question evaluation pool |
| `data/preprint_v1/byok-v14.topology.jsonl.gz` | One structural record per directed endpoint–predicate triple, including the retained PMID list and the aggregate number of supporting assertions |
| `scripts/preprint_v1/` | Read-only corpus and crosswalk evaluators, questionnaire sampling, exact-span validation, coded judgments, cluster bootstrap, and table and figure generation |

From the repository root, use Python 3.10 and the recorded analysis dependencies.

```sh
python3.10 -m venv .venv
. .venv/bin/activate
python -m pip install -r scripts/preprint_v1/requirements.txt
python scripts/preprint_v1/export_topology.py data/preprint_v1/byok-v14.topology.jsonl.gz --expect-sha256 09788d67d3928eb9690a8ecb479bfadbef6b3ac7f594f604da0e935f093db6c3
python -m pytest -q scripts/preprint_v1
python -m scripts.preprint_v1.reproduce --output build/preprint-v1
```

The last command recalculates the Wilson intervals from the Phase 1 tallies, reconciles the Phase 2 overlap partitions, and regenerates the Phase 3-B estimates from coded judgments for 220 answers. It checks every reported point estimate and all 2,000-resample cluster intervals before writing the bootstrap JSON, CSV and LaTeX tables and the two comparison PDFs. For Table S4, `phase3_host_targets_display.tex` applies two-sided Wilson bounds to the ten zero-success binary yields; `phase3_host_targets.tex` retains the original bootstrap intervals. The coded judgments contain only the question and arm identifiers, per-claim scope and attribution labels, host-target/link indicators and answer-level ratings.

### Reanalysis with independently obtained inputs

Raw dictionary mirrors, annotation packets, external database tables, private provider ledgers and licensed publication text require separate access. The source paths, provenance and frozen digests in the manifests identify the versions used for the preprint. Authors or reviewers with the complete retained research input tree can rerun the following read-only checks under the applicable source terms.

```sh
export BIOMETRAIL_INPUT_ROOT="/path/to/frozen-input-tree"
python -m scripts.preprint_v1.dictionary > build/preprint-v1/dictionary_recount.json
python -m scripts.preprint_v1.funnel > build/preprint-v1/funnel_recount.json
python -m scripts.preprint_v1.table3 > build/preprint-v1/fidelity_recount.json
python -m scripts.preprint_v1.eval_external_overlap --input-root "$BIOMETRAIL_INPUT_ROOT" --inspect > build/preprint-v1/overlap_recount.json
python -m scripts.preprint_v1.replay_scoring "$BIOMETRAIL_INPUT_ROOT/reports/preprint_v1/phase3_full/run/calls.jsonl"
```

The raw funnel and fidelity recounts use pinned historical revisions in the original source tree. For the Phase 2 crosswalk, `manifests/phase2_overlap.json` records the four external CSV digests, grounding input digests and MINERVA input inventory. Replaying the judge validates each of the 220 raw responses against its exact cited spans and the original call-ledger digest, without contacting a model provider. The paper's public aggregate JSON omits the four quotation-bearing examples. Live provider aliases can change after the recorded evaluation.

### License and attribution

BiomeTrail source code and project-authored prompt templates are MIT-licensed. The identifier-only structural topology, `data/preprint_v1/byok-v14.topology.jsonl.gz`, is provided for **non-commercial academic research**, subject to applicable upstream database and ontology terms. HMDB data carry non-commercial terms. We credit HMDB, the IUPHAR/BPS Guide to Pharmacology (GtoPdb), ChEBI, UniProt, NCBI Taxonomy, Mondo (MONDO), the Human Phenotype Ontology (HPO), Disease Ontology (DO), Gene Ontology (GO), Reactome and WikiPathways. Each upstream resource retains its own terms. [MIT license](LICENSE) · [Data terms and source credits](DATA.md) · [Notices](NOTICE)

## Version and scope

The reviewed MINERVA foundation adds configurable public mount/API paths and a synthetic-only
reference demonstration. The November update adds an opt-in no-Ask build, camera/framing and
Dashboard rendering fixes, plus loopback-only verification tools for separately supplied runtime data. It is a source-only, undeployed engineering update on the reviewed source
below. See [integration instructions, validation and Dr. Kim handoff](docs/MINERVA_INTEGRATION.md).
The original source manifest remains the frozen export
receipt; it does not claim the new engineering changes were deployed.

- Public application source: `10d03313588b1d5345a308abe7300294d506e5bf` from the upstream development repository.
- Compatible recorded public release: `debf250726642dab1f3916f9b2287b4170753a9f4e79c66a6f9d70e4fd8205e1` (byok-v14, 14 October 2026).
- Existing shared-repository base: `5b515d5a51108037b7d914675541f9eabd1c9224`.
- [PUBLIC_SOURCE_MANIFEST.json](PUBLIC_SOURCE_MANIFEST.json) records every exported path, source/output hash and sanitization. Sanitized source is not a byte-identical copy of the deployed image.
- Later local directed-path retrieval and source/title repairs are excluded. Known limitations of the deployed version remain.

The preprint release also replaces inherited publication snippets in public curation notes, segmentation examples, and test fixtures with original descriptions or synthetic examples. The historical source manifest retains its original digests.

The manifest distinguishes the raw legacy marker gate from the production-source gate: four exact prompt markers and three existing interface warning glyphs are retained to preserve deployed behavior. These seven hash-bound, non-secret exceptions do not exempt credentials or reserved names. Five test-title glyphs are removed cosmetically; test assertions and runtime strings are preserved.

The public runtime is a small ASGI service reading an immutable SQLite projection, with a separate Ask worker and restricted model egress. It does not connect to Neo4j. The React application shares components across audiences but selects its public API adapter at build time.

## Quick source-build and fixture checks

The MINERVA foundation was validated with **Node 25.8.2, npm 11.11.1 and Python 3.12.3** using the
existing lockfile. The earlier source-handoff record named Node 20.14.0/npm 10.7.0; that is historical
validation of the earlier source delivery. **Node 20 was not tested for this integration foundation.**
Use Python 3.12 and an isolated environment; the public runtime does not need the root research
requirements or a Neo4j server.

From the repository root:

```sh
python3.12 -m venv .venv-public
. .venv-public/bin/activate
python -m pip install -r app/public/requirements.txt -r app/public/requirements-test.txt
cd app/frontend
npm ci
npm run build:public
npm test
cd ../..
python -m pytest -q -c pytest-public.ini
python scripts/smoke_public_fixture.py
```

The frontend build emits `app/frontend/dist-public/public.html`, a manifest and hashed assets. Tests generate **synthetic** temporary fixtures and mock model transport; they do not evaluate biomedical accuracy or call a provider. The smoke check exercises the ASGI application in process and exits. It is not a full browser demo or a listener bound to the public internet.

For the optional browsing-only build, see [no-Ask source update](docs/MINERVA_INTEGRATION.md#november-browsing-only-source-update). Ask remains enabled by default.

See [public build/run guide](docs/PUBLIC_APPLICATION.md) for the data/configuration boundary and [MINERVA integration notes](docs/MINERVA_INTEGRATION.md) for path mounting, API contracts and quota implications.

## What is missing for a full application instance?

No production `graph.sqlite`, geometry, release-data manifest or food/drug reference files are included. A real instance requires an explicitly approved, separately supplied **public projection**, matching snapshot/geometry hashes and source permissions, plus reviewed configuration and a trusted ingress. A Neo4j dump alone does not supply these.

Do not point this source checkout at private research databases or disable source permissions to obtain a demonstration. Fixture success and source compilation do not reproduce the deployed scientific dataset or its historical evaluations.

## Credits

- Laboratory of Medical Imaging & Computation, Department of Radiology, Massachusetts General Hospital and Harvard Medical School
- Principal investigator — Dr. Synho Do
- Lead developer and system architect — [Junseong Lee](https://github.com/junjslee)

## License and evidence

Publications, reference anchors and institutional marks retain their own terms. The public topology links to publications by PMID. Permissions for individual quotation display in the explorer apply to those displays. [Topology terms](DATA.md)

Citation linkage is not biological correctness. A connected route is not an experimentally validated mechanism. Preserve source-reported conditions, signed versus unsigned associations, additional biological roles and citation-only states when integrating the interface.
