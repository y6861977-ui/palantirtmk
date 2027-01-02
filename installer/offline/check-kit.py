#!/usr/bin/env python3
"""Check a finished kit before it goes to a customer.

    check-kit.py ptmk-kit-<version>

Looks for the license text of every part, the source code that the licenses
promise, and parts that must not be sold (docs/product/license-kit.md,
component-licenses.md, model-licenses.md). Nothing in the kit is run or changed.
Needs Python 3.11 or newer, no docker and no internet. Exit code 1 means that
the kit must not be handed over.
"""

import argparse
import hashlib
import importlib.util
import json
import re
import sys
import tarfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]

# packages by kind: name, the last version that may be sold, the reason
FORBIDDEN_PACKAGES: dict[str, dict[str, tuple[tuple[int, ...] | None, str]]] = {
    "npm": {
        "apexcharts": ((4, 7, 0), "needs a paid OEM license after 4.7.0"),
        "react-apexcharts": ((1, 7, 0), "needs a paid OEM license after 1.7.0"),
    },
    "python": {
        "unidecode": (None, "GPL inside our own program"),
        "av": (None, "brings x264 and x265 (GPL) into our own program"),
    },
}
# paths in the image, without the leading slash
FORBIDDEN_FILES = (
    (r"usr/lib/ffmpeg/[57]\.0/", "old FFmpeg, its source is not complete"),
    (r"(.*/)?unidecode-[^/]+\.dist-info/", "Unidecode, GPL inside our own program"),
    (r"(.*/)?av-[^/]+\.dist-info/", "PyAV, brings x264 and x265 (GPL)"),
    (r"(.*/)?nvidia[^/]*\.dist-info/", "NVIDIA libraries, not in our list of parts"),
    (r"(.*/)?jina-clip-[^/]*", "search model, not cleared for sale"),
    (r"(.*/)?(text|vision)_model_[^/]*\.onnx", "search model, not cleared for sale"),
    (
        r"(.*/)?(arcface\.onnx|facenet\.tflite|facedet\.onnx|landmarkdet\.yaml)",
        "face model, not cleared for sale",
    ),
    (r"(.*/)?yolov9-[^/]*plates\.onnx", "plate model, not cleared for sale"),
    (r"(.*/)?bird\.tflite", "bird model, not cleared for sale"),
    (r"(.*/)?mobilenet_v2_weights\.h5", "training weights, not cleared for sale"),
)
# the bird of Frigate, Inc., a trademark: every picture of it in web/, by checksum
FORBIDDEN_PICTURES = {
    "f2f63a2a7813b2cc8263d1e1c98fa2940d7a83ff8821fd9a5c5f5ebf0017e8f1",
    "95ada8dc95e0a77d3e9101b70342eba25f18f0b23806f40e8ee9fc3cd5bfc340",
    "0bd05aff9896ffd35b98b43edfaa72cd0ea6d4df351aeeea8d275807c5c0d961",
    "92a9ac8bffdb4add22a03b83501d99355bd773d7f08be61145278fd48c06ca16",
    "ff4c90ace5fa5a938d460f1d6934d006a706138ba8c049202501b353fe74f8f7",
    "1264f127d8a1a44a306aee34a76d58d61cf44a4646ebed8a1b100d079eed6b8d",
    "f77b31fd349e6bcfb8dc52137bb3d8b6156bf925a309dd47015baf358168a8ef",
    "4201750135bace76b70b0c62079cd5e3e4f39c998de96b26fc98ccc40e3f3d70",
    "0a410a88068d446e902331ee5635fee820534fb5c021b85ccaab44d7d6e0c7a0",
    "a927994d149b1d66abc9f9c484b44dcccd5ea1827de50612fe42dd524e808f05",
    "e686a02ee4e7769fde7195d94f0e6f89d867588021f2049cdc762631043523c0",
}
# how the same bird begins when it is drawn by web/src/components/Logo.tsx
LOGO_PATH = b"M130 446.5C131.6 459.3"
WEB_FILE = re.compile(r"opt/frigate/web/.*\.(png|ico|svg|js|html)")
# the only file names that install.sh accepts
SAFE_NAME = re.compile(r"[A-Za-z0-9@+._/-]+")
# allowed, but somebody has to answer a question first
ASK_LAWYER = ("i965-va-driver-shaders",)


