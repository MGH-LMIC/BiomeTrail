import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { publicBuildPaths } from "./src/lib/publicPaths";
import { publicAskEnabled } from "./src/lib/publicFeatures";

const paths = publicBuildPaths(process.env);

//  Both audiences build the same App and HTML/CSS source. The public build substitutes only
//  the data adapter, capability constants and fail-closed entry boundary.
export default defineConfig({
  base: paths.base,
  define: {
    __PUBLIC_API_PREFIX__: JSON.stringify(paths.apiPrefix),
    __PUBLIC_ASK_ENABLED__: JSON.stringify(publicAskEnabled(process.env)),
  },
  mode: "public",
  resolve: { alias: [{ find: /^(?:\.\/lib\/api|\.\.\/lib\/api)$/, replacement: fileURLToPath(new URL("./src/lib/api.public.ts", import.meta.url)) }] },
  plugins: [react(), {
    name: "public-static-allowlist",
    transformIndexHtml: {
      order: "pre",
      handler(html) { return html.replace('/src/main.tsx', '/src/public.tsx'); },
    },
    generateBundle: {
      order: "post",
      handler(_options, bundle) {
        const html = bundle["index.html"];
        if (!html || html.type !== "asset") this.error("Shared HTML entry was not generated.");
        html.fileName = "public.html";
        bundle["public.html"] = html;
        delete bundle["index.html"];
        const files = Object.keys(bundle).sort();
        if (!files.includes("public.html") || files.some((file) =>
          file !== "public.html" && !/^assets\/[A-Za-z0-9_.-]+\.(?:js|css)$/.test(file))) {
          this.error("The public build contains a file outside its static contract.");
        }
        this.emitFile({ type: "asset", fileName: "manifest.json", source: JSON.stringify({ files }) + "\n" });
      },
    },
  }],
  publicDir: false,
  envPrefix: "BIOMETRAIL_PUBLIC_NO_ENV_",
  build: {
    outDir: "dist-public",
    emptyOutDir: true,
    sourcemap: false,
    //  The institutional logo (37 KB) is inlined as a data: URI so the public static contract stays
    //  JS/CSS-only; CSP already admits `img-src data:`. A larger asset would be emitted as a file and
    //  fail the allowlist above rather than 404 silently in production (the 2026-10-12 About logo).
    assetsInlineLimit: 65536,
    rollupOptions: { input: fileURLToPath(new URL("./index.html", import.meta.url)) },
  },
  server: {
    host: "127.0.0.1",
    port: 5274,
    strictPort: true,
    proxy: {
      "/api/public": { target: "http://127.0.0.1:8079", changeOrigin: true },
      "/healthz": { target: "http://127.0.0.1:8079", changeOrigin: true },
    },
  },
});
