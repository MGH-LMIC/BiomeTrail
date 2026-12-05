import json
import pytest

from scripts.preprint_v1.reproduce import CODES, ROOT, phase1_tables, read, recalculate
from scripts.preprint_v1.eval_external_overlap import _assert_comparison_counts


MANIFESTS = ROOT / "manifests"


def test_phase1_counts_and_wilson(tmp_path):
    data = read(MANIFESTS / "phase1_numbers.json")
    phase1_tables(data, tmp_path)
    data["table_3"]["model_rows"][0]["wilson_95_pct"][0] += 1
    with pytest.raises(ValueError, match="Wilson"):
        phase1_tables(data, tmp_path)


def test_external_comparison_partitions():
    data = read(MANIFESTS / "phase2_overlap.json")
    _assert_comparison_counts(data)
    data["minerva"]["associations"]["all_associations"]["partition"]["full"] += 1
    with pytest.raises(ValueError, match="partition"):
        _assert_comparison_counts(data)


def test_public_cells_reproduce_every_metric_in_reverse_order(tmp_path):
    rows = CODES.read_bytes().splitlines()
    path = tmp_path / "judgments.jsonl"
    path.write_bytes(b"\n".join(reversed(rows)))
    observed = recalculate(MANIFESTS, path)
    assert observed["bootstrap"]["resamples"] == 2000
    assert len(rows) == 4 * observed["question_count"]
    path.write_bytes(b"\n".join([*rows, rows[0]]))
    with pytest.raises(ValueError, match="Duplicate"):
        recalculate(MANIFESTS, path)


def test_manuscript_s4_preserves_frozen_source_and_changes_only_zero_yields(tmp_path):
    import hashlib
    from scripts.preprint_v1.phase3_tables import _tex_tables, manuscript_host_targets

    metrics = read(MANIFESTS / "phase3_diagnostic_qa.json")["metrics"]
    _tex_tables(tmp_path, metrics)
    frozen = (tmp_path / "phase3_host_targets.tex").read_bytes()
    assert hashlib.sha256(frozen).hexdigest() == "f7eab9c1f8568fa7acdd4e4a501bb474af19495f976be2b455ac45e5bb6f34e5"
    display, changes = manuscript_host_targets(frozen, metrics)
    assert len(changes) == 10 and all(row["count"] == 0 for row in changes)
    assert [row["total"] for row in changes] == [55, 55, 27, 27, 18, 18, 18, 10, 10, 10]
    assert hashlib.sha256(display.encode("utf-8")).hexdigest() == "dabc425c770deaea8867152a3dc29666a7b0a0891b9e5623b5324ac6811eaad1"