def load_collector() -> Any:
    """Import licenses/collect.py, which knows the lists and the checksums."""
    path = REPO / "licenses" / "collect.py"
    spec = importlib.util.spec_from_file_location("collect", path)
    if spec is None or spec.loader is None:
        raise SystemExit(f"{path} is missing")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def check_checksums(kit: Path) -> Iterator[str]:
    """Compare every file with SHA256SUMS."""
    sums = kit / "SHA256SUMS"
    if not sums.is_file():
        yield "SHA256SUMS is missing, the kit is not finished"
        return
    listed = {}
    for line in sums.read_text("utf-8").splitlines():
        checksum, _, name = line.partition("  ")
        listed[name.removeprefix("./")] = checksum
    found = {
        path.relative_to(kit).as_posix()
        for path in kit.rglob("*")
        if path.is_file() and path != sums
    }
    yield from (f"file is lost: {name}" for name in sorted(listed.keys() - found))
    yield from (f"file is not listed: {name}" for name in sorted(found - listed.keys()))
    for name in sorted(listed):
        if not SAFE_NAME.fullmatch(name) or ".." in name:
            yield f"the installer refuses this file name: {name}"
    for name in sorted(found & listed.keys()):
        with (kit / name).open("rb") as file:
            if hashlib.file_digest(file, "sha256").hexdigest() != listed[name]:
                yield f"file is changed or damaged: {name}"


def check_texts(kit: Path, collector: Any) -> Iterator[str]:
    """Look for the license text of every part that the lists name."""
    root = kit / "licenses"
    for name in ("LICENSE", "INDEX.txt", "SOURCE-OFFER.txt", "components.json"):
        if not (root / name).is_file():
            yield f"licenses/{name} is missing"
    for item in collector.read_json(root / "components.json"):
        for text in item["texts"]:
            if not (root / "texts" / text).is_file():
                yield f"no license text: {item['name']}, {text}"
    for kind in ("python", "npm", "debian"):
        packages = collector.read_json(root / kind / "index.json")
        if not packages:
            yield f"the list of the {kind} packages is missing"
        for item in packages:
            if not item["texts"]:
                yield f"no license text: {item['id']}"
            for text in item["texts"]:
                path = root / kind / text
                if kind == "debian" and not text.startswith("../"):
                    # collected from /usr/share/doc/<package>/copyright
                    path = root / kind / f"{text.split('/')[-2]}.txt"
                if not path.is_file():
                    yield f"no license text: {item['id']}, {text}"

    index = root / "INDEX.txt"
    if index.is_file():
        _, found, rest = index.read_text("utf-8").partition("To check before a sale")
        lines = [line for line in rest.splitlines() if line.strip()]
        if not found:
            yield "INDEX.txt has no list of things to check"
        yield from (f"INDEX.txt: {line}" for line in lines if line != "nothing")


def check_sources(kit: Path, collector: Any) -> Iterator[str]:
    """Look for the source of every part that must come with it, and check it."""
    root = kit / "licenses"
    source = root / "source"
    if not (root / "components.json").is_file():
        return
    try:
        entries = collector.source_entries(root)
    except FileNotFoundError as error:
        yield f"a list of sources is missing: {error.filename}"
        return
    yield from (f"source: {line}" for line in collector.missing_sources(root))
    records = collector.read_records(source)
    for name, origin, _, entry in entries:
        if not (source / name).is_file():
            yield f"source is missing: {name}"
        elif not collector.is_right_source(
            source / name, origin, entry, records.get(name)
        ):
            yield f"source is not the listed one: {name}"
    for name in ("nginx-source.tar.gz", "nginx-vod-module-palantirtmk.patch"):
        if not (source / name).is_file():
            yield f"source is missing: {name}"
    if not (root / "debian" / "layers.json").is_file():
        yield "debian/layers.json is missing: lower layers were not looked at"
    missing = source / "MISSING.txt"
    if not missing.is_file() or missing.read_text("utf-8").strip():
        yield "source/MISSING.txt is not an empty file"


