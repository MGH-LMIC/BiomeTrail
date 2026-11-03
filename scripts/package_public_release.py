#!/usr/bin/env python3
"""Package the shared public UI and verified data into an immutable release.

This performs no deployment or DNS operation. Image construction and activation gates remain
explicit. A UI-only update can reuse a reviewed image when every runtime source hash matches.
"""
from pathlib import Path
import argparse
import json
import shutil
import sys
import tarfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.public.deploy.contract import DEPLOY_FILES, REFERENCE_FILES, load_release, sha256


def runtime_modules():
    """Every Python source the image runs: the public app, the ask worker and its proxy, and the
    shared router/narrator. The image record binds exactly this set."""
    return sorted([*(ROOT / "app/public").glob("*.py"), *(ROOT / "app/public_ask").glob("*.py"),
                   ROOT / "app/backend/ask_nl.py"])


def package(data, frontend, image_record, output, archive=False, reference=None):
    image = json.loads(image_record.read_text())
    modules = runtime_modules()
    expected_sources = {str(path.relative_to(ROOT)): sha256(path) for path in modules}
    if image.get("source_hashes") != expected_sources:
        raise ValueError("Runtime sources differ from the recorded image; rebuild the minimal image first")
    if output.exists():
        raise ValueError("Release output must be a fresh directory")
    if reference is not None and not all((reference / name.removeprefix("reference/")).is_file() for name in REFERENCE_FILES):
        raise ValueError("Reference input must hold every approved anchor file")
    for base in (data, frontend, *([reference] if reference else [])):
        if base.is_symlink() or any(path.is_symlink() for path in base.rglob("*")):
            raise ValueError("Release inputs must not contain symlinks")
    output.mkdir(parents=True)
    for relative in ("snapshot.json", "data/graph.sqlite", "data/geometry.bin.gz"):
        target = output / relative
        target.parent.mkdir(exist_ok=True)
        shutil.copy2(data / relative, target)
    shutil.copytree(frontend, output / "static")
    if reference is not None:
        # Exactly the approved anchor files, each with its own licence; never merged into data/.
        (output / "reference").mkdir()
        for relative in REFERENCE_FILES:
            shutil.copy2(reference / relative.removeprefix("reference/"), output / relative)
    for name in DEPLOY_FILES:
        target = output / "deploy" / name
        target.parent.mkdir(exist_ok=True)
        shutil.copy2(ROOT / "app/public/deploy" / name, target)
    (output / "source").mkdir()
    for path in modules:
        target = output / "source" / path.relative_to(ROOT)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    shutil.copy2(ROOT / "app/public/deploy/Dockerfile", output / "source/Dockerfile")
    copied_sources = {str(path.relative_to(ROOT)): sha256(output / "source" / path.relative_to(ROOT))
                      for path in modules}
    if copied_sources != image["source_hashes"]:
        raise ValueError("Runtime sources changed while packaging; the partial release is not deployable")
    files = {str(path.relative_to(output)): sha256(path)
             for path in output.rglob("*") if path.is_file()}
    manifest = {"version": 1, "public_host": "biometrail.com",
                "fallback_url": "https://protected.biometrail.com",
                "snapshot_sha256": files["snapshot.json"],
                **{key: image[key] for key in ("app_image", "nginx_image", "python_base_image")},
                "files": files}
    release = output / "release.json"
    release.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    verified = load_release(release)
    digest = verified["release_sha256"]
    for path in output.rglob("*"):
        path.chmod(0o555 if path.is_dir() else 0o444)
    output.chmod(0o555)
    result = {"local_release": str(release.resolve()), "release_sha256": digest}
    if archive:
        archive_path = output.parent / (digest + ".tar.gz")
        with tarfile.open(archive_path, "x:gz", compresslevel=3) as tar:
            tar.add(output, arcname=digest)
        result.update(archive=str(archive_path.resolve()), archive_sha256=sha256(archive_path))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--frontend", type=Path, default=ROOT / "app/frontend/dist-public")
    parser.add_argument("--image-record", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--archive", action="store_true")
    parser.add_argument("--reference", type=Path, default=None,
                        help="directory holding the reference anchor files (e.g. data/reference); omitted = none")
    args = parser.parse_args()
    print(json.dumps(package(args.data, args.frontend, args.image_record, args.output, args.archive,
                             args.reference), indent=2))


if __name__ == "__main__":
    main()
