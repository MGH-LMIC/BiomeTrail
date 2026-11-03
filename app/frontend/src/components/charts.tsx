import { useCallback, useRef, useState } from "react";

/*
 * CHART PRIMITIVES — inline SVG and flex divs, no chart library.
 * The frontend has exactly ONE runtime dependency (`react-force-graph-3d`). Five chart shapes is
 * ~200 lines here against ~500 KB for a charting package, and a dependency added to draw a bar is
 * a dependency that later has to be upgraded, audited and shipped.
 *  Every value renders its absolute count and its percentage of a stated denominator.
 * A bare percentage with no denominator is the reporting failure this project has already recorded
 * more than once — `0/n with a CI` and `clean` are different findings, and so are "12%" and
 * "12% of the 66.9% that carry the field at all".

*/

const pct = (n: number, total: number) => (total > 0 ? (100 * n) / total : 0);
const fmt = (n: number) => n.toLocaleString();

/*
* One headline number. `sub` carries the denominator or the caveat — it is not decoration.
*/
export function StatTile(props: { label: string; value: string | number; sub?: string;
                                  accent?: string }) {
  const { label, value, sub, accent } = props;
  return (
    <div style={{
      padding: "var(--s3) var(--s4)", borderRadius: "var(--r2)",
      border: "1px solid var(--glass-line)", background: "var(--panel-2)", minWidth: 0,
    }}>
      {/*
  The label wraps rather than truncating. It was `nowrap` + ellipsis, so in
        * a six-tile row " papers harvested" rendered as "PAPERS HARV…" — a stat tile whose label
        * is cut off is a number with no name, which is worse than a taller tile. Two lines is the
        * cap; the grid's `minmax` already keeps tiles from getting narrow enough to need three.
*/}
      <div className="ed-kicker" style={{ overflow: "hidden", display: "-webkit-box",
                                          WebkitLineClamp: 2, WebkitBoxOrient: "vertical",
                                          lineHeight: 1.3 }}>{label}</div>
      <div style={{ fontSize: 24, fontWeight: 600, letterSpacing: "-.02em", marginTop: 2,
                    color: accent ?? "var(--ink)" }}>
        {typeof value === "number" ? fmt(value) : value}
      </div>
      {sub && <div className="dim" style={{ fontSize: "var(--fs-xs)", marginTop: 2,
                                            lineHeight: 1.35 }}>{sub}</div>}
    </div>
  );
}

export interface BarRow { key: string; n: number; note?: string; color?: string }

