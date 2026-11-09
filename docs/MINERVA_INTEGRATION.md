<!-- status=living; reviewed_as_of=2026-11-03 -->
# MINERVA integration foundation

This reviewed source-only update adds configurable frontend/API paths and a synthetic reference
adapter to the reviewed public source. Production MINERVA integration remains unimplemented.
Use the public permission-filtered boundary; the protected FastAPI/Neo4j application is separate.
The frozen source receipt `PUBLIC_SOURCE_MANIFEST.json` continues to describe the original
byok-v14 export, not these changes. No later research retrieval code is included.

## One maintained source, two presentation releases

The same React component tree and public API adapter remain in use. Host paths are build
configuration; MINERVA branding is an explicit future decision. Graph rendering, source receipts,
rights states and quota handling are reused.

A shared backend does not synchronize separately maintained UIs. BiomeTrail and MINERVA should each promote compatible immutable build artifacts from the common source. Agree API versioning, snapshot activation, rollback and theme ownership before automating promotion.

## Public build paths

Only the public build reads these two explicit process-environment settings. Unset values retain
the current root configuration. No general Vite environment exposure is added.

| Setting | Default | Subpath example |
|---|---|---|
| `BIOMETRAIL_PUBLIC_BASE_PATH` | `/` | `/biometrail/` |
| `BIOMETRAIL_PUBLIC_API_PREFIX` | `/api` | `/biometrail/api` |

Values must be absolute same-origin paths composed of letters, digits, underscores and hyphens.
An optional trailing slash is normalized. Origins, protocol-relative URLs, dot segments, percent
escapes, query strings and fragments fail the build. API prefix `/` is rejected. The two settings
are independent: mounting assets at `/biometrail/` does not silently move API traffic.
An API prefix equal to or above the frontend mount, or equal to its asset directory, is rejected
because it would intercept the entry page or assets.

```sh
cd app/frontend
npm run build:public
# Or, for a path-mounted artifact:
BIOMETRAIL_PUBLIC_BASE_PATH=/biometrail/ \
BIOMETRAIL_PUBLIC_API_PREFIX=/biometrail/api npm run build:public
```

Vite prefixes entry assets and lazy chunks. The public adapter prefixes its two transport paths,
including quota/BYOK transport, while logical-route validation, byte limits, release-bound geometry,
receipt validation and fail-closed session handling remain unchanged. At the default API prefix,
health remains `/healthz`; at any other prefix it is `<prefix>/healthz`. The reference adapter never
permits BYOK calls. URL state retains the existing pathname/query/hash behavior. No CORS or framing
policy is expanded. A built artifact must be served with matching frontend and API paths.

## Local synthetic reference

`scripts/minerva_local.py` binds only `127.0.0.1` and wraps the existing public ASGI application
in process over a temporary three-node fixture. It has no configurable network upstream, protected
API connection or production data path. It generates only synthetic data and removes its temporary
directory on exit. Use the public test environment from the README.

```sh
# From the repository root, after the corresponding public build:
python scripts/minerva_local.py --static-dir app/frontend/dist-public --port 8079
# Or match the subpath build:
python scripts/minerva_local.py --static-dir app/frontend/dist-public \
  --base-path /biometrail/ --api-prefix /biometrail/api --port 8079
```

The adapter permits the initial GET endpoints below and explicitly enumerated public UI bootstrap
routes. It strips the configured API prefix and static mount; raw API queries, response status,
body, permission metadata, snapshot hash and cache/security headers pass through. The original
static manifest remains the file allowlist. Other paths, methods and request bodies are rejected.
It accepts only loopback clients and expected local Host values, and reconstructs upstream headers
from an allowlist. Caller cookies, authorization, model keys and forwarding/identity headers are
discarded. A fixed documentation-range address supplies identity **only inside the synthetic
fixture**; all local demo clients share that fixture allowance. This is not production proxy
authentication, a trusted visitor-identity implementation or an approved partner quota model.

The reference demonstrates request mapping and public response preservation. MINERVA's actual
front proxy must be designed after the ingress, visitor and traffic decisions below are settled.

The temporary fixture adds explicitly empty named-chain menus and empty Ask options so the shared
App can start. These do not represent scientific absence. Dashboard data, prepared Ask answers and
model calls are outside this reference route set; their existing unavailable states are retained.
The full production frontend remains unchanged and those capabilities are not hidden by this work.

## Reproduce the local demonstration and browser checks

Use two terminals and the README's Python/Node environments. From `app/frontend`, build the
fixture-only composition of the existing SearchBox, EntityCard, EvidenceDrawer and PublicBoundary:

```sh
./node_modules/.bin/tsc --project tools/tsconfig.minerva.json --noEmit
./node_modules/.bin/vite build --config vite.minerva-demo.config.ts
```

From the repository root, start the temporary loopback server:

```sh
python scripts/minerva_local.py --static-dir artifacts/minerva-validation/demo-root --port 8079
```

Visit `http://127.0.0.1:8079/`, search **microbe**, verify the displayed synthetic
`NCBITaxon:1` identity, load its neighborhood and select **microbe PRODUCES butyrate**.
The shared drawer shows the permitted fixture quotation and the citation-only source separately.
Automate the flow from `app/frontend` with:

```sh
node tools/test-minerva-browser.mjs http://127.0.0.1:8079/ /api
```

For the subpath variant, stop the first listener, then build:

```sh
BIOMETRAIL_PUBLIC_BASE_PATH=/biometrail/ BIOMETRAIL_PUBLIC_API_PREFIX=/biometrail/api \
  ./node_modules/.bin/vite build --config vite.minerva-demo.config.ts \
  --outDir ../../artifacts/minerva-validation/demo-subpath
```

Serve `artifacts/minerva-validation/demo-subpath` with `--base-path /biometrail/`
and `--api-prefix /biometrail/api`, then run:

```sh
node tools/test-minerva-browser.mjs http://127.0.0.1:8079/biometrail/ /biometrail/api
```

For the **actual shared App**, serve its matching `build:public` output instead and use
`node tools/test-minerva-app.mjs <local-mount-URL> <API-prefix>`. This checks map/search,
URL state, reload/back, lazy Ask assets and route containment at either mount.
Playwright uses the already installed Chromium browser; a clean environment needs its browser
installed separately (`./node_modules/.bin/playwright install chromium`). No new package is required.

Positive browser scenarios use real synthetic ASGI responses. The harness deliberately injects
ambiguous/missing/wrong-class/wrong-CURIE identities, malformed responses, 429, 503 and snapshot
drift to test refusal and clearing. Those injected failures do not establish production capacity
or MINERVA interoperability. The deterministic harness is a test composition, not a new user-facing
production workflow. Its expected CURIE belongs only to the fixture.

## Initial same-origin proxy contract

A narrow MINERVA server-side proxy can avoid browser CORS, but upstream authentication/quotas remain unresolved. Public source currently has no cross-origin browser API contract and rejects OPTIONS. Do not route around this by forwarding protected endpoints.

All initial routes are GET:

| Purpose | Existing route and parameters | Preserve |
|---|---|---|
| Release identity | `/api/public/catalog` | Snapshot header, counts and permissions notice |
| Find a microbial entity | `/api/search?query=<URL-encoded text>` | `results` with `id,idx,name,label`; 2–100 character query, at most 25 results |
| Exact taxonomic identity | `/api/entity/card?curie=NCBITaxon:<id>` | `found,ambiguous,cards`; verify grounding/classes |
| Bounded neighborhood | `/api/graph/ego?ids_json=<JSON array of exact returned names>&depth=1` | `nodes,links,meta`, unresolved seeds and truncation |
| Directed evidence | `/api/evidence?src=<returned name>&dst=<returned name>` | `edges`, ordered endpoints and aligned source receipts |
| Allowance | `/api/quota` | Remaining allowances and explicit unavailable states |

When starting with a name, URL-encode the search text, select a result whose `label` is `Microbe`, then request `/api/entity/card?idx=<selected idx>` within the same snapshot. Verify `found`, ambiguity, `classes` and the NCBITaxon `grounding` against the intended organism before continuing; a matching display name alone is not identity verification. Keep the verified CURIE as the persistent identity and re-resolve after a snapshot change. If the exact taxonomic CURIE is already known, use the card's `curie` route directly.

After identity verification, pass the exact card `name` to the neighborhood route. `ids` accepts one name; `ids_json` accepts up to eight. CURIEs and opaque map indices are not neighborhood seeds. Evidence can alternatively use release-local `src_idx,dst_idx`; never persist those indices as biological identity.

This is an application schema, not an existing versioned partner guarantee. Freeze the supported response/error subset before implementing a client. Public presets are prepared examples, not arbitrary query services.

A first milestone should prove one exact microbe → relationship → permitted/citation-only receipt workflow. No disease crosswalk or database merger is required. Test absent identity, withheld text, truncation, quota rejection and service unavailability. Omit model calls until key handling and cost ownership are agreed.

## Visitor and global quotas

