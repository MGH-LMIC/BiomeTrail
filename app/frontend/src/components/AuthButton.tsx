import { useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import type { AuthConfig, AuthMe } from "../lib/api";
import { clear as clearAskHistory } from "../lib/askHistory";
import { clear as clearAskSession } from "../lib/askSession";
import { clear as clearAskKey } from "../lib/askKey";

/*
 * GOOGLE SIGN-IN — occupying the header slot "Copy link" used to hold.
 *  No npm dependency. Google Identity Services is a script tag, loaded LAZILY and only once the
 * server has confirmed a client id exists. The frontend still has exactly one runtime dependency.
 *  Unconfigured is the normal local state, not an error. With `GOOGLE_CLIENT_ID` unset the
 * server reports `configured:false`, nothing is gated anywhere, and this renders a plain
 * "sign-in not configured" chip. The app is fully functional in that state — the same fail-visible
 * pattern `ask_nl` uses for a missing model key, rather than a broken button or a silent no-op.
 * What signing in actually buys, so the control does not overclaim:
 *   · CSV export with verbatim sentences  — blocked signed-out
 *   · the plain-language ask (a paid call) — blocked signed-out
 *   · a generous rate limit on per-edge evidence rather than a tight one
 * The graph topology is open either way. It is rendered client-side, so it cannot be protected by
 * gating it — that is a measured property of the architecture, not an oversight.

*/

declare global {
  interface Window {
    google?: {
      accounts?: {
        id?: {
          initialize: (o: Record<string, unknown>) => void;
          renderButton: (el: HTMLElement, o: Record<string, unknown>) => void;
          disableAutoSelect: () => void;
        };
      };
    };
  }
}

const GSI_SRC = "https://accounts.google.com/gsi/client";

function loadGsi(): Promise<void> {
  if (window.google?.accounts?.id) return Promise.resolve();
  const existing = document.querySelector<HTMLScriptElement>(`script[src="${GSI_SRC}"]`);
  if (existing) {
    return new Promise((res, rej) => {
      existing.addEventListener("load", () => res());
      existing.addEventListener("error", () => rej(new Error("GSI script failed to load")));
    });
  }
  return new Promise((res, rej) => {
    const s = document.createElement("script");
    s.src = GSI_SRC;
    s.async = true;
    s.defer = true;
    s.onload = () => res();
    s.onerror = () => rej(new Error("GSI script failed to load"));
    document.head.appendChild(s);
  });
}

export function AuthButton() {
  const [me, setMe] = useState<AuthMe | null>(null);
  //  The WHOLE config, not just the client id — `provider` is what every branch below switches on.
  //  See `AuthConfig` for why inferring the provider from a null client id locks the app out.
  const [cfg, setCfg] = useState<AuthConfig | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const btnRef = useRef<HTMLDivElement | null>(null);
  const clientId = cfg?.provider === "google" ? cfg.client_id : null;

  //  One round trip on mount. If the backend predates auth entirely (404), treat it exactly like
  //  "not configured" rather than surfacing an error — an older server is not a failure state.
  useEffect(() => {
    let dead = false;
    (async () => {
      try {
        const c = await api.authConfig();
        if (dead) return;
        setCfg(c);
        setMe(await api.authMe());
      } catch {
        if (!dead) setMe({ signed_in: false, user: null, configured: false });
      }
    })();
    return () => { dead = true; };
  }, []);

  //   GATED ON `clientId`, which is null under cloudflare — so the Google Identity script is never
  //  even FETCHED there. That is the point: under Access the user is already identified, a second
  //  login would be the double-login this split exists to remove, and not loading the script is what
  //  lets the server drop `accounts.google.com` from the CSP entirely.
  useEffect(() => {
    if (!clientId || !me || me.signed_in || !btnRef.current) return;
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
            setBusy(true);
            setErr(null);
            try {
              setMe(await api.authSignIn(resp.credential));
            } catch (e) {
              setErr(String(e).includes("401")
                ? "Google rejected that sign-in. Try again."
                : "Sign-in failed.");
            } finally {
              setBusy(false);
            }
          },
        });
        gid.renderButton(btnRef.current, {
          type: "standard", theme: "outline", size: "medium", text: "signin", shape: "pill",
        });
      })
      .catch(() => { if (!dead) setErr("Google sign-in could not load."); });
    return () => { dead = true; };
  }, [clientId, me]);

  async function signOut() {
    setBusy(true);
    //   Under cloudflare, signing out is an edge navigation, not an API call. The session that
    //  admitted this user is Cloudflare's, held in the `CF_Authorization` cookie on the zone — this
    //  server cannot clear it, and `DELETE /api/auth/session` would clear a Google cookie that was
    //  never set, leaving the user signed in and the button looking broken. Local stores are wiped
    //  FIRST, because the navigation does not come back and anything not cleared now survives on a
    //  shared browser profile with the next person Access lets in.
    if (cfg?.provider === "cloudflare") {
      clearAskHistory();
      clearAskSession();
      clearAskKey();          //  the visitor's OWN credential — see lib/askKey.ts
      window.location.assign(cfg.logout_url || "/cdn-cgi/access/logout");
      return;
    }
    try {
      window.google?.accounts?.id?.disableAutoSelect();
      await api.authSignOut();
      //   Security, not housekeeping. Ask history is persisted to localStorage and answer bodies
      //  carry verbatim provenance sentences from a graph that is gated behind OAuth on an explicit

      //  browser profile — reopening the surface the sign-in gate exists to close. Cleared BEFORE
      //  the state flip so a render cannot briefly show a signed-out user their predecessor's
      //  questions. See lib/askHistory.ts.
      clearAskHistory();
      clearAskKey();          //  same rule on the Google path
      //   And the live answer, for the same reason. Since 2026-08-17 the Ask panel's current answer
      //  survives its own unmount in an in-memory store (`lib/askSession.ts`) so closing the panel no
      //  longer discards a paid result. That store outlives sign-out too unless it is cleared here —
      //  clearing history alone would leave the last answer's verbatim provenance sentences readable
      //  by whoever signs in next on this tab. Two stores, one security rule, one call site.
      clearAskSession();
      setMe({ signed_in: false, user: null, configured: true });
    } catch {
      setErr("Sign-out failed.");
    } finally {
      setBusy(false);
    }
  }

  if (!me) return <span className="chip"><span className="spin" /></span>;

  if (!me.configured) {
    return (
      <span className="chip" title={
        "No GOOGLE_CLIENT_ID is set on the server, so nothing is gated and every endpoint is open. "
        + "This is the expected local-development state."
      }>sign-in not configured</span>
    );
  }

  if (me.signed_in && me.user) {
    return (
      <span className="chip" style={{ gap: "var(--s2)", paddingRight: 4 }}>
        {me.user.picture
          ? <img src={me.user.picture} alt="" width={18} height={18}
                 style={{ borderRadius: 18, display: "block" }} />
          : null}
        <span style={{ maxWidth: 160, overflow: "hidden", textOverflow: "ellipsis",
                       whiteSpace: "nowrap" }}>{me.user.email}</span>
        <button className="btn" onClick={signOut} disabled={busy}
                style={{ padding: "1px 7px", fontSize: "var(--fs-xs)" }}>Sign out</button>
      </span>
    );
  }

  /*
   *  Configured, not signed in, and cloudflare is the provider — a state that should be
   * UNREACHABLE, and is therefore reported rather than papered over with a login button.
   * If Access is in front, every request that reaches this origin carries a valid assertion by
   * construction. Arriving here means one of exactly two things: the edge session expired
   * mid-visit (a reload re-challenges and fixes it), or the request never went through Cloudflare
   * at all — someone reached the origin directly. Rendering a Google button here would be actively
   * wrong: it would offer a second, weaker way in around the gate, which is the bypass
   * `POST /api/auth/session` now refuses with a 409.

*/
  if (cfg?.provider === "cloudflare") {
    return (
      <span className="chip" style={{ borderColor: "var(--warn)", color: "var(--warn)",
                                      gap: "var(--s2)" }}
            title={"This deployment authenticates at the edge via Cloudflare Access. No valid "
                 + "Access session was found on this request — either it expired, or this origin "
                 + "was reached without passing through Cloudflare."}>
        no Access session
        <button className="btn" onClick={() => window.location.reload()}
                style={{ padding: "1px 7px", fontSize: "var(--fs-xs)" }}>Reload</button>
      </span>
    );
  }

  return (
    <span style={{ display: "inline-flex", alignItems: "center", gap: "var(--s2)" }}>
      {err && <span className="chip" style={{ borderColor: "var(--neg)", color: "var(--neg)" }}>
        {err}
      </span>}
      {busy && <span className="spin" />}
      <div ref={btnRef} />
    </span>
  );
}