/*
 * Horizontal bars. Widths are div widths rather than SVG rects so they animate cheaply and reflow
 * with the panel. Bars are scaled to the LARGEST row, while the percentage shown is of `total` —
 * scaling the bar to the total would render eight invisible slivers next to one full-width bar.

*/
export function BarList(props: {
  rows: BarRow[];
  total: number;
  onPick?: (key: string) => void;
  activeKey?: string | null;
  emptyNote?: string;
  maxRows?: number;
  /*
* Stamped onto every row as `data-bar-group`. Verification must be able to sum ONE distribution
   *  — an unscoped selector adds lanes, classes and edge types together and compares the total
   *  against a link count it was never supposed to match.
*/
  group?: string;
}) {
  const { rows, total, onPick, activeKey, emptyNote, maxRows, group } = props;
  const shown = maxRows ? rows.slice(0, maxRows) : rows;
  const peak = Math.max(1, ...shown.map((r) => r.n));

  if (!shown.length) {
    return <div className="dim" style={{ fontSize: "var(--fs-sm)", padding: "var(--s2) 0" }}>
      {emptyNote ?? "Nothing in the current view."}
    </div>;
  }

  return (
    <div style={{ display: "grid", gap: 5 }}>
      {shown.map((r) => {
        const active = activeKey === r.key;
        const clickable = !!onPick;
        return (
          <button
            key={r.key}
            onClick={clickable ? () => onPick!(r.key) : undefined}
            disabled={!clickable}
            aria-pressed={clickable ? active : undefined}
            title={clickable ? `Filter the graph to ${r.key}` : r.key}
            style={{
              display: "block", width: "100%", textAlign: "left", border: 0, padding: "3px 6px",
              borderRadius: "var(--r1)", cursor: clickable ? "pointer" : "default",
              background: active ? "var(--panel-2)" : "transparent",
              outline: active ? "1px solid var(--accent)" : "none",
              transition: "background var(--dur) var(--ease)",
            }}
            className={clickable ? "row-hover" : undefined}
            data-testid="bar-row"
            data-bar-group={group}
            data-bar-key={r.key}
            data-bar-n={r.n}
          >
            <div style={{ display: "flex", alignItems: "baseline", gap: "var(--s2)" }}>
              <span style={{ flex: 1, minWidth: 0, fontSize: "var(--fs-sm)", overflow: "hidden",
                             textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{r.key}</span>
              <span className="mono" style={{ fontSize: "var(--fs-xs)", color: "var(--ink-2)" }}>
                {fmt(r.n)}
              </span>
              <span className="mono dim" style={{ fontSize: "var(--fs-xs)", width: 46,
                                                  textAlign: "right" }}>
                {pct(r.n, total).toFixed(1)}%
              </span>
            </div>
            <div style={{ height: 5, borderRadius: 5, background: "var(--line)", marginTop: 3,
                          overflow: "hidden" }}>
              <div style={{
                width: `${(100 * r.n) / peak}%`, height: "100%", borderRadius: 5,
                background: r.color ?? "var(--accent)",
                transition: "width var(--dur) var(--ease)",
              }} />
            </div>
            {r.note && <div className="dim" style={{ fontSize: "var(--fs-xs)", marginTop: 1 }}>
              {r.note}
            </div>}
          </button>
        );
      })}
    </div>
  );
}

/*
 * Vertical histogram for ordered buckets.
 * Buckets with n=0 still render a labelled empty column. A missing column and a zero column are
 * different findings, and collapsing them would make an empty bucket look like a bucket that does
 * not exist.

*/
export function Histogram(props: { rows: { bucket: string; n: number }[]; total: number;
                                   color?: string }) {
  const { rows, total, color } = props;
  const peak = Math.max(1, ...rows.map((r) => r.n));
  return (
    //   The bar needs a track with a definite height.
    //  The first version put `height: <pct>%` directly on the bar inside a column that was sized to
    //  its own content (the container used `align-items: flex-end`). A percentage height resolves
    //  against the parent's height, and against an `auto` parent it resolves to nothing — so every
    //  bar rendered at zero while the labels and percentages above them looked perfectly correct.
    //  The `flex: 1` track below has a resolved height, which is what makes the percentage mean
    //  something.
    <div style={{ display: "flex", gap: 6, alignItems: "stretch", height: 150 }}>
      {rows.map((r) => (
        <div key={r.bucket} style={{ flex: 1, height: "100%", display: "flex",
                                     flexDirection: "column", alignItems: "center", gap: 4,
                                     minWidth: 0 }}
             title={`${fmt(r.n)} links (${pct(r.n, total).toFixed(1)}%) with support ${r.bucket}`}>
          <span className="mono dim" style={{ fontSize: 10, flex: "0 0 auto" }}>
            {r.n > 0 ? `${pct(r.n, total).toFixed(0)}%` : ""}
          </span>
          <div style={{ flex: 1, width: "100%", minHeight: 0, display: "flex",
                        alignItems: "flex-end" }}>
            <div data-testid="histogram-bar" data-bar-n={r.n} style={{
              width: "100%", height: `${Math.max(r.n > 0 ? 2 : 1, (100 * r.n) / peak)}%`,
              background: r.n > 0 ? (color ?? "var(--accent)") : "var(--line)",
              borderRadius: "3px 3px 0 0", transition: "height var(--dur) var(--ease)",
            }} />
          </div>
          <span className="mono dim" style={{ fontSize: 10, whiteSpace: "nowrap",
                                              flex: "0 0 auto" }}>{r.bucket}</span>
        </div>
      ))}
    </div>
  );
}

/*
* Proportional split as a single stacked bar — cheaper to read than a pie at this size.
*/
export function SplitBar(props: { parts: { label: string; n: number; color: string }[];
                                  total: number }) {
  const { parts, total } = props;
  const live = parts.filter((p) => p.n > 0);
  return (
    <div>
      <div style={{ display: "flex", height: 10, borderRadius: 10, overflow: "hidden",
                    background: "var(--line)" }}>
        {live.map((p) => (
          <div key={p.label} title={`${p.label}: ${fmt(p.n)} (${pct(p.n, total).toFixed(1)}%)`}
               style={{ width: `${pct(p.n, total)}%`, background: p.color }} />
        ))}
      </div>
      <div style={{ display: "flex", flexWrap: "wrap", gap: "var(--s3)", marginTop: "var(--s2)" }}>
        {parts.map((p) => (
          <span key={p.label} style={{ display: "inline-flex", alignItems: "center", gap: 5,
                                       fontSize: "var(--fs-xs)" }}>
            <span style={{ width: 8, height: 8, borderRadius: 8, background: p.color,
                           flex: "0 0 8px" }} />
            <span className="muted">{p.label}</span>
            <span className="mono dim">{fmt(p.n)} · {pct(p.n, total).toFixed(1)}%</span>
          </span>
        ))}
      </div>
    </div>
  );
}

/*
 * ── DONUT ─────────────────────────────────────────────────────────────────────────────────────
 *  Every segment is labelled in text, and that is a correctness requirement here, not polish.
 * the earlier deliverables already use, so this chart MUST NOT repaint it (a reader who learned
 * "Microbe is teal" on the canvas would be misled by a second hue here). Measured against the
 * categorical checks it does not pass cleanly: Receptor `#e76f51` and Transporter `#cc6b9c` sit at
 * ΔE 11.6 for NORMAL vision — below the 15 floor, i.e. hard to tell apart even with full colour
 * vision — and those two classes are ADJACENT in `LAYER_ORDER`, so they land next to each other in
 * this legend by construction. CVD separation itself passes (10.1 deutan).
 * The resolution is secondary encoding rather than a repaint: the swatch never carries identity
 * alone. Name, absolute count and percentage are printed on every row, so the chart is readable
 * with the colour channel entirely ignored. Repainting the class palette is a product-wide
 * decision and does not belong inside a dashboard change.
 *  A true-proportion sliver is left as a sliver. Outcome is 0.1% of nodes in some views; giving
 * it a minimum sweep so it becomes visible would misstate the quantity the chart exists to state.
 * The legend carries its number instead.

*/
export function Donut(props: {
  rows: BarRow[];
  total: number;
  /*
* Centre figure. Defaults to `total`; pass a label when the centre means something else.
*/
  centerLabel?: string;
  size?: number;
  group?: string;
}) {
  const { rows, total, centerLabel, size = 168, group } = props;
  const live = rows.filter((r) => r.n > 0);
  const sum = live.reduce((a, r) => a + r.n, 0);

  if (!live.length || sum <= 0) {
    return <div className="dim" style={{ fontSize: "var(--fs-sm)", padding: "var(--s2) 0" }}>
      Nothing in the current view.
    </div>;
  }

  const cx = size / 2, cy = size / 2;
  const rOuter = size / 2 - 2;
  const rInner = rOuter * 0.62;
  /*
* 2px of SURFACE between fills, expressed as the angle that subtends 2px at the outer radius.
   *  Clamped so a sliver cannot be consumed entirely by its own separator.
*/
  const gap = Math.min(0.018, 2 / rOuter);

  let cursor = -Math.PI / 2;  //  12 o'clock
  const segs = live.map((r) => {
    const sweep = (2 * Math.PI * r.n) / sum;
    const a0 = cursor, a1 = cursor + sweep;
    cursor = a1;
    return { row: r, a0, a1, sweep };
  });

  const arc = (a0: number, a1: number) => {
    const pt = (rad: number, ang: number) => [cx + rad * Math.cos(ang), cy + rad * Math.sin(ang)];
    const large = a1 - a0 > Math.PI ? 1 : 0;
    const [x0, y0] = pt(rOuter, a0), [x1, y1] = pt(rOuter, a1);
    const [x2, y2] = pt(rInner, a1), [x3, y3] = pt(rInner, a0);
    return `M${x0} ${y0} A${rOuter} ${rOuter} 0 ${large} 1 ${x1} ${y1} `
         + `L${x2} ${y2} A${rInner} ${rInner} 0 ${large} 0 ${x3} ${y3} Z`;
  };

  return (
    <div style={{ display: "flex", gap: "var(--s5)", alignItems: "center", flexWrap: "wrap" }}>
      <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`} role="img"
           aria-label={`Distribution across ${live.length} categories, total ${fmt(sum)}`}
           style={{ flex: "0 0 auto" }}>
        {segs.map(({ row, a0, a1, sweep }) => (
          <path
            key={row.key}
            /*
 The separator is taken off the END of each sweep, so segment starts stay exact and
               rounding cannot drift the ring open over many small slices.
*/
            d={arc(a0, Math.max(a0 + sweep * 0.05, a1 - gap))}
            fill={row.color ?? "var(--accent)"}
            data-testid="donut-seg"
            data-bar-group={group}
            data-bar-key={row.key}
            data-bar-n={row.n}
          >
            <title>{`${row.key}: ${fmt(row.n)} (${pct(row.n, total).toFixed(1)}%)`}</title>
          </path>
        ))}
        {/*
 Centre figure. Proportional digits, same sans as everything else — a display face here
            reads as decoration.
*/}
        <text x={cx} y={cy - 2} textAnchor="middle" dominantBaseline="middle"
              style={{ fontSize: 21, fontWeight: 600, letterSpacing: "-.02em", fill: "var(--ink)" }}>
          {fmt(total)}
        </text>
        <text x={cx} y={cy + 16} textAnchor="middle" dominantBaseline="middle"
              style={{ fontSize: 10, letterSpacing: ".06em", textTransform: "uppercase",
                       fill: "var(--ink-3)" }}>
          {centerLabel ?? "total"}
        </text>
      </svg>

      {/*
 The legend is the chart for anything below a few percent. Two columns of rows, each
          carrying swatch + name + count + share, so identity never rests on the hue.
*/}
      <div style={{ flex: "1 1 220px", minWidth: 200, display: "grid", gap: 3 }}>
        {live.map((r) => (
          <div key={r.key} data-testid="donut-legend-row" data-bar-key={r.key} data-bar-n={r.n}
               style={{ display: "flex", alignItems: "baseline", gap: "var(--s2)",
                        fontSize: "var(--fs-sm)" }}>
            <span aria-hidden="true" style={{ width: 9, height: 9, borderRadius: 3, flex: "0 0 9px",
                                              background: r.color ?? "var(--accent)",
                                              transform: "translateY(1px)" }} />
            <span style={{ flex: 1, minWidth: 0, overflow: "hidden", textOverflow: "ellipsis",
                           whiteSpace: "nowrap" }}>{r.key}</span>
            <span className="mono" style={{ fontSize: "var(--fs-xs)", color: "var(--ink-2)",
                                            fontVariantNumeric: "tabular-nums" }}>{fmt(r.n)}</span>
            <span className="mono dim" style={{ fontSize: "var(--fs-xs)", width: 46,
                                                textAlign: "right",
                                                fontVariantNumeric: "tabular-nums" }}>
              {pct(r.n, total).toFixed(1)}%
            </span>
          </div>
        ))}
      </div>
    </div>
  );
}

/*
 * ── TREEMAP ───────────────────────────────────────────────────────────────────────────────────
 * Proportional AREA for a wide, long-tailed set. Used for edge types, where fifteen ranked bars is
 * a scroll and the tail is the interesting part.
 *  It is not coloured by category. Fifteen categorical hues is past the point where adjacent
 * classes blur, and colouring each cell darker-where-bigger would double-encode area as hue — the
 * chart already shows magnitude. The fill carries the one genuinely meaningful two-way split the
 * data has: `mechanistic` versus `association`, which is the tier distinction the whole product is
 * organised around. Two classes, each in the legend.
 *  A label is drawn only where it fits with padding. A clipped or overflowing in-cell label is
 * worse than none — it reads as a rendering fault and can truncate a name into a different one.
 * Anything too small carries its full text in the tooltip and stays reachable in the table view.
 * Squarified layout (Bruls et al.): lay each row along the shorter side and close it when adding
 * the next item would worsen the row's worst aspect ratio. Plain slice-and-dice produces long thin
 * slivers that cannot be compared by area at all.

*/
export function Treemap(props: {
  rows: BarRow[];
  total: number;
  height?: number;
  group?: string;
}) {
  const { rows, total, height = 220, group } = props;
  /*
   *  Laid out in real pixels and rendered as divs — both halves are bug fixes (2026-08-18,
   * operator-reported: *"Edge types is broken, the text feels weird"*).
   * This was an SVG with `viewBox="0 0 100 100"` and `preserveAspectRatio="none"`, which is fine for
   * rectangles and catastrophic for everything else. Measured on the live panel: the box renders
   * 953x220, so the viewBox scales x by 9.53 and y by 2.20 — **every glyph was stretched 4.33x wider
   * than tall.** An in-cell label is exactly the thing a reader looks at, so the distortion read as
   * "broken" long before anyone worked out why. (An earlier comment here claimed the text was
   * "counter-scaled into the same unit box". It was not — `vectorEffect` affects stroke width, not
   * glyph geometry. That comment was wrong and is deleted rather than softened.)
   * The second, quieter half: squarify optimises for square-ish cells **in the space it lays out
   * in**. Laying out in a 100x100 unit box and then stretching 4.33x means the algorithm was
   * carefully producing squares that rendered as slabs — the aspect-ratio work it exists to do was
   * being undone by the projection. Measuring the container and laying out in its true pixel
   * dimensions is what makes the squarify mean anything.

*/
  //  `boxW`, not `w` — the squarify loop below owns `w` as its remaining-width cursor.
  const [boxW, setBoxW] = useState(0);
  /*
   *  A callback ref, not `useRef` + `useEffect([])`, and this exact bug is already documented in
   * THIS REPOSITORY — `App.tsx`'s ResizeObserver carries the same note.
   * With `useEffect(..., [])` the observer attaches ONCE, on mount. On the dashboard's first render
   * `links` is still empty (`shown` is null and `full` has not resolved), so this component takes
   * the no-data branch — which carries NO ref — and the effect runs with `hostRef.current === null`,
   * bails, and never re-runs. When the payload arrives and the real element finally mounts, nothing
   * is observing it: `boxW` stays 0 forever and the treemap renders a permanently empty 953x220 box.
   * Measured exactly that: placeholder present at full width, zero children, no error.
   * A callback ref fires on every mount and unmount of the node itself, so attachment cannot race
   * the data. The observer is disconnected on detach rather than leaked.

*/
  const roRef = useRef<ResizeObserver | null>(null);
  const setHost = useCallback((el: HTMLDivElement | null) => {
    roRef.current?.disconnect();
    roRef.current = null;
    if (!el) return;
    const ro = new ResizeObserver(([e]) => setBoxW(Math.round(e.contentRect.width)));
    ro.observe(el);
    roRef.current = ro;
  }, []);

  const live = rows.filter((r) => r.n > 0);
  if (!live.length) {
    return <div className="dim" style={{ fontSize: "var(--fs-sm)", padding: "var(--s2) 0" }}>
      Nothing in the current view.
    </div>;
  }
  //  First paint has no measurement yet; reserve the box so the panel does not jump when it arrives.
  if (!boxW) return <div ref={setHost} style={{ width: "100%", height }} />;

  const W = boxW, H = height;
  const sum = live.reduce((a, r) => a + r.n, 0);
  const items = live.map((r) => ({ row: r, area: (r.n / sum) * W * H }));

  type Cell = { row: BarRow; x: number; y: number; w: number; h: number };
  const cells: Cell[] = [];
  const worst = (row: number[], side: number, scale: number) => {
    const s = row.reduce((a, b) => a + b, 0) * scale;
    if (s <= 0) return Infinity;
    const mx = Math.max(...row) * scale, mn = Math.min(...row) * scale;
    return Math.max((side * side * mx) / (s * s), (s * s) / (side * side * mn));
  };

  let x = 0, y = 0, w = W, h = H;
  let queue = [...items];
  while (queue.length) {
    const side = Math.min(w, h);
    const row: typeof queue = [];
    while (queue.length) {
      const next = [...row, queue[0]];
      if (row.length &&
          worst(next.map((i) => i.area), side, 1) > worst(row.map((i) => i.area), side, 1)) break;
      row.push(queue.shift()!);
    }
    const rowArea = row.reduce((a, i) => a + i.area, 0);
    if (w >= h) {
      const rw = rowArea / h;
      let cy = y;
      for (const it of row) {
        const ch = (it.area / rowArea) * h;
        cells.push({ row: it.row, x, y: cy, w: rw, h: ch });
        cy += ch;
      }
      x += rw; w -= rw;
    } else {
      const rh = rowArea / w;
      let cx2 = x;
      for (const it of row) {
        const cw = (it.area / rowArea) * w;
        cells.push({ row: it.row, x: cx2, y, w: cw, h: rh });
        cx2 += cw;
      }
      y += rh; h -= rh;
    }
    queue = queue.filter((i) => !row.includes(i));
  }

  /*
* Cells too small to hold their own label — see the tail list below.
*/
  const unlabelled = cells.filter((c) => !(c.w - 2 > 74 && c.h - 2 > 30)).map((c) => c.row);

  return (
    <>
    <div ref={setHost} role="img"
         aria-label={`Proportional area across ${live.length} categories`}
         style={{ position: "relative", width: "100%", height }}>
      {cells.map((c) => {
        //  2px of SURFACE between fills — the mark spec's separator, in real pixels now, halved per
        //  side so adjacent cells total 2px and never eat a small cell entirely.
        const g = 1;
        const cw = Math.max(0, c.w - g * 2), ch = Math.max(0, c.h - g * 2);
        //  A label is drawn ONLY where it fits with padding. A clipped in-cell label is worse than
        //  none — it reads as a rendering fault and can truncate a name into a different one. These
        //  are real px against a real font size, so the test is meaningful rather than a guess in
        //  stretched units.
        const fits = cw > 74 && ch > 30;
        const fitsCount = cw > 74 && ch > 44;
        //  Rough char budget at 11px in the available width, so the label is elided rather than
        //  overflowing its cell.
        const maxChars = Math.max(4, Math.floor((cw - 12) / 6.2));
        const label = c.row.key.length > maxChars
          ? `${c.row.key.slice(0, maxChars - 1)}…` : c.row.key;
        return (
          <div key={c.row.key} data-testid="treemap-cell" data-bar-group={group}
               data-bar-key={c.row.key} data-bar-n={c.row.n}
               title={`${c.row.key}: ${fmt(c.row.n)} (${pct(c.row.n, total).toFixed(1)}%)`}
               style={{
                 position: "absolute", left: c.x + g, top: c.y + g, width: cw, height: ch,
                 background: c.row.color ?? "var(--accent)", opacity: 0.88, borderRadius: 3,
                 overflow: "hidden", padding: "5px 6px", boxSizing: "border-box",
               }}>
            {fits && (
              /*
 Dark ink on a saturated fill. The cells carry tier hues at 0.88 opacity, all of
                 which are light enough that near-black text clears contrast comfortably.
*/
              <div style={{ color: "#0b0f16", lineHeight: 1.25, pointerEvents: "none" }}>
                <div style={{ fontSize: 11, fontWeight: 600, whiteSpace: "nowrap" }}>{label}</div>
                {fitsCount && (
                  <div className="mono" style={{ fontSize: 10, opacity: 0.72,
                                                 fontVariantNumeric: "tabular-nums" }}>
                    {fmt(c.row.n)} · {pct(c.row.n, total).toFixed(1)}%
                  </div>
                )}
              </div>
            )}
          </div>
        );
      })}
    </div>

    {/*
 ── the tail, in text ────────────────────────────────────────────────────────────────────
      *  A tooltip must never be the only way to read a value. Cells below the label threshold are
      * indistinguishable coloured rectangles, and "hover to find out" fails keyboard users, touch
      * users and anyone scanning the panel — the long tail is exactly what a treemap is chosen to
      * show, so hiding its identities defeats the form. This is the table-view twin: every
      * unlabelled cell, named, with its count and share.
*/}
    {unlabelled.length > 0 && (
      <div style={{ display: "flex", flexWrap: "wrap", gap: "var(--s1) var(--s3)",
                    marginTop: "var(--s3)" }}>
        <span className="dim" style={{ fontSize: "var(--fs-xs)" }}>too small to label —</span>
        {unlabelled.map((r) => (
          <span key={r.key} data-testid="treemap-tail" data-bar-key={r.key} data-bar-n={r.n}
                style={{ display: "inline-flex", alignItems: "center", gap: 5,
                         fontSize: "var(--fs-xs)" }}>
            <span aria-hidden="true" style={{ width: 7, height: 7, borderRadius: 2, flex: "0 0 7px",
                                              background: r.color ?? "var(--accent)" }} />
            <span className="muted">{r.key}</span>
            <span className="mono dim" style={{ fontVariantNumeric: "tabular-nums" }}>
              {fmt(r.n)} · {pct(r.n, total).toFixed(1)}%
            </span>
          </span>
        ))}
      </div>
    )}
    </>
  );
}

/*
 * ── dot plot with intervals ───────────────────────────────────────────────────────────────────
 * A measured RATE and its uncertainty, on one shared 0–100 axis.
 *  This replaces a plain bar, and the reason is that a bar discards the interval. Every precision
 * figure in this project carries a Wilson 95% CI, and the panel's own lede states that a rate
 * without one is not a measurement — then drew a solid bar to the point estimate, which asserts a
 * precision the audit never claimed. 90.7% [86.2, 93.8] on n=200 and 90.0% on n=10 are different
 * findings and rendered identically. The whisker IS the finding.
 * `n` is printed on every row for the same reason: an interval without its sample size invites the
 * reader to compare two rates that are not comparable.

*/
export interface DotRow {
  key: string;
  value: number;                    //  0..100
  ci?: [number, number] | null;
  n?: number;
  note?: string;
  color?: string;
  /*
* Right-hand context, e.g. how many edges sit in this lane.
*/
  meta?: string;
}

export function DotPlot(props: {
  rows: DotRow[];
  /*
* Axis ticks. Defaults to 0/25/50/75/100.
*/
  ticks?: number[];
  emptyNote?: string;
  group?: string;
}) {
  const { rows, ticks = [0, 25, 50, 75, 100], emptyNote, group } = props;
  if (!rows.length) {
    return <div className="dim" style={{ fontSize: "var(--fs-sm)", padding: "var(--s2) 0" }}>
      {emptyNote ?? "Nothing measured in the current view."}
    </div>;
  }
  const clamp = (v: number) => Math.max(0, Math.min(100, v));

  return (
    <div style={{ display: "grid", gap: 2 }}>
      {/*
 Axis first, so the reader has the scale before the first value. Solid hairlines — a
          dashed grid reads as a threshold or a projection when it is only a grid.
*/}
      <div style={{ display: "flex", alignItems: "center", gap: "var(--s3)",
                    paddingBottom: 2, marginBottom: 2 }}>
        <span style={{ flex: "0 0 34%", minWidth: 0 }} />
        <div style={{ flex: 1, position: "relative", height: 12 }}>
          {ticks.map((t) => (
            <span key={t} className="mono dim" style={{
              position: "absolute", left: `${t}%`, transform: "translateX(-50%)",
              fontSize: 9, fontVariantNumeric: "tabular-nums",
            }}>{t}</span>
          ))}
        </div>
        <span style={{ flex: "0 0 78px" }} />
      </div>

      {rows.map((r) => {
        const c = r.color ?? "var(--accent)";
        const lo = r.ci ? clamp(r.ci[0]) : null;
        const hi = r.ci ? clamp(r.ci[1]) : null;
        return (
          <div key={r.key} className="row-hover" data-testid="dot-row" data-bar-group={group}
               data-bar-key={r.key} data-bar-n={r.value}
               title={`${r.key} — ${r.value}%`
                    + (r.ci ? ` [${r.ci[0]}, ${r.ci[1]}]` : "")
                    + (r.n != null ? ` · n=${r.n}` : "")}
               style={{ display: "flex", alignItems: "center", gap: "var(--s3)",
                        padding: "3px 4px", borderRadius: "var(--r1)" }}>
            <span style={{ flex: "0 0 34%", minWidth: 0, fontSize: "var(--fs-sm)",
                           overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
              {r.key}
            </span>
            {/*
 The plot. Hit target is the whole row, not the 9px dot.
*/}
            <div style={{ flex: 1, position: "relative", height: 18 }}>
              {ticks.map((t) => (
                <span key={t} aria-hidden="true" style={{
                  position: "absolute", left: `${t}%`, top: 0, bottom: 0, width: 1,
                  background: "var(--line)",
                }} />
              ))}
              {lo != null && hi != null && (
                <span aria-hidden="true" style={{
                  position: "absolute", left: `${lo}%`, width: `${Math.max(0, hi - lo)}%`,
                  top: "50%", height: 2, marginTop: -1, background: c, opacity: 0.42,
                  borderRadius: 2,
                }} />
              )}
              {/*
 End caps make the interval read as an interval rather than a shadow.
*/}
              {lo != null && hi != null && [lo, hi].map((e, i) => (
                <span key={i} aria-hidden="true" style={{
                  position: "absolute", left: `${e}%`, top: 4, bottom: 4, width: 1,
                  background: c, opacity: 0.55,
                }} />
              ))}
              <span aria-hidden="true" style={{
                position: "absolute", left: `${clamp(r.value)}%`, top: "50%",
                width: 9, height: 9, marginLeft: -4.5, marginTop: -4.5, borderRadius: 9,
                background: c,
                /*
 2px surface ring so a dot sitting on its own whisker still separates from it.
*/
                boxShadow: "0 0 0 2px var(--panel)",
              }} />
            </div>
            <span className="mono" style={{ flex: "0 0 78px", textAlign: "right", fontSize: "var(--fs-xs)",
                                            color: c, fontVariantNumeric: "tabular-nums" }}>
              {r.value.toFixed(1)}%
            </span>
          </div>
        );
      })}

      {/*
 The numbers the plot cannot hold, kept on the page rather than in a tooltip — a tooltip
          must enhance a value, never be the only way to reach it.
*/}
      <div style={{ display: "grid", gap: 1, marginTop: "var(--s2)" }}>
        {rows.filter((r) => r.ci || r.n != null || r.meta || r.note).map((r) => (
          <div key={r.key} className="dim" style={{ fontSize: 10, display: "flex", gap: "var(--s2)",
                                                    flexWrap: "wrap" }}>
            <span style={{ flex: "0 0 34%", minWidth: 0, overflow: "hidden",
                           textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{r.key}</span>
            <span className="mono">
              {r.ci ? `95% CI [${r.ci[0]}, ${r.ci[1]}]` : "no interval"}
              {r.n != null ? ` · n=${r.n}` : ""}
              {r.meta ? ` · ${r.meta}` : ""}
            </span>
            {r.note && <span>{r.note}</span>}
          </div>
        ))}
      </div>
    </div>
  );
}

/*
 * ── DIVERGING BARS ────────────────────────────────────────────────────────────────────────────
 * Two opposed magnitudes off a shared centre. Used for outcomes carrying contradictory evidence,
 * where the BALANCE is the finding and a single ranked bar can only show the volume.
 *  It ranks by disagreement, never by which side is right, and nothing here is dropped, resolved
 * or ordered away. In biology opposing reports are frequently context-dependent truths rather than
 * errors — a chart that resolved them by majority would destroy real conditional mechanism, which
 * is the failure `find_contradictions` exists to avoid. Both sides are drawn at full weight.
 * Poles are the established polarity hues (warm terracotta / cool periwinkle), which is what the
 * 3D canvas already uses for signed association edges — so a reader arrives here already knowing
 * which side is which. Warm-versus-cool is what makes them read as opposite; the centre is a
 * neutral rule, never a third hue.

*/
export function DivergingBars(props: {
  rows: { key: string; left: number; right: number; note?: string }[];
  leftLabel: string;
  rightLabel: string;
  leftColor: string;
  rightColor: string;
  /*
* Rendered under a row when it is expanded. Returning null keeps the row non-expandable.
*/
  renderExpanded?: (key: string) => React.ReactNode;
  expandedKey?: string | null;
  onToggle?: (key: string) => void;
  emptyNote?: string;
  group?: string;
}) {
  const { rows, leftLabel, rightLabel, leftColor, rightColor,
          renderExpanded, expandedKey, onToggle, emptyNote, group } = props;
  if (!rows.length) {
    return <div className="dim" style={{ fontSize: "var(--fs-sm)", padding: "var(--s2) 0" }}>
      {emptyNote ?? "Nothing in the current view."}
    </div>;
  }
  //  ONE scale for both wings. Scaling each side to its own maximum would make a 3-vs-40 split look
  //  balanced — the single thing this chart exists to reveal.
  const peak = Math.max(1, ...rows.map((r) => Math.max(r.left, r.right)));

  return (
    <div style={{ display: "grid", gap: 4 }}>
      <div style={{ display: "flex", alignItems: "center", gap: "var(--s2)",
                    fontSize: "var(--fs-xs)", color: "var(--ink-3)" }}>
        <span style={{ flex: "0 0 30%" }} />
        <span style={{ flex: 1, textAlign: "right" }}>
          <span style={{ width: 8, height: 8, borderRadius: 8, background: leftColor,
                         display: "inline-block", marginRight: 5 }} />
          ◀ {leftLabel}
        </span>
        <span style={{ flex: 1 }}>
          {rightLabel} ▶
          <span style={{ width: 8, height: 8, borderRadius: 8, background: rightColor,
                         display: "inline-block", marginLeft: 5 }} />
        </span>
      </div>

      {rows.map((r) => {
        const open = expandedKey === r.key;
        const clickable = !!onToggle && !!renderExpanded;
        return (
          <div key={r.key}>
            <button
              onClick={clickable ? () => onToggle!(r.key) : undefined}
              disabled={!clickable}
              aria-expanded={clickable ? open : undefined}
              data-testid="diverging-row"
              data-bar-group={group}
              data-bar-key={r.key}
              data-bar-n={r.left + r.right}
              title={`${r.key} — ${leftLabel} ${fmt(r.left)}, ${rightLabel} ${fmt(r.right)}`}
              className={clickable ? "row-hover" : undefined}
              style={{
                display: "flex", alignItems: "center", gap: "var(--s2)", width: "100%",
                border: 0, background: open ? "var(--panel-2)" : "transparent",
                padding: "4px 5px", borderRadius: "var(--r1)", textAlign: "left",
                cursor: clickable ? "pointer" : "default", color: "inherit", font: "inherit",
                outline: open ? "1px solid var(--accent)" : "none",
              }}
            >
              <span style={{ flex: "0 0 30%", minWidth: 0, fontSize: "var(--fs-sm)",
                             overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                {clickable && <span aria-hidden="true" className="dim"
                                    style={{ display: "inline-block", width: 11 }}>
                  {open ? "▾" : "▸"}
                </span>}
                {r.key}
              </span>
              {/*
 left wing — grows leftward from the centre rule
*/}
              <span style={{ flex: 1, display: "flex", justifyContent: "flex-end",
                             alignItems: "center", gap: 5 }}>
                <span className="mono dim" style={{ fontSize: 10,
                                                    fontVariantNumeric: "tabular-nums" }}>
                  {fmt(r.left)}
                </span>
                <span style={{ width: `${(100 * r.left) / peak}%`, height: 9,
                               background: leftColor, borderRadius: "3px 0 0 3px" }} />
              </span>
              {/*
 the centre rule — 2px of surface either side keeps the wings from touching
*/}
              <span aria-hidden="true" style={{ width: 1, alignSelf: "stretch", minHeight: 13,
                                                background: "var(--line-2)", flex: "0 0 1px",
                                                margin: "0 2px" }} />
              <span style={{ flex: 1, display: "flex", alignItems: "center", gap: 5 }}>
                <span style={{ width: `${(100 * r.right) / peak}%`, height: 9,
                               background: rightColor, borderRadius: "0 3px 3px 0" }} />
                <span className="mono dim" style={{ fontSize: 10,
                                                    fontVariantNumeric: "tabular-nums" }}>
                  {fmt(r.right)}
                </span>
              </span>
            </button>
            {r.note && !open && (
              <div className="dim" style={{ fontSize: 10, paddingLeft: "calc(30% + 16px)" }}>
                {r.note}
              </div>
            )}
            {open && renderExpanded && (
              <div className="fade-in" style={{ padding: "var(--s2) 0 var(--s3) var(--s3)",
                                                borderLeft: "2px solid var(--line-2)",
                                                marginLeft: "var(--s2)" }}>
                {renderExpanded(r.key)}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}

/*
* Section wrapper — the editorial rhythm (kicker, title, lede, rule) in one place.
*/
export function Panel(props: { kicker: string; title: string; lede?: string;
                               children: React.ReactNode; right?: React.ReactNode }) {
  return (
    <section data-surface="glass" style={{ padding: "var(--s4)" }}>
      <div style={{ display: "flex", alignItems: "flex-start", gap: "var(--s3)" }}>
        <div style={{ flex: 1, minWidth: 0 }}>
          <div className="ed-kicker">{props.kicker}</div>
          <h2 className="ed-title" style={{ marginTop: 3 }}>{props.title}</h2>
          {props.lede && <p className="ed-lede" style={{ margin: "var(--s2) 0 0" }}>{props.lede}</p>}
        </div>
        {props.right}
      </div>
      <hr className="ed-rule" style={{ margin: "var(--s4) 0" }} />
      {props.children}
    </section>
  );
}
