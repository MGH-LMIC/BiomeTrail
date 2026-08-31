/**
 * TREND PRIMITIVES — time series and stage-to-stage yield.
 * Kept OUT of `charts.tsx` deliberately. That file is the dashboard's shared vocabulary, imported by
 * four panels; these three shapes are read by the literature panel alone. Splitting on the actual
 * consumer boundary keeps the shared file at a size one can hold in view, rather than growing it
 * with shapes most of its importers never use.
 *  There is no stacked area in this file, and its absence is the point.
 * The obvious chart for "papers per year across eight domains" is a stacked area, and it would be
 * WRONG here — wrong in the specific way this project keeps a protocol about. The eight harvest axes
 * OVERLAP: a paper matching three domains is counted in three curves. Measured on the artifact,
 * sum-of-axes is 297,402 against a union of 237,666. Stacking asserts a partition, so the stack
 * height would be a total that does not exist, inflated by ~25% and rising with each additional
 * domain a paper happens to match. A reader cannot see that from the picture — it looks exactly like
 * a correct stacked area, which is what makes it dangerous rather than merely imprecise.
 * So the domains are drawn as SMALL MULTIPLES instead: one sparkline per domain, each on its own
 * baseline, nothing summed. Overlap then costs nothing, because no mark in the chart is the sum of
 * any other marks. The single quantity that IS a genuine non-overlapping total — the realized
 * on-disk corpus per year — gets the one area chart.
 */

const fmt = (n: number) => n.toLocaleString();

/**
 * Build an SVG path through a series in unit space (0..100 x 0..100), y inverted so larger is up.
 * `peak` is passed in rather than derived so small multiples can share one scale when that is the
 * intent, or keep their own when it is not.
 */
function points(series: number[], peak: number, w: number, h: number): [number, number][] {
  const n = series.length;
  if (!n) return [];
  const dx = n > 1 ? w / (n - 1) : 0;
  return series.map((v, i) => [i * dx, h - (peak > 0 ? (v / peak) * h : 0)]);
}

function linePath(pts: [number, number][]): string {
  return pts.map(([x, y], i) => `${i ? "L" : "M"}${x.toFixed(2)} ${y.toFixed(2)}`).join(" ");
}

/**
 * ── AREA TREND ────────────────────────────────────────────────────────────────────────────────
 * ONE series over time, with a filled area under the line. Single-series by design: the moment a
 * second series is added the fill starts occluding, and the honest form becomes small multiples.
 * A single series needs no legend box — the panel title names it. Direct labels are SELECTIVE: the
 * endpoint and the peak carry a value, and the axis plus the hover title carry the rest. A number
 * on every one of 37 points is chaos and goes unread.
 */