Recorded public application limits:

| Scope | Hour | Day |
|---|---:|---:|
| Visitor weighted query units | 120 | 400 |
| Visitor delivered bytes | 64 MiB | 256 MiB |
| Global weighted query units | 60,000 | 400,000 |
| Global delivered bytes | 4 GiB | 50 GiB |

Search/card costs one unit, evidence two, neighborhood five, and a completed Ask response ten. Browsing therefore reduces the maximum Ask allowance. Failed/provider-rejected calls have separate limits; some HTTP-200 refusals count as delivered answers. The ingress also limits request rates and concurrent connections. Quotas are protections, not performance guarantees.

Visitor identity is derived from the trusted ingress-supplied address (IPv4 address or IPv6 /64), not a MINERVA user account. A server proxy forwarding many visitors as one address can put them all in one allowance and one in-flight-question slot.

Before real traffic, agree one of:
- an authenticated partner ingress with verified per-visitor identity and enforced quotas; or
- an explicitly budgeted partner service identity with MINERVA enforcing its own per-user limits.

Neither exists as a stable contract today. Do not trust arbitrary forwarded IP/user headers, rotate addresses to evade quotas, pass protected credentials to browsers or use the staging budget profile. Cloudflare service tokens must not be assumed sufficient for the protected app's user-email authentication.

## Release coordination and remaining decisions

Obtain the following information from **Dr. Hyunji Kim** before implementing production ingress
or branding. Keep `biometrail.com` operational throughout.

| Information or decision | Concrete input needed |
|---|---|
| Hosting and route ownership | Front-proxy technology/config owner; ability to reserve `/biometrail/` and a scoped API prefix; Streamlit routing constraints; subdomain fallback. |
| Presentation | Approved MINERVA marks, colors, typography, navigation placement and review owner. No branding was added here. |
| Production proxy authentication | Agreed public/partner ingress, server-to-server authentication mechanism, credential owner/rotation and allowed endpoint subset. Protected APIs are excluded. |
| Trusted visitor identity | Anonymous versus logged-in use; which ingress can authenticate a visitor claim; stripping and signing/verification rules. Caller-supplied IP/user headers cannot establish identity. |
| Partner quotas and traffic | Expected concurrent/daily users, burst rate and evidence volume; per-visitor versus shared partner allowance; enforcement, abuse response and capacity owner. |
| Entry identity | Exact NCBITaxon field, taxonomic rank, missing/ambiguous behavior and persistent deep-link format. No fuzzy or disease crosswalk is included. |
| Evidence rights | Approved display audience, quotation restrictions and whether separately approved snapshot/reference-data transfer is needed. Source sharing alone grants no dataset rights. |
| Model use | Whether BYOK belongs in the next phase, key/privacy handling and funding owner. This foundation blocks model calls. |
| Releases and support | Frontend/API compatibility owner, source promotion process, snapshot/version pinning, acceptance tests, incidents and MINERVA-only rollback authority. |

Promote changes in separate recorded layers: common source revision → frontend artifact/API compatibility → approved data snapshot. A data change does not automatically rebuild UI, and code changes do not automatically release new scientific evidence.

Rollback the MINERVA route/artifact independently; do not disable the whole BiomeTrail service to withdraw an integration. Later local research features require their own release decision and evaluation, not silent inclusion during synchronization.

## Source delivery and validation handoff

Implementation base: public merge `75224895ebd80fa9dc1add67d6b1122fbf94133a`, whose 122
controlled-overlay inventory paths matched their recorded hashes before editing. Frozen deployed
source remains `10d03313588b1d5345a308abe7300294d506e5bf`; the original manifest is unchanged.
The engineering update is delivered through the repository's feature-branch/PR process and remains
separate from the deployed byok-v14 release. Its repository commit identifies the new source
revision; source publication does not activate a service or publish runtime data. Never regenerate
the historical manifest to imply these changes ran in byok-v14.

Local machine-generated logs, browser reports, preservation checks and the review patch are under
ignored `artifacts/minerva-validation/` in the maintainer's worktree and are excluded from the source
publication. During the initial local validation, no research checkout/manuscript change, scientific
inference, production operation, push or email occurred. The subsequent authorized publication
changes source-repository history only; the scientific freeze, deployed release and running services
remain outside its scope.

Validation on 3 November 2026 used Node 25.8.2, npm 11.11.1, Python 3.12.3 and the existing
locked dependencies. The source handoff's historical Node 20 check is a separate record;
**Node 20 was not tested for this integration foundation.** The following results retain the
original local validation record.

