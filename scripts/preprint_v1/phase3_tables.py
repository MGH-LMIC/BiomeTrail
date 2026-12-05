"""Render the frozen four-arm comparisons and manuscript display."""
import re
from statistics import NormalDist
from .scoring_constants import ARMS, SHORT_ARM
from .phase2_publication import _latex_table

REGIMES = {"A": "A", "B": "B", "C": "C"}


B_STRATA = {"two_hop_partial": "B, two-hop partial", "direct_association_only": "B, direct only",
            "gap": "B, matched-taxon gap"}


def rate_text(value):
    n, d = value["numerator"], value["denominator"]
    if value["estimate"] is None:
        return f"{n:,}/{d:,} · N/A"
    ci = value["ci95"]
    interval = f" [{100 * ci[0]:.1f}, {100 * ci[1]:.1f}]" if ci else " [N/A]"
    return f"{n:,}/{d:,} · {100 * value['estimate']:.1f}%" + interval


def _yield_text(value):
    if value["estimate"] is None:
        return "N/A"
    ci = value["ci95"]
    interval = f" [{ci[0]:.2f}, {ci[1]:.2f}]" if ci else " [N/A]"
    return f"{value['estimate']:.2f}" + interval


def _groups(metrics, *, include_b=True):
    groups = [("All", "overall", None), *[(label, "regimes", key) for key, label in REGIMES.items()]]
    if include_b:
        groups += [(label, "b_subregimes", key) for key, label in B_STRATA.items()]
    for label, group_name, key in groups:
        for arm in ARMS:
            group = metrics["arms"][arm][group_name]
            yield label, SHORT_ARM[arm], group[key] if key else group


def _figure(path, metrics):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.lines import Line2D
    from matplotlib.ticker import PercentFormatter

    colors = ("#106e71", "#55748d", "#a45d36", "#6b687d")
    markers = ("o", "s", "D", "^")
    offsets = (-.27, -.09, .09, .27)
    style = {"font.family": "DejaVu Sans", "pdf.fonttype": 42, "font.size": 8,
             "text.color": "#22343b", "axes.labelcolor": "#374c56",
             "xtick.color": "#475d66", "ytick.color": "#374c56"}
    with plt.rc_context(style):
        fig, axes = plt.subplots(1, 2, figsize=(6.48, 3.55), sharey=True)
        fig.subplots_adjust(left=.122, right=.965, top=.831, bottom=.267, wspace=.20)
        panels = (("A", "Exact-span support", "strict_support", "Biological claims fully supported"),
                  ("B", "Supported metabolite–target links", "host_target_yield",
                   "Questions with ≥1 supported link"))
        for axis, (letter, title, key, xlabel) in zip(axes, panels):
            title_x = .043 if letter == "A" else .528
            fig.text(title_x, .92, letter, fontsize=9.5, weight="bold", va="center")
            fig.text(title_x + .038, .92, title, fontsize=9.5, weight="bold", va="center")
            for pos, regime in enumerate(REGIMES):
                for idx, arm in enumerate(ARMS):
                    value = metrics["arms"][arm]["regimes"][regime][key]
                    if key == "host_target_yield":
                        value = value["questions_with_supported_link"]
                    y = pos + offsets[idx]
                    estimate = value["estimate"]
                    if estimate is None:
                        axis.text(.01, y, "N/A", va="center", color=colors[idx], fontsize=6.8)
                        continue
                    ci = value["ci95"]
                    if ci:
                        axis.plot(ci, [y, y], color=colors[idx], linewidth=1.15, zorder=2)
                    axis.scatter(estimate, y, color=colors[idx], marker=markers[idx], s=20,
                                 edgecolor="white", linewidth=.5, zorder=3)
                    if arm == "biometrail":
                        # The gap above each arm group leaves room for its point estimate.
                        alignment = "right" if estimate > .89 else "left" if estimate < .11 else "center"
                        axis.annotate(f"{estimate:.1%}", (estimate, y), xytext=(0, 4.3),
                                      textcoords="offset points", ha=alignment, va="bottom",
                                      color=colors[idx], fontsize=7.2, weight="bold", zorder=4)
            axis.set_xlim(-.028, 1.028)
            axis.set_xticks([0, .25, .5, .75, 1])
            axis.xaxis.set_major_formatter(PercentFormatter(1, decimals=0))
            axis.grid(axis="x", color="#dfe5e6", linewidth=.55)
            groups = metrics["arms"]["biometrail"]["regimes"]
            axis.set_yticks(range(len(REGIMES)), labels=[f"{r}  n={groups[r]['answers']}" for r in REGIMES])
            axis.set_ylim(len(REGIMES) - .53, -.66)
            axis.spines[["top", "left", "right"]].set_visible(False)
            axis.spines["bottom"].set(color="#a9b7bc", linewidth=.6)
            axis.tick_params(axis="x", length=2.4, width=.5, color="#a9b7bc", labelsize=7.2, pad=3)
            axis.tick_params(axis="y", length=0, labelsize=7.6, pad=4)
            axis.set_xlabel(xlabel, fontsize=7.6, labelpad=6)
        handles = [Line2D([], [], color=color, marker=marker, markersize=4, linewidth=1.2,
                          label=SHORT_ARM[arm]) for arm, color, marker in zip(ARMS, colors, markers)]
        fig.legend(handles=handles, loc="lower center", ncol=4, frameon=False,
                   handlelength=1.6, handletextpad=.55, columnspacing=1.5,
                   bbox_to_anchor=(.5, .045), fontsize=7.7)
        fig.savefig(path, metadata={"CreationDate": None, "ModDate": None,
                                    "Title": "Phase 3-B exact-span support and supported host-target links"})
        plt.close(fig)


