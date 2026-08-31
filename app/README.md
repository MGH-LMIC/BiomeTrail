# the evidence graph application

Two processes: a FastAPI backend that talks to Neo4j, and a Vite/React frontend that renders the
spine in 3D.

## Backend (`app/backend`)

| Module | Responsibility |
|---|---|
| `main.py` | HTTP surface: graph payloads, traversals, evidence, dashboards, SPA mount |
| `ask_nl.py` | natural-language routing over a fixed tool set; the model routes and narrates only |
| `entity_resolution.py` | surface to CURIE resolution cascade; fails open when the mirror is absent |
| `chebi_roles.py` | chemical-role lookup from a ChEBI OBO dump; degrades off when absent |
| `auth.py` | Google ID-token verification and an optional address allow-list |
| `cf_access.py` | Cloudflare Access assertion verification (RS256 via JWKS) |
| `envfile.py` | reads a local `.env`, which uvicorn does not load by itself |

Sign-in middleware is **default-deny** with a short allow-list of unauthenticated paths. Setting
`GOOGLE_CLIENT_ID` to an empty string disables the gate for local development.

The backend mounts `app/frontend/dist` and serves the built bundle. A frontend source change is not
live until `npm run build` regenerates `dist/`; restarting the API picks up Python changes only.

### Environment

| Variable | Purpose |
|---|---|
| `NEO4J_URI`, `NEO4J_USER`, `NEO4J_PASSWORD` | graph connection |
| `EVIDENCE_GRAPH_MIRROR` | path to a grounding mirror SQLite file |
| `GOOGLE_CLIENT_ID` | OAuth client for sign-in; empty disables the gate |
| `GEMINI_API_KEY` | server-side key for the ask layer; users may supply their own instead |
| `ALLOWED_ORIGINS` | comma-separated CORS origins |
| `REQUIRE_HTTPS` | redirect and enforce HTTPS when set |
| `CF_ACCESS_TEAM_DOMAIN`, `CF_ACCESS_AUD` | Cloudflare Access verification |

## Frontend (`app/frontend`)

React 18 + Vite 5 + three.js via `react-force-graph-3d`. Node classes are pinned to fixed height
planes so the layering is readable; see `src/lib/spine.ts` for the layer model, the two-channel edge
routing and the plane geometry.

```bash
npm install
npm run dev      # dev server on :5273, proxying /api to EVIDENCE_GRAPH_DEV_API
npm run build    # type-check then bundle into dist/
npm test         # vitest
```

`EVIDENCE_GRAPH_DEV_API` sets the dev proxy target; it defaults to `http://127.0.0.1:8077`.

## Deploying

Serve behind TLS. The backend enforces HTTPS when `REQUIRE_HTTPS` is set, and it verifies
Cloudflare Access assertions when the Access variables are configured. Do not expose the Neo4j
bolt port publicly, and rotate `NEO4J_PASSWORD` away from any value that a container inspection
could reveal.