export function AreaTrend(props: {
  labels: (string | number)[];
  values: number[];
  height?: number;
  color?: string;
  /** Marks trailing points as incomplete — drawn hollow, because a dip that is an artefact of
   *  indexing lag reads as a real decline otherwise. */
  incompleteFrom?: number;
  valueLabel?: string;
}) {
  const { labels, values, height = 170, color = "var(--accent)", incompleteFrom,
          valueLabel = "papers" } = props;
  if (!values.length) {
    return <div className="dim" style={{ fontSize: "var(--fs-sm)" }}>No series to draw.</div>;
  }
  const W = 100, H = 100;
  const peak = Math.max(1, ...values);
  const pts = points(values, peak, W, H);
  const area = `${linePath(pts)} L${W} ${H} L0 ${H} Z`;

  const peakIdx = values.indexOf(Math.max(...values));
  const lastIdx = values.length - 1;
  /**
   * Ticks: first, MIDDLE, last — never every year, which would collide at this width.
   *  It used to tick the **PEAK**, which collides with the end. On a corpus that grows to the
   * present, the peak is by construction near the final year — measured here, ticks came out
   * "1935 · 2025 · 2026", two labels almost touching and a 90-year span with no interior reference.
   * The peak is already direct-labelled on the curve itself, so ticking it a second time spent the
   * only interior tick on information the chart had already given.
   */
  const tickIdx = [...new Set([0, Math.floor(lastIdx / 2), lastIdx])].sort((a, b) => a - b);
  const gid = `at-${String(color).replace(/[^a-z0-9]/gi, "")}`;

  return (
    <div>
      <div style={{ position: "relative" }}>
        <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" role="img"
             aria-label={`${valueLabel} per period, ${labels[0]} to ${labels[lastIdx]}`}
             style={{ width: "100%", height, display: "block", overflow: "visible" }}>
          <defs>
            <linearGradient id={gid} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor={color} stopOpacity={0.30} />
              <stop offset="100%" stopColor={color} stopOpacity={0.02} />
            </linearGradient>
          </defs>
          {/* Recessive grid — solid hairlines one shade off the surface, never dashed. */}
          {[0, 25, 50, 75, 100].map((g) => (
            <line key={g} x1={0} x2={W} y1={g} y2={g} stroke="var(--line)" strokeWidth={0.35}
                  vectorEffect="non-scaling-stroke" />
          ))}
          <path d={area} fill={`url(#${gid})`} />
          <path d={linePath(pts)} fill="none" stroke={color} strokeWidth={2}
                strokeLinejoin="round" strokeLinecap="round" vectorEffect="non-scaling-stroke" />
          {incompleteFrom != null && incompleteFrom < values.length && (
            /* The incomplete tail is drawn at reduced opacity rather than removed: dropping it
               would hide that the data ends, and a solid line would claim the dip is real. */
            <path d={linePath(pts.slice(incompleteFrom))} fill="none" stroke="var(--panel)"
                  strokeWidth={2} strokeDasharray="3 2" opacity={0.55}
                  vectorEffect="non-scaling-stroke" />
          )}
          <circle cx={pts[peakIdx][0]} cy={pts[peakIdx][1]} r={2.4} fill={color}
                  stroke="var(--panel)" strokeWidth={1.4} vectorEffect="non-scaling-stroke" />
        </svg>
        {/* Direct labels live in the DOM, not the SVG, so `preserveAspectRatio="none"` cannot
            stretch the glyphs. */}
        <span className="mono" style={{
          position: "absolute", left: `${(peakIdx / Math.max(1, lastIdx)) * 100}%`,
          top: `${(pts[peakIdx][1] / H) * 100}%`, transform: "translate(-50%, -150%)",
          fontSize: 10, color: "var(--ink-2)", whiteSpace: "nowrap", pointerEvents: "none",
          fontVariantNumeric: "tabular-nums",
        }}>
          {fmt(values[peakIdx])} · {labels[peakIdx]}
        </span>
      </div>
      <div style={{ display: "flex", justifyContent: "space-between", marginTop: 4 }}>
        {tickIdx.map((i) => (
          <span key={i} className="mono dim" style={{ fontSize: 10,
                                                      fontVariantNumeric: "tabular-nums" }}>
            {labels[i]}
          </span>
        ))}
      </div>
    </div>
  );
}

/**
 * ── SPARKLINE ─────────────────────────────────────────────────────────────────────────────────
 * One tiny single-series chart, meant to be tiled into small multiples.
 *  `sharedPeak` is the whole design decision, and both settings are legitimate for different
 * questions — which is exactly why it is an explicit parameter rather than a default someone has to
 * reverse-engineer. Passing a shared peak makes the tiles comparable in MAGNITUDE (this domain is
 * four times that one). Omitting it normalises each tile to itself and makes them comparable in
 * SHAPE (both grew the same way, at different scales). A tiled grid that silently mixes the two is
 * unreadable, so the caller states which question the grid is asking.
 */
