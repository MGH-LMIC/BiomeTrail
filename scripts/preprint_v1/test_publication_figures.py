"""Check the printed comparison figures against their data and physical page bounds."""
from collections import Counter
import itertools
import json
from pathlib import Path

from matplotlib.figure import Figure
from matplotlib.text import Annotation, Text
import pytest

from scripts.preprint_v1.phase2_figure import draw
from scripts.preprint_v1.phase3_tables import _figure


INPUTS = Path(__file__).resolve().parents[2] / "manifests"


@pytest.fixture
def rendered(monkeypatch):
    figures = []

    def capture(fig, *args, **kwargs):
        fig.canvas.draw()
        figures.append(fig)

    monkeypatch.setattr(Figure, "savefig", capture)
    return figures


def printed_text(fig):
    entries = [item for item in fig.findobj(Text) if item.get_visible() and item.get_text().strip()]
    renderer = fig.canvas.get_renderer()
    page = fig.bbox
    margin = 5 * fig.dpi / 72
    boxes = []
    for entry in entries:
        box = entry.get_window_extent(renderer)
        assert min(box.x0, box.y0, page.x1 - box.x1, page.y1 - box.y1) >= margin, entry.get_text()
        boxes.append((entry.get_text(), box))
    for (left, first), (right, second) in itertools.combinations(boxes, 2):
        assert not first.overlaps(second), (left, right)
    return [item.get_text() for item in entries]


def test_overlap_incremental_counts_and_bounds(rendered):
    data = json.loads((INPUTS / "phase2_overlap.json").read_bytes())
    draw(data, None)
    labels = Counter(printed_text(rendered[0]))
    expected = Counter()
    for lanes in data["gutmgene"]["relationships"].values():
        for scope in ("full", "released_metabolites"):
            row = lanes["overall"][scope]
            expected[f"+{row['biometrail_only_pairs']:,}"] += 1
            expected[f"{row['shared_pairs']:,}/{row['source_normalized_pairs']:,}"] += 1
    for label, count in expected.items():
        assert labels[label] == count
    assert labels["A"] == labels["B"] == 1


def test_forest_direct_labels_and_bounds(rendered):
    metrics = json.loads((INPUTS / "phase3_diagnostic_qa.json").read_bytes())["metrics"]
    _figure(None, metrics)
    fig = rendered[0]
    labels = printed_text(fig)
    assert labels.count("N/A") == 3
    for index, axis in enumerate(fig.axes):
        annotations = sorted(axis.findobj(Annotation), key=lambda item: item.xy[1])
        assert len(annotations) == 3
        for regime, annotation in zip("ABC", annotations):
            group = metrics["arms"]["biometrail"]["regimes"][regime]
            rate = (group["strict_support"] if index == 0
                    else group["host_target_yield"]["questions_with_supported_link"])
            estimate = rate["numerator"] / rate["denominator"]
            assert annotation.get_text() == f"{estimate:.1%}"
            assert annotation.xy[0] == pytest.approx(estimate)