def check_packages(kit: Path, collector: Any) -> Iterator[str]:
    """Look for packages that must not be sold in the lists of the kit."""
    for kind, forbidden in FORBIDDEN_PACKAGES.items():
        for item in collector.read_json(kit / "licenses" / kind / "index.json"):
            name, _, version = item["id"].rpartition("@" if kind == "npm" else "-")
            last, reason = forbidden.get(name.lower(), (None, ""))
            numbers = tuple(int(part) for part in re.findall(r"\d+", version)[:3])
            if reason and (last is None or numbers > last):
                yield f"not for sale: {kind} package {item['id']}, {reason}"


def check_image(kit: Path) -> Iterator[str]:
    """Look for files that must not be sold in every layer of the image.

    A file that a later layer deletes counts too: the customer still gets it.
    """
    path = kit / "image.tar"
    if not path.is_file():
        yield "image.tar is missing"
        return
    found: dict[str, str] = {}
    with tarfile.open(path) as image:
        manifest = image.extractfile("manifest.json")
        layers = json.load(manifest)[0]["Layers"] if manifest else []
        for layer in dict.fromkeys(layers):
            with tarfile.open(fileobj=image.extractfile(layer), mode="r|*") as files:
                for member in files:
                    name = member.name.removeprefix("./").removeprefix("/")
                    path_name = name + "/" * member.isdir()
                    for pattern, reason in FORBIDDEN_FILES:
                        if match := re.match(pattern, path_name, re.IGNORECASE):
                            found.setdefault(match[0], reason)
                    if member.isfile() and WEB_FILE.fullmatch(name):
                        file = files.extractfile(member)
                        content = file.read() if file else b""
                        if (
                            LOGO_PATH in content
                            or hashlib.sha256(content).hexdigest() in FORBIDDEN_PICTURES
                        ):
                            found[name] = "the logo of Frigate, Inc."
    if not layers:
        yield "image.tar has no layers"
    yield from (
        f"not for sale: /{name}, {reason}" for name, reason in sorted(found.items())
    )


def questions(kit: Path, collector: Any) -> Iterator[str]:
    """Name what the script cannot decide."""
    offer = kit / "licenses" / "SOURCE-OFFER.txt"
    if offer.is_file() and re.search(r"\[[^\]]+\]", offer.read_text("utf-8")):
        yield (
            "SOURCE-OFFER.txt: give the customer a printed copy, filled in and "
            "signed; the installer refuses a kit whose files were changed"
        )
    for item in collector.read_json(kit / "licenses" / "debian" / "index.json"):
        if item["id"].split(" ")[0].split(":")[0] in ASK_LAWYER:
            yield f"ask the lawyer about {item['id']}"


def check_kit(kit: Path) -> tuple[list[str], list[str]]:
    """Return what forbids handing the kit over, and what a person must decide."""
    collector = load_collector()
    problems: list[str] = []
    for title, lines in (
        ("checksums", check_checksums(kit)),
        ("license texts", check_texts(kit, collector)),
        ("source code", check_sources(kit, collector)),
        ("packages that must not be sold", check_packages(kit, collector)),
        ("files that must not be sold", check_image(kit)),
    ):
        found = list(lines)
        print(f"{'FAIL' if found else 'ok  '} {title}")
        for line in found:
            print(f"     {line}")
        problems += found
    return problems, list(questions(kit, collector))


def main() -> None:
    """Run the check given on the command line."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kit", type=Path)
    kit = parser.parse_args().kit
    if not kit.is_dir():
        raise SystemExit(f"{kit} is not a folder")
    problems, open_questions = check_kit(kit)
    for line in open_questions:
        print(f"ask  {line}")
    if problems:
        print(f"\nDo not hand over this kit: {len(problems)} problems")
        sys.exit(1)
    print("\nThe lists and files of the kit are complete")


if __name__ == "__main__":
    main()
