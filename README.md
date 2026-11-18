# BiomeTrail

Source for the public, permission-filtered BiomeTrail application and its MINERVA integration preparation.

[Open BiomeTrail](https://biometrail.com/)

This repository contains the October public application, the reviewed MINERVA integration foundation, and the November optional browsing-only interface and camera/rendering fixes. This source-only update does **not** publish the research corpus, graph database, quotations, private evaluations or manuscript. Existing protected/research code remains as a historical software surface; it is **not** the MINERVA backend and is not refreshed or validated as a complete protected deployment by this update.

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

Software is MIT-licensed; see [LICENSE](LICENSE), [NOTICE](NOTICE) and [DATA.md](DATA.md). Underlying vocabulary resources, publications, quotations, reference anchors and institutional marks retain their own terms. An approved public display is not a bulk-data redistribution license.

Citation linkage is not biological correctness. A connected route is not an experimentally validated mechanism. Preserve source-reported conditions, signed versus unsigned associations, additional biological roles and citation-only states when integrating the interface.
