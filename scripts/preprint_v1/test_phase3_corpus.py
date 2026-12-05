from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import replace

import pytest

from scripts.preprint_v1 import phase3_corpus as corpus


ABSTRACT = "\n  Control work. Focal syndrome increased.  \n"
BODY_41 = "  Separate methods. F. fictivus produced β-acetate. Summary followed.  "
BODY_8 = "No clinical signal. β-acetate was recorded."


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _write_rows(path, rows):
    data = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows).encode()
    path.write_bytes(data)
    return _digest(data)


def _corpus_fixture(root, *, embedded=False):
    pmids = b"41\n7\n8\n22\n35\n"
    sidecar = root / "members.txt"
    sidecar.write_bytes(pmids)
    jsonl = root / "corpus.jsonl"
    body_root = root / "bodies"
    body_root.mkdir()
    bodies = [("41", "PMC41.txt", BODY_41), ("8", "PMC8.txt", BODY_8)]
    rows = [
        {
            "pmid": "41", "title": "F. fictivus colonization", "abstract": ABSTRACT,
            "pmcid": "PMC41", "full_text_path": "/retired/cache/PMC41.txt",
        },
        {"pmid": "7", "title": "Focal syndrome", "abstract": "A distinct article."},
        {
            "pmid": "8", "title": "Zeta microbe", "abstract": "",
            "pmcid": "PMC8", "full_text_path": "/retired/cache/PMC8.txt",
        },
        {"pmid": "22", "title": "Case series", "abstract": "CAFÉ met Zeta microbe. A last sentence."},
        {"pmid": "35", "title": "Focal", "abstract": "syndrome"},
    ]
    for _, name, body in bodies:
        (body_root / name).write_bytes(body.encode())
    (body_root / "PMC999.txt").write_text("Unpinned taxon and focal syndrome.", encoding="utf-8")
    body_digest = _digest("".join(
        f"{pmid}\t{name}\t{_digest(body.encode())}\n" for pmid, name, body in bodies
    ).encode())
    if embedded:
        by_pmid = {pmid: body for pmid, _, body in bodies}
        rows = [{**row, "full_text": by_pmid.get(row["pmid"])} for row in rows]
    pins = corpus.CorpusPins(
        scope="fixture", documents=5, abstracts=4, full_texts=2,
        pmid_sidecar_sha256=_digest(pmids), corpus_index_sha256=_write_rows(jsonl, rows),
        body_cache_sha256=None if embedded else body_digest,
    )
    return corpus.CorpusPaths(sidecar, jsonl, None if embedded else body_root), pins, rows


def test_exact_windows_return_verbatim_spans_and_exclude_title_only_hits(tmp_path):
    paths, pins, _ = _corpus_fixture(tmp_path)
    db = tmp_path / "index.sqlite"
    receipt = corpus.build_index(db, paths, pins)

    with corpus.ExactCorpusIndex(db, expected_snapshot_sha256=receipt["snapshot_sha256"]) as index:
        assert index.coverage["exact_verified"] is True
        assert index.coverage["abstracts"] == 4
        assert index.coverage["full_texts"] == 2
        full = index.search(["β-acetate"], window="full")
        assert {hit["pmid"] for hit in full} == {"8", "41"}
        assert index.search(["β-acetate"], window="abstract") == []
        exact = next(hit for hit in full if hit["pmid"] == "41")
        assert exact["source"] == "body"
        assert exact["quote"] == "F. fictivus produced β-acetate."
        assert BODY_41[exact["start"]:exact["end"]] == exact["quote"]
        assert index.search(["Unpinned taxon"], window="full") == []

        only_abstract = index.search(["focal syndrome"], window="abstract")
        in_full = index.search(["focal syndrome"], window="full")
        assert [hit["pmid"] for hit in only_abstract] == ["41"]
        assert [hit["pmid"] for hit in in_full] == ["41"]
        assert only_abstract[0]["evidence_id"] == in_full[0]["evidence_id"]
        assert only_abstract[0]["source"] == "abstract"
        assert only_abstract[0]["quote"] == "Focal syndrome increased."
        assert ABSTRACT[only_abstract[0]["start"]:only_abstract[0]["end"]] == only_abstract[0]["quote"]


def test_co_mention_counts_exact_alias_phrases_over_all_fields_of_the_same_pmid(tmp_path):
    paths, pins, _ = _corpus_fixture(tmp_path)
    db = tmp_path / "index.sqlite"
    corpus.build_index(db, paths, pins)

    with corpus.ExactCorpusIndex(db) as index:
        both = index.co_mentions(["Unseen variant", "F. fictivus"], ["Focal syndrome"])
        assert both["co_mentions"] == 1
        assert both["microbe_documents"] == 1
        assert both["disease_documents"] == 2
        assert both["coverage"]["snapshot_sha256"] == index.coverage["snapshot_sha256"]

        disjoint = index.co_mentions(["Zeta microbe"], ["Focal syndrome"])
        assert (disjoint["co_mentions"], disjoint["microbe_documents"], disjoint["disease_documents"]) == (0, 2, 2)
        not_witnessed = index.co_mentions(["F. fictivus"], ["absent label"])
        assert (not_witnessed["co_mentions"], not_witnessed["disease_documents"]) == (0, 0)
        assert index.co_mentions(['Zeta "microbe"'], ["café"])["co_mentions"] == 1
        assert index.co_mentions(["Zeta microbe"], ["cafe"])["disease_documents"] == 0
        with pytest.raises(ValueError, match="phrase"):
            index.co_mentions(["--"], ["Focal syndrome"])