| Check | Result |
|---|---|
| Frontend suite | 265 passed (244 at the unmodified public base). |
| Public Python fixture suite | 350 passed (297 at base); the existing protected-provider parity test remains deselected. |
| Production builds | `npm run build` passed for both audiences; public `/` and `/biometrail/` builds passed. No protected service was started or called. |
| Actual shared-App browser smoke | Both mounts passed map/search, URL state, reload/back, lazy assets and API/asset route containment. |
| Fixture-component browser contract | Ten scenarios per mount passed; real positive flow plus explicitly injected negative cases described above. |
| Static checks | Main/demo TypeScript, Python compilation, browser-script syntax and diff whitespace checks passed. No dedicated lint script is configured. |
| Independent review | Mount/API namespace collision reproduced and fixed with regression tests; browser response waiters registered before interaction. No open material finding. |
| Controlled-source and preservation checks | Original 122-path export verified; engineering delta scanned separately with zero blocking findings/advisories. Original research/public-checkout edits and export manifest remain unchanged. |

Vite reports its main-chunk size warning (over 500 kB). The fixture does not exercise complete
dashboard/prepared-example parity, production proxy identity, traffic capacity, partner auth or
actual MINERVA hosting. The retained source-origin badge limitation documented in
[PUBLIC_APPLICATION.md](PUBLIC_APPLICATION.md) is unchanged. Biological validity and source rights
are not re-evaluated by these engineering tests.

**Next action:** obtain the source revision containing this foundation and use the decision table
above for Dr. Kim's follow-up. Use `main` after the foundation PR is merged; while review is pending,
use `feat/minerva-integration-foundation-20261102`. Once hosting, identity/quota and release ownership
are agreed, scope a separate production integration change. Source publication grants no dataset
transfer or service-deployment authorization, and no collaborator email is sent by this work.


## November browsing-only source update

This source update retains one shared App and enables a browsing-only public build when
`BIOMETRAIL_PUBLIC_ASK_ENABLED=false`. The default remains Ask-enabled. The browsing-only build
omits the Ask menu, deep-link activation, QueryPanel chunk and Ask-backed disagreement requests;
map, search, entity/evidence views, About, Guide and the other Breakdown views remain available.
Camera framing, foreground-node sizing, resize handling and Dashboard label rendering are also
updated. These changes do not modify the public backend or the historical export manifest.

From `app/frontend`, build either mount into a fresh output directory:

```sh
BIOMETRAIL_PUBLIC_ASK_ENABLED=false npm run build:public -- --outDir ../../artifacts/minerva-validation/noask-root
BIOMETRAIL_PUBLIC_ASK_ENABLED=false BIOMETRAIL_PUBLIC_BASE_PATH=/biometrail/ \
  BIOMETRAIL_PUBLIC_API_PREFIX=/biometrail/api \
  ./node_modules/.bin/vite build --config vite.public.config.ts --outDir ../../artifacts/minerva-validation/noask-subpath
```

The first command passes Vite's output-directory option through the npm script. Run
`./node_modules/.bin/tsc --noEmit` when checking the subpath build independently.

`scripts/minerva_runtime_local.py` is a loopback-only verification ingress over an already
supplied immutable snapshot/SQLite/geometry set. Use its `--help` for required paths and provide
a private scratch directory for temporary state/quota. It refuses Ask and private routes,
discards caller identity/key headers and never starts an Ask worker. Its temporary allowance
is for local verification only. `scripts/verify_minerva_runtime.py` and the three
`app/frontend/tools/test-minerva-{real,failure-states,ui-boundaries}.mjs` tools retain the
frozen-runtime acceptance checks; they require a separately supplied compatible dataset.
Their expected real-data identities are specific to that snapshot, not generic fixtures.

`config/minerva-ingress.conf.example` is an unvalidated production reference with explicit
hostname/TLS/trusted-ingress placeholders. The frontend flag alone does not secure an ingress;
production must also refuse Ask routes and use persistent state and quotas. Local verification
does not certify MINERVA hosting, browser compatibility, capacity, biological validity or data rights.
No runtime dataset or compiled build is included in this source publication.

Fresh source-publication checks on 9 November 2026: all 330 frontend tests and 377 public Python
tests passed, with the existing protected-provider parity check deselected. The default two-audience
build and the opt-in root/subpath builds passed. Both no-Ask manifests omit QueryPanel; the
default manifest retains it. An independent reviewer found
no material blocker in the 25-file engineering patch. Earlier real-data browser acceptance remains
the November 8 record; it is not rerun or newly certified by this source publication.