export function Sparkline(props: {
  label: string;
  values: number[];
  total: number;
  sharedPeak?: number;
  color?: string;
  height?: number;
  labels?: (string | number)[];
}) {
  const { label, values, total, sharedPeak, color = "var(--accent)", height = 34, labels } = props;
  const peak = Math.max(1, sharedPeak ?? Math.max(...values, 1));
  const W = 100, H = 100;
  const pts = points(values, peak, W, H);
  const last = values[values.length - 1] ?? 0;
  const first = labels?.[0];
  const lastLabel = labels?.[labels.length - 1];

  return (
    <div data-testid="sparkline" data-bar-key={label} data-bar-n={total}
         title={`${label} — ${fmt(total)} papers total`
              + (first != null ? `, ${first}–${lastLabel}` : "")
              + `; peak ${fmt(Math.max(...values, 0))} in one year`}
         style={{ padding: "var(--s2) var(--s3)", borderRadius: "var(--r2)",
                  border: "1px solid var(--glass-line)", background: "var(--panel-2)",
                  minWidth: 0 }}>
      <div style={{ display: "flex", alignItems: "baseline", gap: "var(--s2)" }}>
        <span style={{ flex: 1, minWidth: 0, fontSize: "var(--fs-sm)", overflow: "hidden",
                       textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{label}</span>
        <span className="mono" style={{ fontSize: "var(--fs-xs)", color: "var(--ink-2)",
                                        fontVariantNumeric: "tabular-nums" }}>{fmt(total)}</span>
      </div>
      <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" aria-hidden="true"
           style={{ width: "100%", height, display: "block", marginTop: 3, overflow: "visible" }}>
        <path d={`${linePath(pts)} L${W} ${H} L0 ${H} Z`} fill={color} opacity={0.14} />
        <path d={linePath(pts)} fill="none" stroke={color} strokeWidth={1.6}
              strokeLinejoin="round" strokeLinecap="round" vectorEffect="non-scaling-stroke" />
        {pts.length > 0 && (
          <circle cx={pts[pts.length - 1][0]} cy={pts[pts.length - 1][1]} r={2}
                  fill={color} stroke="var(--panel-2)" strokeWidth={1.2}
                  vectorEffect="non-scaling-stroke" />
        )}
      </svg>
      <div className="dim" style={{ fontSize: 9.5, marginTop: 2, display: "flex",
                                    justifyContent: "space-between" }}>
        <span className="mono">{first ?? ""}</span>
        <span className="mono">{fmt(last)} in {lastLabel ?? "final year"}</span>
      </div>
    </div>
  );
}

/**
 * ── FUNNEL ────────────────────────────────────────────────────────────────────────────────────
 * Ordered stages with the yield between them stated as a number, not left to be eyeballed off two
 * bar lengths.
 *  Every stage carries its own denominator and its own frame note. The two stages this renders
 * are measured on DIFFERENT instruments — a harvest count and a graph count — and quoting either
 * alone is how "the evidence graph covers N papers" becomes a claim the data does not support. The drop
 * between them is not waste and must not read as waste: most harvested papers simply contain no
 * extractable typed relation, which is the expected outcome of a precision-gated pipeline.
 * Ordered stages are the one case where a lightness ramp on a single hue is correct — the
 * categories genuinely have an order, so the ramp encodes it rather than double-encoding size.
 */
export function Funnel(props: {
  stages: { key: string; n: number; sub?: string }[];
  color?: string;
}) {
  const { stages, color = "var(--accent)" } = props;
  if (!stages.length) return null;
  const top = Math.max(1, stages[0].n);

  return (
    <div style={{ display: "grid", gap: "var(--s2)" }}>
      {stages.map((s, i) => {
        const share = (100 * s.n) / top;
        const prev = i > 0 ? stages[i - 1].n : null;
        return (
          <div key={s.key} data-testid="funnel-stage" data-bar-key={s.key} data-bar-n={s.n}>
            {prev != null && (
              <div className="dim" style={{ fontSize: 10, padding: "1px 0 3px 2px" }}>
                ↓ {((100 * s.n) / Math.max(1, prev)).toFixed(1)}% of the step above
              </div>
            )}
            <div style={{ display: "flex", alignItems: "baseline", gap: "var(--s2)" }}>
              <span style={{ flex: 1, minWidth: 0, fontSize: "var(--fs-sm)" }}>{s.key}</span>
              <span className="mono" style={{ fontSize: "var(--fs-sm)", color: "var(--ink)",
                                              fontVariantNumeric: "tabular-nums" }}>
                {fmt(s.n)}
              </span>
            </div>
            <div style={{ height: 12, borderRadius: 4, background: "var(--line)", marginTop: 3,
                          overflow: "hidden" }}>
              <div style={{
                width: `${Math.max(1, share)}%`, height: "100%", borderRadius: 4,
                background: color,
                /* The ramp: later stages sit lighter against the surface, so the ORDER is encoded
                   as well as the magnitude. */
                opacity: 1 - i * 0.26,
                transition: "width var(--dur) var(--ease)",
              }} />
            </div>
            {s.sub && <div className="dim" style={{ fontSize: 10, marginTop: 2 }}>{s.sub}</div>}
          </div>
        );
      })}
    </div>
  );
}
