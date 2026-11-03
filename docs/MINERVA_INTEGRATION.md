# MINERVA integration: current behavior and proposed minimum changes

This is an application integration plan, not an implemented partner interface. Use the public permission-filtered boundary; the retained protected FastAPI/Neo4j application is not the proposed backend.

## One maintained source, two presentation releases

Reuse the same React component tree. Add a small MINERVA theme and host/base-path configuration in a future approved implementation. This avoids independently rewriting graph rendering, source receipts, rights states and quota handling.

A shared backend does not synchronize separately maintained UIs. BiomeTrail and MINERVA should each promote compatible immutable build artifacts from the common source. Agree API versioning, snapshot activation, rollback and theme ownership before automating promotion.

## Subpath: not supported unchanged

A target such as `https://minervabio.org/biometrail/` needs explicit work:

- Vite currently assumes root `/assets/`; configure the build base and ensure lazy chunks resolve beneath the chosen prefix.
- API clients use root `/api/`; introduce a scoped API base without taking over MINERVA's global routes.
- View state uses URL query parameters; preserve pathname, query/deep links and back navigation.
- Preserve snapshot headers and release-keyed geometry URLs. Never combine an old geometry index with a new data release.
- Define asset caching separately from ordinary no-store evidence responses. Disabled-origin behavior does not revoke cached geometry.
- Public framing is denied by CSP and X-Frame-Options. An iframe is not an unchanged alternative, and parent CSS cannot style a cross-origin child.

No subpath support, CORS expansion, iframe permission or MINERVA theme is implemented by this source export.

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

Agree MINERVA's route/proxy control, design requirements, user identity, expected traffic, model funding, source-quotation permissions and incident ownership. Keep `biometrail.com` operational throughout.

Promote changes in separate recorded layers: common source revision → frontend artifact/API compatibility → approved data snapshot. A data change does not automatically rebuild UI, and code changes do not automatically release new scientific evidence.

Rollback the MINERVA route/artifact independently; do not disable the whole BiomeTrail service to withdraw an integration. Later local research features require their own release decision and evaluation, not silent inclusion during synchronization.
