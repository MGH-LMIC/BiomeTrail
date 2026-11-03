<!-- status=living; reviewed_as_of=2026-11-03 -->
# Public application: source build, configuration and limits

## Serving boundaries

Use `app.public.main:factory`, not the protected `app.backend.main:app`. The public service reads a permission-filtered SQLite release and precomputed geometry/presets. Its separate worker (`app.public_ask.service:factory`) uses the same public data and an explicit visitor-supplied Gemini key. The shared router/narrator in `app/backend/ask_nl.py` is required by that worker; its presence does not require exposing protected APIs.

The runtime requirements reproduce the recorded Dockerfile package pins: Uvicorn 0.52.3, h11 0.16.0, Click 8.4.2, on Python 3.12. A clean rebuild is a new image and must not claim the recorded image digest. Frontend packages are pinned by `app/frontend/package-lock.json`; install with `npm ci`.

## Reproducible source checks

Run the commands in the root README. `build:public` typechecks the shared frontend and builds the public adapter. Do not use an old protected-only Vite configuration for MINERVA.

Public builds accept explicit `BIOMETRAIL_PUBLIC_BASE_PATH` and `BIOMETRAIL_PUBLIC_API_PREFIX`
settings, defaulting to `/` and `/api`. The new [MINERVA foundation](MINERVA_INTEGRATION.md)
documents root/subpath builds, the loopback synthetic routing reference, shared-component demo and
browser checks. Those local tools require the test dependencies and never load a real dataset.

The explicit Python test configuration selects public quota, store/API, source-permission fixtures, Ask mocks and packaging tests. Its fixture policy replaces assessment metadata with an empty synthetic mapping; it never reads a new scientific fidelity dataset. One protected-provider parity test is deselected because it imports unrelated research configuration. No current production graph or external model call is needed.

`scripts/smoke_public_fixture.py` creates a temporary three-node/two-relationship fixture, exercises health, exact identity lookup, neighborhood and permitted/citation-only receipts, then removes only its own temporary directory. Names, identifiers, PMIDs and quotations in these fixtures are test values, not biomedical claims or a redistributable scientific dataset.

These checks establish code/build behavior, not model quality, biological validity, production capacity or full deployment reproduction.

## Supplying real runtime data separately

An approved dataset package must contain:

- `snapshot.json`;
- `data/graph.sqlite`;
- `data/geometry.bin.gz`;
- the snapshot's matching permission metadata, counts and checksums.

The recorded October public SQLite SHA-256 is `892172453506f9ac42302353c63b3c7680ceb1fc03c2469aaa88240426ae95b9`. The separate snapshot-manifest SHA-256 is `081a8af85f930c5a2f81e522bf11d8f6c19ea49e9f486574f31b74f250a756bc`. These identify an **omitted** release; they are not download links or redistribution permission.

The maintainer can arrange a lab-approved transfer only after confirming the intended use, quotation rights and permitted recipients. Alternatively, MINERVA can use the existing public evidence services through a separately agreed integration. No data transfer is authorized by publishing this source update.

Optional food/drug anchors are omitted too. They have separate noncommercial/share-alike terms and are not graph assertions. Without approved anchor files the worker must report unavailable anchors, not manufacture them.

The included graph builder and permission code are for inspection and fixture construction. Production use needs approved exports, source witnesses, assessment metadata and a reviewed permission process. This repository does not provide those inputs or authorize their reconstruction.

## Runtime configuration

[config/public.env.example](../config/public.env.example) lists placeholders only. The public factory requires explicit absolute paths for snapshot, static assets, enabled-state, data and quota ledger, plus the accepted Host value. It does not load a protected environment file or discover Neo4j credentials.

- `PUBLIC_STATE_PATH`: enabled-state must name the exact snapshot hash; missing/malformed state fails closed.
- `PUBLIC_BUDGET_PATH`: writable, privately provisioned quota database. Data files remain read-only.
- `PUBLIC_STATIC_DIR`: the public Vite output.
- `PUBLIC_ASK_SOCKET`: optional Unix socket to the separate worker; omission disables custom Ask.
- `PUBLIC_BUDGET_PROFILE=public`: retain public limits; the stage profile is not an integration quota bypass.

The intended service command is the Dockerfile's Uvicorn factory with a Unix socket, one worker and access logging disabled. It **cannot serve the real application from source alone**: data, state, ledger provisioning and trusted ingress must exist first. Do not expose a raw Uvicorn port that trusts caller-supplied `X-Real-IP`.

## Ask and key handling

Recorded public model: `gemini-3.1-flash-lite`. The visitor's key travels in `X-Gemini-Key`, never a URL. The browser defaults to session storage; optional persistent storage is user-selected. Routing and narration run server-side through the separate worker and restricted egress proxy. The public runtime does not need a shared server model key.

Question text is a GET query parameter and can appear in intermediary logs. Integrators must avoid logging keys, account for question privacy and obtain separate approval before model calls. A fixed tool catalog and source-bound citations constrain outputs but do not guarantee source fidelity.

## Deployment and packaging files

Included `app/public/deploy/` files describe the recorded Docker/nginx isolation, immutable-release validation, controller and TLS-renewal design. Packaging scripts assemble approved inputs and enforce hash contracts. Operational scripts can perform real deployment, DNS or TLS actions: **inspect them; do not run them as local smoke tests**.

Templates contain no operator credentials or private connection values. They are not a generic turnkey MINERVA deployment: hostname, routing, ingress trust, state, data rights, image availability and security gates still require review. The retained image identifier is provenance, not a promise that a public container registry provides it.

Sanitization changes source hashes. The old runtime image record cannot be reused to package modified bytes; construct and validate a new image record for any eventual deployment. Never weaken the packaging hash checks to force compatibility.

Source updates do not mutate the public snapshot or propagate automatically to the live website. Keep the evaluated research snapshot separate from future operational releases.

## Version-specific scientific limits

The October release includes original per-sentence context cues and its historical title fallback. Later research repairs and directed host-target retrieval are not in this export. The source-origin drawer still maps a non-primary category to “second-hand,” although origin can be unverified; absence of a marker can default to primary. Preserve this limitation until a separately reviewed correction is approved.

An evidence receipt contains source/permission information; it is not a confidence certificate. Missing indexed evidence, withheld quotation, query truncation and absent biology are different states.
