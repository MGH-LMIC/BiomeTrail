import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

//  /api is proxied to the FastAPI backend so the browser sees one origin (no CORS setup needed,
//  and the backend stays untouched).

//   The target is an env var because the default port requires sign-in. 8077 is the Google-gated
//  server, so every proxied /api call from `vite dev` returns 401, the graph never loads, and the
//  render probe times out waiting for `window.__fg` — which reads as a broken renderer and is in
//  fact an auth wall. Point EVIDENCE_GRAPH_DEV_API at the open server (8078) to probe or develop:
//      EVIDENCE_GRAPH_DEV_API=http://127.0.0.1:8078 npx vite
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5273,
    proxy: { "/api": { target: process.env.EVIDENCE_GRAPH_DEV_API ?? "http://127.0.0.1:8077",
                       changeOrigin: true } },
  },
});