@pytest.mark.parametrize(
    ("indices", "reason"), [([0, 0, 2, 3, 4], "duplicate PMID"), ([1, 0, 2, 3, 4], "PMID order")],
)
def test_rejects_wrong_order_or_duplicate_pmids_even_if_index_digest_matches(tmp_path, indices, reason):
    paths, pins, rows = _corpus_fixture(tmp_path)
    new_sha256 = _write_rows(paths.corpus_index, [rows[i] for i in indices])
    new_pins = replace(pins, corpus_index_sha256=new_sha256)
    db = tmp_path / "index.sqlite"

    with pytest.raises(ValueError, match=reason):
        corpus.build_index(db, paths, new_pins)
    assert not db.exists()


@pytest.mark.parametrize("changed", ["abstract", "body", "missing_body", "abstract_count", "body_count"])
def test_wrong_material_or_wrong_text_margins_never_publishes_a_partial_database(tmp_path, changed):
    paths, pins, rows = _corpus_fixture(tmp_path)
    body = paths.body_root / "PMC41.txt"
    if changed == "body":
        body.write_text(BODY_41.replace("produced", "did not produce"), encoding="utf-8")
    elif changed == "missing_body":
        body.unlink()
    elif changed == "abstract":
        rows[0]["abstract"] = ABSTRACT.replace("increased", "decreased")
        _write_rows(paths.corpus_index, rows)
    elif changed == "abstract_count":
        pins = replace(pins, abstracts=3)
    elif changed == "body_count":
        pins = replace(pins, full_texts=1)

    db = tmp_path / "index.sqlite"
    check = corpus.check_corpus(paths, pins)
    assert check["status"] == "blocked"
    assert check["coverage"]["exact_verified"] is False
    assert check["blockers"]
    with pytest.raises(ValueError):
        corpus.build_index(db, paths, pins)
    assert not db.exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == ["bodies", "corpus.jsonl", "members.txt"]


def test_missing_identity_and_missing_source_are_reported_together(tmp_path):
    paths, pins, _ = _corpus_fixture(tmp_path)
    paths.corpus_index.unlink()
    unverified = replace(pins, corpus_index_sha256=None, body_cache_sha256=None)

    check = corpus.check_corpus(paths, unverified)
    assert check["status"] == "blocked"
    assert check["coverage"]["exact_verified"] is False
    assert check["coverage"]["documents"] is None
    assert {error["input"] for error in check["blockers"]} == {
        "corpus_index", "corpus_index_sha256", "body_cache_sha256",
    }


def test_authenticated_embedded_archive_needs_no_separate_body_pin(tmp_path):
    paths, pins, _ = _corpus_fixture(tmp_path, embedded=True)
    check = corpus.check_corpus(paths, pins)
    assert check["status"] == "verified"
    assert check["coverage"]["identity_mode"] == "embedded"

    db = tmp_path / "index.sqlite"
    corpus.build_index(db, paths, pins)
    with corpus.ExactCorpusIndex(db) as index:
        assert index.coverage["snapshot_sha256"] == check["coverage"]["snapshot_sha256"]
        assert {hit["pmid"] for hit in index.search(["β-acetate"], window="full")} == {"41", "8"}


def test_stable_database_and_snapshot_digests_and_no_clobber(tmp_path):
    paths, pins, _ = _corpus_fixture(tmp_path)
    first = tmp_path / "first.sqlite"
    second = tmp_path / "second.sqlite"
    first_receipt = corpus.build_index(first, paths, pins)
    second_receipt = corpus.build_index(second, paths, pins)
    assert first_receipt["snapshot_sha256"] == second_receipt["snapshot_sha256"]
    assert first_receipt["database_sha256"] == second_receipt["database_sha256"] == _digest(first.read_bytes())
    previous = first.read_bytes()
    with pytest.raises(FileExistsError):
        corpus.build_index(first, paths, pins)
    assert first.read_bytes() == previous
    with pytest.raises(ValueError, match="snapshot"):
        corpus.ExactCorpusIndex(first, expected_snapshot_sha256="0" * 64)


def test_fixture_cannot_assert_july_coverage(tmp_path):
    paths, pins, _ = _corpus_fixture(tmp_path)
    check = corpus.check_corpus(paths, replace(pins, scope="july-v23"))
    assert check["status"] == "blocked"
    assert any(blocker["input"] == "july-v23" for blocker in check["blockers"])


