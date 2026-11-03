import json
from pathlib import Path

import pytest

from scripts import package_public_release as packaging


def inputs(tmp_path, monkeypatch):
    root, data, frontend = (tmp_path / name for name in ("repo", "data", "frontend"))
    module = root / "app/public/main.py"
    module.parent.mkdir(parents=True)
    module.write_text("# approved source\n")
    # The image also runs the ask worker, its egress proxy and the shared router/narrator.
    for relative in ("app/public_ask/__init__.py", "app/public_ask/service.py", "app/backend/ask_nl.py"):
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_text(f"# {relative}\n")
    deploy = root / "app/public/deploy"
    deploy.mkdir()
    for name in (*packaging.DEPLOY_FILES, "Dockerfile"):
        (deploy / name).write_text("# fixture\n")
    (data / "data").mkdir(parents=True)
    for name in ("snapshot.json", "data/graph.sqlite", "data/geometry.bin.gz"):
        (data / name).write_text("fixture")
    frontend.mkdir()
    (frontend / "public.html").write_text("fixture")
    record = tmp_path / "image.json"
    sources = ("app/public/main.py", "app/public_ask/__init__.py", "app/public_ask/service.py", "app/backend/ask_nl.py")
    record.write_text(json.dumps({"source_hashes": {name: packaging.sha256(root / name) for name in sources}}))
    monkeypatch.setattr(packaging, "ROOT", root)
    return data, frontend, record, tmp_path / "release"


def test_source_image_mismatch_never_starts_a_release(tmp_path, monkeypatch):
    data, frontend, record, output = inputs(tmp_path, monkeypatch)
    (packaging.ROOT / "app/public/main.py").write_text("# unbuilt edit\n")
    with pytest.raises(ValueError, match="differ from the recorded image"):
        packaging.package(data, frontend, record, output)
    assert not output.exists()


def test_concurrent_source_change_cannot_be_sealed_as_a_release(tmp_path, monkeypatch):
    data, frontend, record, output = inputs(tmp_path, monkeypatch)
    original = packaging.shutil.copy2

    def changed_copy(source, destination, **kwargs):
        result = original(source, destination, **kwargs)
        if Path(destination) == output / "source/app/public/main.py":
            Path(destination).write_text("# changed during copy\n")
        return result

    monkeypatch.setattr(packaging.shutil, "copy2", changed_copy)
    with pytest.raises(ValueError, match="changed while packaging"):
        packaging.package(data, frontend, record, output)
    assert not (output / "release.json").exists()


def test_rejects_symlinked_inputs_before_creating_output(tmp_path, monkeypatch):
    data, frontend, record, output = inputs(tmp_path, monkeypatch)
    (frontend / "extra.js").symlink_to(frontend / "public.html")
    with pytest.raises(ValueError, match="symlinks"):
        packaging.package(data, frontend, record, output)
    assert not output.exists()


def test_release_carries_every_runtime_source_at_its_repository_path(tmp_path, monkeypatch):
    data, frontend, record, output = inputs(tmp_path, monkeypatch)
    (frontend / "manifest.json").write_text(json.dumps({"files": ["public.html"]}))
    try:
        packaging.package(data, frontend, record, output)
    except Exception:
        pass   # later contract checks need real data; the source copy happens first
    for relative in json.loads(record.read_text())["source_hashes"]:
        assert (output / "source" / relative).is_file()
    assert (output / "source/app/public_ask/__init__.py").read_text() != (output / "source/app/public/main.py").read_text()
