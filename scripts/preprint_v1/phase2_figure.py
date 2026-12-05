"""Draw the manuscript's external comparisons from the verified Phase 2 counts."""
import argparse
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
from matplotlib import pyplot as plt
from matplotlib.ticker import PercentFormatter
from matplotlib.transforms import blended_transform_factory


def draw(data, output):
    relationships = data["gutmgene"]["relationships"]
    gutmgene = [
        relationships[relation]["overall"][scope]
        for relation in ("microbe_metabolite", "metabolite_host_target")
        for scope in ("full", "released_metabolites")
    ]
    minerva = data["minerva"]["associations"]["all_associations"]
    categories = [
        ("full", "Full directed route", "#106e71"),
        ("two_hop_partial", "Molecular prefix only", "#55958c"),
        ("direct_association_only", "Direct association only", "#58738a"),
        ("gap", "No prefix or direct association", "#aebbc1"),
    ]

    ink, secondary, teal = "#22343b", "#475d66", "#11676b"
    style = {"font.family": "DejaVu Sans", "font.size": 8, "pdf.fonttype": 42,
             "text.color": ink, "xtick.color": secondary}
    with plt.rc_context(style):
        fig = plt.figure(figsize=(6.48, 4.35))
        label_x, scope_x = .043, .257
        plot_x, plot_width = .384, .280
        counts_x, addition_x = .810, .967
        for letter, title, title_y, header_y, bottom, height in (
            ("A", "gutMGene overlap", .943, .844, .553, .246),
            ("B", "MINERVA companion reach", .427, .330, .069, .226),
        ):
            fig.text(label_x, title_y, letter, fontsize=10.3, weight="bold", va="center")
            fig.text(label_x + .048, title_y, title, fontsize=10.3, weight="bold", va="center")
            ax = fig.add_axes([plot_x, bottom, plot_width, height])
            ax.set_xlim(0, .6)
            ax.set_ylim(3.5, -.5)
            ax.set_xticks([0, .2, .4, .6])
            ax.xaxis.set_major_formatter(PercentFormatter(1, decimals=0))
            ax.set_yticks([])
            ax.grid(axis="x", color="#dfe5e6", linewidth=.55)
            ax.set_axisbelow(True)
            ax.spines[["top", "right", "left"]].set_visible(False)
            ax.spines["bottom"].set(color="#a9b7bc", linewidth=.6)
            ax.tick_params(axis="x", labelsize=7.4, length=2.4, width=.5, color="#a9b7bc", pad=2)
            # Row labels and numbers share the bars' vertical coordinates.
            row_transform = blended_transform_factory(fig.transFigure, ax.transData)

            def heading(x, label, align="left"):
                fig.text(x, header_y, label, ha=align, va="center", fontsize=7.2, color=secondary)

            def cell(x, y, label, *, align="left", **style):
                ax.text(x, y, label, transform=row_transform, ha=align, va="center",
                        clip_on=False, fontsize=7.7, **style)

            if letter == "A":
                heading(label_x, "Pair")
                heading(scope_x, "Scope")
                heading(plot_x, "Fraction shared")
                heading(counts_x, "Shared / source", "right")
                heading(addition_x, "BiomeTrail only", "right")
                for row, item in enumerate(gutmgene):
                    shared, total = item["shared_pairs"], item["source_normalized_pairs"]
                    color = "#6d8495" if row % 2 == 0 else teal
                    ax.barh(row, shared / total, height=.42, color=color, zorder=2)
                    if row % 2 == 0:
                        cell(label_x, row + .5, ("Microbe–metabolite", "Metabolite–target")[row // 2])
                    cell(scope_x, row, ("Full", "v1 scope")[row % 2])
                    cell(counts_x, row, f"{shared:,}/{total:,}", align="right")
                    cell(addition_x, row, f"+{item['biometrail_only_pairs']:,}",
                         align="right", weight="bold", color=teal)
            else:
                heading(label_x, "Route from the source taxon")
                heading(plot_x, "Fraction of pairs")
                heading(addition_x, "Pairs / total", "right")
                for row, (key, label, color) in enumerate(categories):
                    count, total = minerva["partition"][key], minerva["denominator"]
                    ax.barh(row, count / total, height=.42, color=color, zorder=2)
                    cell(label_x, row, label)
                    cell(addition_x, row, f"{count:,}/{total:,}", align="right")
        fig.savefig(output, metadata={"Title": "External resource overlap and MINERVA companion reach",
                                      "CreationDate": None, "ModDate": None})
        plt.close(fig)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("metrics", type=Path)
    parser.add_argument("pdf", type=Path)
    args = parser.parse_args()
    draw(json.loads(args.metrics.read_bytes()), args.pdf)