def test_out_of_band_database_digest_detects_changed_artifact(tmp_path):
    paths, pins, _ = _corpus_fixture(tmp_path)
    database = tmp_path / "index.sqlite"
    receipt = corpus.build_index(database, paths, pins)

    assert receipt["source_paths"]["corpus_index"] == str(paths.corpus_index)
    with corpus.ExactCorpusIndex(database, expected_sha256=receipt["database_sha256"]) as index:
        assert index.coverage["database_sha256"] == receipt["database_sha256"]

    with database.open("ab") as file:
        file.write(b"post-build change")
    with pytest.raises(ValueError, match="Database SHA-256 mismatch"):
        corpus.ExactCorpusIndex(database, expected_sha256=receipt["database_sha256"])


def _rehydration_fixture(tmp_path):
    paths, pins, old_rows = _corpus_fixture(tmp_path)
    rows = [{"pmid": row["pmid"], "returned": row["pmid"] != "7",
             "status": "not_returned" if row["pmid"] == "7" else "returned",
             "title": "" if row["pmid"] == "7" else row["title"],
             "abstract": "" if row["pmid"] == "7" else row["abstract"]} for row in old_rows]
    meta_sha = _write_rows(paths.corpus_index, rows)
    receipt = tmp_path / "fetch-receipt.json"
    receipt.write_text(json.dumps({
        "scope": "rehydrated-fixture", "authenticated": True, "requested": 5, "returned": 4,
        "missing": 1, "deleted": 0, "not_returned": 1, "nonempty_abstracts": 3,
        "metadata_sha256": meta_sha, "pmid_sidecar_sha256": pins.pmid_sidecar_sha256,
        "rehydration_date": "2026-11-29",
    }))
    original = tmp_path / "jats-map.json"
    later = tmp_path / "idconv.json"
    original.write_text(json.dumps({"map": {"41": "PMC41"}}))
    later.write_text(json.dumps({"7": None, "8": "PMC8", "22": None, "35": None}))
    mapping_sha = _digest(b"41\tPMC41\n8\tPMC8\n")
    args = dict(paths=paths, pins=pins, mapping_paths=(original, later),
                mapping_sha256=mapping_sha, body_sha256=pins.body_cache_sha256)
    return paths, receipt, args


def test_rehydrated_file_backed_index_reconciles_current_text_and_historical_bodies(tmp_path):
    paths, receipt, args = _rehydration_fixture(tmp_path)
    path = tmp_path / "corpus.sqlite"
    result = corpus.build_rehydrated_index(path, paths.corpus_index, receipt, **args)
    assert result["rehydrated_verified"] and not result["exact_verified"]
    assert (result["documents"], result["abstracts"], result["full_texts"]) == (5, 3, 2)
    assert (result["returned_pmids"], result["missing_pmids"]) == (4, 1)
    assert BODY_41.encode() not in path.read_bytes()
    with sqlite3.connect(path) as db:
        assert "body" not in {row[1] for row in db.execute("PRAGMA table_info(documents)")}
    with corpus.ExactCorpusIndex(path, body_root=paths.body_root,
                                 expected_sha256=result["database_sha256"],
                                 expected_snapshot_sha256=result["snapshot_sha256"]) as index:
        hits = index.search(["β-acetate"], window="full")
        assert {row["pmid"] for row in hits} == {"8", "41"}
        hit = next(row for row in hits if row["pmid"] == "41")
        assert BODY_41[hit["start"]:hit["end"]] == hit["quote"]
        assert index.search(["β-acetate"], window="abstract") == []
        assert index.co_mentions(["Zeta microbe"], ["β-acetate"])["co_mentions"] == 1
        (paths.body_root / "PMC41.txt").write_text("A changed body")
        with pytest.raises((ValueError, sqlite3.OperationalError)):
            index.search(["β-acetate"], window="full")


@pytest.mark.parametrize("alteration", ["mapping", "body", "metadata", "false_count", "unauthenticated"])
def test_rehydrated_build_rejects_invalid_provenance_before_publication(tmp_path, alteration):
    paths, receipt, args = _rehydration_fixture(tmp_path)
    if alteration == "mapping":
        args["mapping_paths"][1].write_text("{}")
    elif alteration == "body":
        (paths.body_root / "PMC8.txt").write_text("replacement")
    elif alteration == "metadata":
        paths.corpus_index.write_bytes(paths.corpus_index.read_bytes().replace(b"methods", b"changed")
                                      .replace(b"colonization", b"study"))
    else:
        contents = json.loads(receipt.read_text())
        contents["returned" if alteration == "false_count" else "authenticated"] = 1 if alteration == "false_count" else False
        receipt.write_text(json.dumps(contents))
    output = tmp_path / "corpus.sqlite"
    with pytest.raises(ValueError):
        corpus.build_rehydrated_index(output, paths.corpus_index, receipt, **args)
    assert not output.exists()
