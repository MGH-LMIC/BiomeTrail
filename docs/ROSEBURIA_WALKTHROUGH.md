<!-- status=living; reviewed_as_of=2026-11-18 -->
# Roseburia walkthrough

The public explorer opens the three-step walkthrough from the first-visit guide or the header. The URL `#walkthrough=roseburia` opens the first step at either mount. The walkthrough uses Entity Focus and the existing evidence drawer. The drawer selects an indexed receipt by directed endpoints, exact identifiers, predicate and PMID. A missing or unavailable receipt falls back to a source link. The interface keeps the cohort association, experimental findings and cross-study hypothesis separate. Next and Previous keep the current graph and camera in place. Opening a source explicitly focuses its relationship.

## Evidence checked

Preprint §5.1 and Figure 3A distinguish the exploratory Japanese and Chinese colorectal cancer comparison from two separate experiments. The cohorts showed lower relative abundance of *R. intestinalis* in cases. The species crossed the selection threshold after the taxonomy universe was completed. The analysis did not measure butyrate exposure or HDAC-related host activity. The combination of the culture and macrophage findings motivates a hypothesis about the cohort and does not establish mediation.

The local read-only check pinned snapshot SHA-256 `081a8af85f930c5a2f81e522bf11d8f6c19ea49e9f486574f31b74f250a756bc`. SQLite SHA-256 `892172453506f9ac42302353c63b3c7680ceb1fc03c2469aaa88240426ae95b9` and geometry SHA-256 `08a556f93e8ef9396c6adc3b445fa9c353cd88483341d43ca3975f10722dff7f` matched its file manifest. The scan decompressed all 162,155 evidence rows and matched the PMIDs in the index-aligned receipt arrays. These integer IDs are local to the pinned SQLite file. The public API does not expose them.

| Edge ID | Directed snapshot relationship | PMID | Evidence and display status |
| --- | --- | --- | --- |
| 39010 | R. intestinalis (`NCBITaxon:166486`) → PRODUCES → butyrate (`CHEBI:17968`) | [15466518](https://pmc.ncbi.nlm.nih.gov/articles/PMC522113/) | Permitted attributed short abstract excerpt with no open license. The study identifies the tested species as a butyrate producer and found no substantial lactate use in the tested conditions. |
| 13703 | butyrate (`CHEBI:17968`) → INHIBITS → histone deacetylase (`EC:3.5.1.98`) | [24390544](https://pubmed.ncbi.nlm.nih.gov/24390544/) | Permitted bibliographic article title. The original study supplies the selected macrophage readouts. |
| 13538 | butyrate (`CHEBI:17968`) → BINDS → TLR5 (`UniProtKB:O60602`) | [37491158](https://pubmed.ncbi.nlm.nih.gov/37491158/) | Permitted article excerpt under CC BY-NC 4.0. The paper describes binding on CD8+ T cells. The identifier is the graph's target label and does not specify the species in the experiment. |
| 41058 | TLR5 (`UniProtKB:O60602`) → TRIGGERS → T-cell activation (`GO:0042110`) | [37491158](https://pubmed.ncbi.nlm.nih.gov/37491158/) | Permitted article excerpt under CC BY-NC 4.0. The same paper supplies the two TLR5 receipts. |

The cohort summary is sourced to the preprint, not a graph receipt. The snapshot contained 12 receipt slots for PMID 37491158. The walkthrough uses the two TLR5 relations above. The study's improved anti-PD-1 response in MSI-low CT26 tumor-bearing mice is presented as a finding from that paper. The snapshot's title-based CRC association rows (13116, 39023) are not used as anti-PD-1 edges or as proof of the cohort association.

## Local preview

From the repository root, use the dependencies in the [public build guide](PUBLIC_APPLICATION.md).
Set `APPROVED_RUNTIME_DIR` to the directory holding the matching snapshot and data files.

```sh
release="$(cd "${APPROVED_RUNTIME_DIR:?Set APPROVED_RUNTIME_DIR to the pinned runtime release}" && pwd -P)"
scratch="$(mktemp -d)"
(cd app/frontend && BIOMETRAIL_PUBLIC_ASK_ENABLED=false npm run build:public)
python -B scripts/minerva_runtime_local.py \
  --snapshot "$release/snapshot.json" --data-dir "$release/data" \
  --static-dir "$(pwd -P)/app/frontend/dist-public" --scratch "$scratch" --port 18118
```

Open `http://127.0.0.1:18118/` or `http://127.0.0.1:18118/#walkthrough=roseburia`. The loopback preview serves the pinned files and uses a temporary ledger. The shareable fragment link opens the walkthrough on a host serving this build.

Run `node app/frontend/tools/test-roseburia-walkthrough.mjs http://127.0.0.1:18118/` against the preview to check the visitor flow, live drawer receipts, direct link and missing-relationship behavior.

## Verification

The reviewed public delta is based on MGH-LMIC commit
`085ef46d15cbf27004063024520ab65ef22e0e50`. The no-Ask builds passed type checking and Vite for
root and `/biometrail/`. Vite reports its existing large-bundle advisory. The frontend suite
passed 335 tests. The public Python suite passed 377 tests with one existing deselection after
allowing its temporary Unix-socket fixtures.

Playwright passed on both the 1440 × 900 root preview and the 390 × 844 subpath preview.
The checks cover a fresh visitor opening from the guide, four pinned study receipts and their
snapshot headers, the explicit exposure and host-response gap, a return to the full graph, the
fragment link in a new browser context and an existing tab, and a simulated `not_found` that
retains the citation after confirming the active catalog. Both browser contexts recorded zero
Ask requests. The reading time is a design estimate.
