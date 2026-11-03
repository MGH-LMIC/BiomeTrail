import { useEffect, useReducer } from "react";
import type { ReactNode } from "react";
import { publicSession } from "./lib/api.public";

export type PublicBoundaryState = { phase: "checking" | "ready" | "off"; generation: number; message: string };
export const INITIAL_BOUNDARY: PublicBoundaryState = { phase: "checking", generation: 0, message: "" };
type BoundaryAction = { type: "retry" } | { type: "ready"; generation: number }
  | { type: "off"; generation: number; message: string };

export function publicBoundaryReducer(state: PublicBoundaryState, action: BoundaryAction): PublicBoundaryState {
  if ("generation" in action && state.generation !== action.generation) return state;
  if (action.type === "retry") return { ...INITIAL_BOUNDARY, generation: state.generation + 1 };
  if (action.type === "off") return { phase: "off", generation: state.generation + 1, message: action.message };
  return { ...state, phase: "ready" };
}

/*
* Data/session policy only. The shared App owns every graph, control and evidence surface.
*/
export function PublicBoundary({ children }: { children: ReactNode }) {
  const [state, dispatch] = useReducer(publicBoundaryReducer, INITIAL_BOUNDARY);
  const { generation } = state;
  const enabled = state.phase !== "off";
  useEffect(() => {
    if (!enabled) return;
    let disposed = false;
    let checking = false;
    const unsubscribe = publicSession.subscribeUnavailable((message) => {
      if (!disposed) dispatch({ type: "off", generation,
        message: message || "Public access is paused. The graph and citations have been cleared from this view." });
    });
    publicSession.start();
    const check = async () => {
      if (disposed || checking) return;
      checking = true;
      try {
        const healthy = await publicSession.check();
        if (!disposed && healthy) dispatch({ type: "ready", generation });
        else if (!disposed) publicSession.stop("Public access is paused. The graph and citations have been cleared from this view.");
      } catch {
        if (!disposed) publicSession.stop("The public explorer is temporarily unavailable. The graph and citations have been cleared.");
      } finally { checking = false; }
    };
    void check();
    const interval = window.setInterval(check, 10000);
    const visible = () => { if (document.visibilityState === "visible") void check(); };
    window.addEventListener("focus", check); window.addEventListener("pageshow", check);
    document.addEventListener("visibilitychange", visible);
    return () => {
      disposed = true; unsubscribe(); window.clearInterval(interval);
      window.removeEventListener("focus", check); window.removeEventListener("pageshow", check);
      document.removeEventListener("visibilitychange", visible);
      publicSession.stop();
    };
  }, [enabled, generation]);

  if (state.phase === "ready") return <>{children}</>;
  return <main className="public-boundary" aria-live="assertive">
    {state.phase === "checking" ? <div role="status"><span className="spin" /> Checking public availability…</div>
      : <section className="card"><h1>Public access is paused</h1><p>{state.message}</p>
        <button className="btn" onClick={() => dispatch({ type: "retry" })}>Check availability</button>
        <p className="dim">BiomeTrail implementation by Junseong Lee</p></section>}
  </main>;
}
