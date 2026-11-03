import mghLogo from "../assets/mgh-logo.jpeg";
import { useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import type { AuthMe } from "../lib/api";

/*
 * THE GATE. Nothing behind this is reachable without a verified Google account.
 *  This is the client half of the gate, and it is not the gate itself. The enforcement lives in
 * the backend middleware (`app/backend/main.py::_require_sign_in`), which 401s every `/api/` route
 * outside a small allow-list. A client-side check alone would be theatre: anyone can call the API
 * directly. This screen exists so a signed-out visitor sees a front door instead of a wall of
 * failed requests — it is UX over the gate, never the gate.
 * It renders ONLY when the server reports `configured: true`. With `GOOGLE_CLIENT_ID` unset the
 * server gates nothing and the app opens straight to the graph, which is the local-development
 * state and deliberately not an error.

*/

const GSI_SRC = "https://accounts.google.com/gsi/client";

function loadGsi(): Promise<void> {
  if (window.google?.accounts?.id) return Promise.resolve();
  const existing = document.querySelector<HTMLScriptElement>(`script[src="${GSI_SRC}"]`);
  if (existing) {
    return new Promise((res, rej) => {
      existing.addEventListener("load", () => res());
      existing.addEventListener("error", () => rej(new Error("GSI failed to load")));
    });
  }
  return new Promise((res, rej) => {
    const s = document.createElement("script");
    s.src = GSI_SRC; s.async = true; s.defer = true;
    s.onload = () => res();
    s.onerror = () => rej(new Error("GSI failed to load"));
    document.head.appendChild(s);
  });
}

export function SignInGate(props: { clientId: string; onSignedIn: (me: AuthMe) => void }) {
  const { clientId, onSignedIn } = props;
  const btnRef = useRef<HTMLDivElement | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let dead = false;
    loadGsi()
      .then(() => {
        if (dead || !btnRef.current) return;
        const gid = window.google?.accounts?.id;
        if (!gid) throw new Error("GSI unavailable");
        gid.initialize({
          client_id: clientId,
          callback: async (resp: { credential?: string }) => {
            if (!resp?.credential) return;
            setBusy(true); setErr(null);
            try {
              onSignedIn(await api.authSignIn(resp.credential));
            } catch (e) {
              setErr(String(e).includes("401")
                ? "Google rejected that sign-in. Try again."
                : "Sign-in failed. Check that this origin is authorised for the OAuth client.");
            } finally { setBusy(false); }
          },
        });
        gid.renderButton(btnRef.current, {
          type: "standard", theme: "outline", size: "large", text: "signin_with", shape: "pill",
          width: 280,
        });
      })
      .catch(() => { if (!dead) setErr("Google sign-in could not load. Check your connection."); });
    return () => { dead = true; };
  }, [clientId, onSignedIn]);

  return (
    <div style={{
      position: "fixed", inset: 0, display: "grid", placeItems: "center",
      padding: "var(--s5)", background: "var(--bg)", color: "var(--ink)",
      //  A quiet field behind the card so the glass has something to sit on rather than a flat wall.
      backgroundImage:
        "radial-gradient(1100px 620px at 22% -10%, rgba(76,194,245,.16), transparent 60%)," +
        "radial-gradient(900px 560px at 88% 108%, rgba(138,92,246,.14), transparent 60%)",
    }}>
      <div data-surface="glass" style={{ maxWidth: 520, width: "100%", padding: "var(--s6)" }}>
        {/*
 Served from `app/frontend/public/`, which Vite copies to the build root verbatim — so
            the path is the same in dev and in `dist/`. No bundler import, no base64 inlining.

             The logo sits on a white plate, and that is deliberate. The asset is a JPEG with a
            baked-in white matte. The first attempt used `mix-blend-mode: multiply` to melt that
            matte into the dark glass — it worked, but it also multiplied the MARKS, turning the
            Harvard crimson and MGH blue into muddy grey. Institutional logos must not be
            recoloured. A white plate gives the asset the background it was cut for and leaves both
            marks exactly as issued, in either theme.
*/}
        {/*
 `width: fit-content` + auto side margins centres the plate without centring the prose
            below it — the kicker, title and lede stay left-aligned, which is what makes the card
            read as editorial rather than as a splash screen.
*/}
        <div style={{
          display: "block", width: "fit-content", margin: "0 auto var(--s5)",
          background: "#ffffff", padding: "10px 14px",
          borderRadius: "var(--r2)", boxShadow: "0 2px 10px rgba(0,0,0,.18)",
        }}>
          <img
            src={mghLogo}
            alt="Harvard Medical School · Massachusetts General Hospital"
            width={190}
            style={{ display: "block", height: "auto", maxWidth: "100%" }}
          />
        </div>
        {/*
  This copy is a claim surface, not decoration — the project documentation governs it.
            Never "first", never "unique", never "only" about per-edge provenance: MINERVA,
            SemMedDB, GNBR and INDRA all store a source sentence per edge, so a uniqueness claim
            here is refuted by prior art the same lab published. What is defensible is SCOPE (the
            microbe→host interface layer) and ENFORCEMENT (the exact-span gate). The arrow chain
            was dropped 2026-08-15: it named five classes while the graph serves eight, so it
            understated the object it was describing.
*/}
        <div className="ed-kicker">Provenance-gated biomedical knowledge graph</div>
        <h1 className="ed-title" style={{ fontSize: 34, marginTop: "var(--s2)" }}>BiomeTrail</h1>
        <p className="ed-lede" style={{ marginTop: "var(--s3)" }}>
          A cited knowledge graph of the microbe–host interface, linking gut microbes and their
          metabolites to the host proteins, pathways and clinical outcomes they act on. Every edge
          is assembled from <strong>sentences in published papers</strong>, with a traceable PMID.
        </p>

        <hr className="ed-rule" style={{ margin: "var(--s5) 0" }} />

        <div style={{ display: "flex", flexDirection: "column", alignItems: "center",
                      gap: "var(--s3)" }}>
          {busy && <span className="spin" />}
          <div ref={btnRef} />
          {err && (
            <div className="chip" style={{ borderColor: "var(--neg)", color: "var(--neg)",
                                           whiteSpace: "normal", textAlign: "center" }}>{err}</div>
          )}
          <p className="dim" style={{ fontSize: "var(--fs-xs)", textAlign: "center", margin: 0,
                                      maxWidth: 380, lineHeight: 1.5 }}>
            {/*
  Checked against `auth.py` + the middleware at `main.py:169`. Do NOT add "access
                is restricted to authorised accounts": `ALLOWED_EMAILS` ships DELIBERATELY UNSET
                (auth.py:120-131), so any Google account reaching the origin can sign in.
*/}
            Sign-in required. The session is the verified Google token in an HttpOnly cookie — no
            profile stored, no user database.
          </p>
        </div>
      </div>
    </div>
  );
}