def _tex_tables(directory, metrics):
    main = [(label, arm, rate_text(group["strict_support"]).replace(" · ", " "),
             rate_text(group["lenient_support"]).replace(" · ", " "))
            for label, arm, group in _groups(metrics, include_b=False)]
    depth = [(label, arm, _yield_text(group["host_target_yield"]["mean"]),
              _yield_text(group["host_target_yield"]["median"]),
              rate_text(group["host_target_yield"]["questions_with_supported_link"]).replace(" · ", " "))
             for label, arm, group in _groups(metrics, include_b=False)]
    for name, heading, cols, rows, align in (
        ("phase3_exact_support.tex", "Biological claim support, 95 percent cluster intervals.",
         ("Regime", "Arm", "Strict [95\\% CI]", "Lenient [95\\% CI]"), main, "llrr"),
        ("phase3_host_targets.tex", "Answer-level target claims and supported links, 95 percent cluster intervals.",
         ("Regime", "Arm", "Mean claims", "Median", "Questions with links"), depth, "llrrr"),
    ):
        # The common table writer escapes percent signs in labels and percentages.
        cols = [c.replace(r"\%", "%") for c in cols]
        (directory / name).write_text("% Requires booktabs. " + heading + "\n" +
                                      _latex_table(cols, rows, align) + "\n", encoding="utf-8")


LABEL_TO_ARM = {"BiomeTrail": "biometrail", "Full-text RAG": "full_rag",
        "Abstract RAG": "abstract_rag", "Closed book": "closed_book"}


def manuscript_host_targets(base, metrics):
    """Return the manuscript display and its changed cells from the frozen table and metrics."""
    arms = metrics["arms"]
    rows = []
    changes = []
    z2 = NormalDist().inv_cdf(.975) ** 2
    for line in base.decode().splitlines(keepends=True):
        cells = line.split(" & ")
        if len(cells) == 5 and cells[1] in LABEL_TO_ARM:
            arm = arms[LABEL_TO_ARM[cells[1]]]
            frame = arm["overall"] if cells[0] == "All" else arm["regimes"][cells[0]]
            estimate = frame["host_target_yield"]["questions_with_supported_link"]
            k, n = estimate["numerator"], estimate["denominator"]
            if not re.match(rf"{k}/{n}\s", cells[-1]):
                raise ValueError(f"Frozen estimate and displayed denominator differ: {cells[:2]}")
            if k == 0:
                if n <= 0 or "[0.0, 0.0]" not in cells[-1]:
                    raise ValueError("Unexpected zero-case input")
                upper = z2 / (n + z2)
                cells[-1] = cells[-1].replace("[0.0, 0.0]", f"[0.0, {100*upper:.1f}]")
                line = " & ".join(cells)
                changes.append(dict(regime=cells[0], arm=LABEL_TO_ARM[cells[1]], count=k,
                                    total=n, wilson_95=[0, upper]))
        rows.append(line)
    rendered = "".join(rows).replace(
        "% Requires booktabs. Answer-level target claims and supported links, 95 percent cluster intervals.",
        "% Generated by scripts/validation/render_s4_zero_bounds.py. See accompanying caption for intervals.")
    return rendered, changes
