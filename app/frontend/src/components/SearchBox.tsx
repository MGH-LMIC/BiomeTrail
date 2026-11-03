import { useEffect, useRef, useState } from "react";
import { api } from "../lib/api";

/*
 * SEARCH — 4,969 nodes and, until now, no way to find one. Table stakes.
 * Debounced, keyboard-navigable, and it reports honestly when a hit exists in the STORE but not in
 * the CURRENT VIEW: the graph is filtered (mechanistic by default, min-degree, lane), so a node can
 * be real and still absent from what is rendered. Saying "not in this view" is the difference
 * between a working filter and an apparently broken search.

*/
export function SearchBox(props: {
  onPick: (id: string) => void;
  /*
* Public snapshots keep stable local IDs separate from human labels.
*/
  pickById?: boolean;
  placeholder?: string;
  /*
* ids present in the CURRENT rendered view, so a hit outside it can be labelled rather than
   *  silently focused on nothing.
*/
  visible: Set<string>;
}) {
  const { onPick, visible, pickById = false, placeholder } = props;
  const [q, setQ] = useState("");
  const [res, setRes] = useState<{ name: string; label: string; id: string }[]>([]);
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [cursor, setCursor] = useState(0);
  const box = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (q.trim().length < 2) { setRes([]); return; }
    let dead = false;
    setBusy(true);
    const t = setTimeout(() => {
      api.search(q.trim())
        .then((d) => { if (!dead) { setRes(d.results); setOpen(true); setCursor(0); } })
        .catch(() => { if (!dead) setRes([]); })
        .finally(() => { if (!dead) setBusy(false); });
    }, 220);
    return () => { dead = true; clearTimeout(t); };
  }, [q]);

  useEffect(() => {
    const away = (e: MouseEvent) => {
      if (box.current && !box.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", away);
    return () => document.removeEventListener("mousedown", away);
  }, []);

  const choose = (r: { name: string; id: string }) => { onPick(pickById ? r.id : r.name); setOpen(false); };

  return (
    /*
  A HARD `width: 260` here was the root cause of the header overflow, not the focus chip.
     * A fixed width cannot participate in flex shrinking, so when the focus chip appeared the
     * header had exactly one elastic item left and every pixel of the deficit landed on it: the
     * chip collapsed to "focused: x" while this field kept its full 260px, and before that the
     * nav buttons wrapped. Making the field responsive gives the row somewhere to give.
*/
    <div ref={box} style={{ position: "relative", width: "clamp(150px, 17vw, 260px)" }}>
      <input
        className="field" value={q} placeholder={placeholder ?? "Search — butyrate, TLR4, CHEBI:17968"}
        aria-label={placeholder ?? "Search entities"} maxLength={pickById ? 120 : undefined}
        onChange={(e) => setQ(e.target.value)}
        onFocus={() => res.length && setOpen(true)}
        onKeyDown={(e) => {
          if (e.key === "ArrowDown") { e.preventDefault(); setCursor((c) => Math.min(c + 1, res.length - 1)); }
          else if (e.key === "ArrowUp") { e.preventDefault(); setCursor((c) => Math.max(c - 1, 0)); }
          else if (e.key === "Enter" && res[cursor]) choose(res[cursor]);
          else if (e.key === "Escape") setOpen(false);
        }}
      />
      {busy && <span className="spin" style={{ position: "absolute", right: 9, top: 8 }} />}
      {open && res.length > 0 && (
        <div className="card fade-in" style={{
          position: "absolute", top: "calc(100% + 4px)", left: 0, right: 0, zIndex: 40,
          maxHeight: 320, overflowY: "auto", boxShadow: "var(--shadow)", padding: "var(--s1)",
        }}>
          {res.map((r, i) => {
            const inView = visible.has(pickById ? r.id : r.name) || visible.has(api.viewId(r.name));
            return (
              <button key={`${r.id}|${r.name}`} className="row-hover"
                      onMouseEnter={() => setCursor(i)} onClick={() => choose(r)}
                      style={{
                        display: "flex", alignItems: "baseline", gap: "var(--s2)", width: "100%",
                        background: i === cursor ? "var(--panel-2)" : "transparent",
                        border: 0, cursor: "pointer", textAlign: "left",
                        padding: "var(--s2) var(--s3)", color: "var(--ink)",
                      }}>
                <span style={{ flex: 1 }}>{r.name}</span>
                <span className="chip">{r.label}</span>
                {!inView && (
                  <span className="chip" style={{ color: "var(--warn)", borderColor: "var(--warn)" }}>
                    not in this view
                  </span>
                )}
              </button>
            );
          })}
        </div>
      )}
      {open && !busy && q.trim().length >= 2 && res.length === 0 && (
        <div className="card fade-in" style={{
          position: "absolute", top: "calc(100% + 4px)", left: 0, right: 0, zIndex: 40,
          padding: "var(--s3)", color: "var(--ink-2)", boxShadow: "var(--shadow)",
        }}>No node matches that.</div>
      )}
    </div>
  );
}
