"""Collect the license texts that must travel with the program.

Standard library only, because it runs at the end of the image build and later
inside the finished image.

    collect.py installed           add the Python and Debian parts of this image
    collect.py export > file.tar   everything for the installation kit
    collect.py sources DIRECTORY   download the source archives for the kit
"""

import argparse
import hashlib
import importlib.metadata
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path
from typing import Any, BinaryIO

HERE = Path(__file__).resolve().parent
DOC_DIR = Path("/usr/share/doc")

LICENSE_FILE = re.compile(
    r"^(licen[cs]es?|copying|notice|copyright|third.?party)", re.IGNORECASE
)
CODE_FILE = re.compile(r"\.(py|pyc|pyi|so|h|json)$", re.IGNORECASE)
# These licenses reach code that runs in the same process. LGPL does not.
STRONG_COPYLEFT = re.compile(
    r"(?<!L)(?<!Lesser )(\bA?GPL|GNU (Affero )?General Public)", re.IGNORECASE
)

# Packages that ship a license text but do not name the license. The name counts
# only while the shipped text still contains the words next to it.
LICENSE_BY_TEXT = {
    "peewee": ("MIT", "Permission is hereby granted, free of charge"),
    "namex": ("Apache-2.0", "Licensed under the Apache License, Version 2.0"),
    "setuptools": ("MIT", "Permission is hereby granted, free of charge"),
}
# components.json describes only this image. The others contain more, for example
# the FFmpeg with GPL parts that the Jetson image builds for itself.
KIT_VARIANT = "standard"


def declared_license(metadata: Any) -> str:
    """Return the license a Python package names in its metadata."""
    expression = metadata.get("License-Expression")
    if expression:
        return str(expression)

    classifiers = [
        value.split("::")[-1].strip()
        for value in metadata.get_all("Classifier") or []
        if value.startswith("License")
    ]
    if classifiers:
        return ", ".join(classifiers)

    # some packages put the whole text into this field
    lines = str(metadata.get("License") or "").strip().splitlines()
    return lines[0][:80] if lines else ""


def license_by_text(name: str, texts: list[Path]) -> str:
    """Return the license of a known package that does not name it."""
    license_name, words = LICENSE_BY_TEXT.get(name.lower(), ("", ""))
    if not license_name:
        return ""
    found = any(
        words in " ".join(text.read_text("utf-8", "replace").split()) for text in texts
    )
    return license_name if found else ""


def image_variant() -> str:
    """Return which image this is, as set by its Dockerfile."""
    return os.environ.get("FRIGATE_IMAGE_VARIANT") or "unknown"


def is_license_file(path: Any) -> bool:
    """Tell whether a file of a Python package is a license text."""
    if CODE_FILE.search(path.name):
        return False
    in_license_folder = any(part.endswith(".dist-info") for part in path.parts) and any(
        part == "licenses" for part in path.parts
    )
    return in_license_folder or bool(LICENSE_FILE.match(path.name))


def collect_python(root: Path) -> list[dict[str, Any]]:
    """Copy the license texts of every installed Python package."""
    output = root / "python"
    shutil.rmtree(output, ignore_errors=True)
    output.mkdir(parents=True)
    packages: dict[str, dict[str, Any]] = {}

    for package in importlib.metadata.distributions():
        metadata: Any = package.metadata
        name = metadata.get("Name") if metadata else None
        version = metadata.get("Version") if metadata else None
        if not name or not version:
            # report it in the index instead of failing the whole image build
            broken = f"unreadable package {getattr(package, '_path', '')}".strip()
            packages[broken] = {"id": broken, "license": "", "texts": []}
            continue

        folder = f"{name}-{version}"
        if folder in packages:
            continue

        license_name = declared_license(metadata)
        sources: list[tuple[Path, str]] = []
        for file in package.files or []:
            location = Path(str(package.locate_file(file)))
            if is_license_file(file) and location.is_file():
                sources.append((location, "_".join(file.parts[-3:])))

        if not license_name:
            license_name = license_by_text(name, [source for source, _ in sources])

        if not sources:
            spare = root / "texts" / "python" / f"{name}.txt"
            if spare.is_file():
                sources.append((spare, "LICENSE.txt"))
            elif (DOC_DIR / f"python3-{name.lower()}" / "copyright").is_file():
                # installed by Debian, which keeps the text with its package
                debian_text = DOC_DIR / f"python3-{name.lower()}" / "copyright"
                sources.append((debian_text, "LICENSE.txt"))
            elif license_name.startswith("Apache"):
                sources.append((root / "texts" / "Apache-2.0.txt", "LICENSE.txt"))

        for source, target in sources:
            (output / folder).mkdir(exist_ok=True)
            shutil.copyfile(source, output / folder / target)

        packages[folder] = {
            "id": folder,
            "license": license_name,
            "texts": [f"{folder}/{target}" for _, target in sources],
        }

    result = sorted(packages.values(), key=lambda item: item["id"].lower())
    write_json(output / "index.json", result)
    return result


def collect_debian(root: Path) -> list[dict[str, Any]]:
    """List the Debian packages with the exact source version of each."""
    listing = subprocess.run(
        [
            "dpkg-query",
            "-W",
            "-f",
            "${Package}\t${Version}\t${source:Package}\t${source:Version}\n",
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout

    # packages of the makers often carry no text, ours comes from components.json
    spare = {
        package: [f"../texts/{text}" for text in item["texts"]]
        for item in read_json(root / "components.json")
        for package in item.get("debian_packages", [])
    }

    packages = []
    for line in sorted(set(listing.splitlines())):
        fields = line.split("\t")
        if len(fields) != 4 or not all(fields):
            packages.append(
                {"id": f"unreadable package {line!r}", "source": "", "texts": []}
            )
            continue

        name, version, source, source_version = fields
        packages.append(
            {
                "id": f"{name} {version}",
                "source": f"{source} {source_version}",
                "source_url": f"https://snapshot.debian.org/package/{source}/{source_version}/",
                "texts": [str(DOC_DIR / name / "copyright")]
                if (DOC_DIR / name / "copyright").is_file()
                else spare.get(name, []),
            }
        )

    output = root / "debian"
    output.mkdir(exist_ok=True)
    write_json(output / "index.json", packages)
    return packages


def write_json(path: Path, value: Any) -> None:
    """Write a value as readable JSON."""
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", "utf-8")


def read_json(path: Path) -> list[dict[str, Any]]:
    """Read a list written by this script, or an empty list if there is none."""
    return json.loads(path.read_text("utf-8")) if path.is_file() else []


def changed_versions(
    components: list[dict[str, Any]], python: list[dict[str, Any]]
) -> list[str]:
    """Name the entries whose Python package is not the one they describe."""
    installed = dict(item["id"].rsplit("-", 1) for item in python if "-" in item["id"])
    return [
        f"{item['name']}: {package} {version} expected, "
        f"{installed.get(package) or 'not installed'}"
        for item in components
        for package, version in item.get("python_packages", {}).items()
        if installed.get(package) != version
    ]


def write_index(root: Path) -> str:
    """Write INDEX.txt, the one page that names every part and its license."""
    components = read_json(root / "components.json")
    python = read_json(root / "python" / "index.json")
    npm = read_json(root / "npm" / "index.json")
    debian = read_json(root / "debian" / "index.json")

    lines = ["Parts of this program and their licenses", ""]
    lines.append("The program itself: MIT, see LICENSE")
    lines += ["", "Programs and libraries (texts/)", ""]
    for item in components:
        lines.append(f"{item['name']} {item['version']}: {item['license']}")
        lines.append(f"    source: {item['source']}")
        lines.append(f"    texts: {', '.join(item['texts'])}")
        if item.get("note"):
            lines.append(f"    note: {item['note']}")
    for title, items in (("Python (python/)", python), ("Web (npm/)", npm)):
        lines += ["", title, ""]
        lines += [f"{item['id']}: {item['license'] or 'not named'}" for item in items]
    lines += ["", "Debian (texts in /usr/share/doc, in the kit: debian/)", ""]
    lines += [f"{item['id']}, source {item['source']}" for item in debian]

    everything = python + npm + debian
    missing = [item["id"] for item in everything if not item["texts"]]
    strong = [
        item["id"] for item in python + npm if STRONG_COPYLEFT.search(item["license"])
    ]
    # "SEE LICENSE IN ..." is how npm packages announce terms of their own
    unclear = [
        item["id"]
        for item in python + npm
        if not item["license"] or "SEE LICENSE" in item["license"].upper()
    ]
    incomplete = [item["name"] for item in components if item.get("source_incomplete")]
    changed = changed_versions(components, python)
    variant = image_variant()

    lines += ["", "To check before a sale", ""]
    lines += [f"no license text: {name}" for name in missing]
    lines += [f"license not named, read its text: {name}" for name in unclear]
    lines += [f"source to hand over is not complete: {name}" for name in incomplete]
    lines += [f"GPL or AGPL inside our own program: {name}" for name in strong]
    lines += [f"components.json is out of date: {text}" for text in changed]
    if variant != KIT_VARIANT:
        lines.append(f"not for sale, parts of this image are not listed: {variant}")
    elif not missing + strong + unclear + incomplete + changed:
        lines.append("nothing")

    text = "\n".join(lines) + "\n"
    (root / "INDEX.txt").write_text(text, "utf-8")
    return text[text.index("To check before a sale") :]


def export(root: Path, stream: BinaryIO) -> None:
    """Write the folder for the installation kit as a tar archive."""
    if image_variant() != KIT_VARIANT:
        raise SystemExit(
            f"No kit for the image variant '{image_variant()}': components.json "
            "lists only the parts of the standard image"
        )

    with tarfile.open(fileobj=stream, mode="w|", dereference=True) as archive:
        archive.add(root, "licenses")
        for path, name in (
            (root.parent / "LICENSE", "licenses/LICENSE"),
            (root.parent / "web" / "licenses" / "source", "licenses/source"),
            (Path("/usr/share/common-licenses"), "licenses/debian/common-licenses"),
        ):
            if not path.exists():
                raise SystemExit(f"{path} is missing, the image is not complete")
            archive.add(path, name)
        for item in read_json(root / "debian" / "index.json"):
            for text in item["texts"]:
                # our own texts are already in licenses/texts
                if text.startswith("../"):
                    continue
                archive.add(text, f"licenses/debian/{Path(text).parent.name}.txt")


def download_sources(root: Path, output: Path) -> list[str]:
    """Download the listed source archives and return the parts without one."""
    output.mkdir(parents=True, exist_ok=True)
    checksums = []
    incomplete = []

    for item in read_json(root / "components.json"):
        if not item["share_source"]:
            continue
        if item.get("source_incomplete"):
            incomplete.append(f"{item['name']}: {item.get('note', '')}")
        for url in item.get("archives", []):
            target = output / f"{item['id']}-{url.rsplit('/', 1)[-1]}"
            if not target.exists():
                part = target.with_name(target.name + ".part")
                with urllib.request.urlopen(url, timeout=60) as reply:
                    with part.open("wb") as file:
                        shutil.copyfileobj(reply, file)
                part.replace(target)
            digest = hashlib.sha256(target.read_bytes()).hexdigest()
            checksums.append(f"{digest}  {target.name}  {url}")

    patch = root / "nginx-vod-module" / "palantirtmk.patch"
    shutil.copyfile(patch, output / "nginx-vod-module-palantirtmk.patch")
    (output / "SOURCES.txt").write_text("\n".join(checksums) + "\n", "utf-8")
    (output / "MISSING.txt").write_text("\n".join(incomplete) + "\n", "utf-8")
    return incomplete


def main() -> None:
    """Run the command given on the command line."""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("installed")
    commands.add_parser("export")
    commands.add_parser("sources").add_argument("directory", type=Path)
    arguments = parser.parse_args()

    if arguments.command == "installed":
        collect_python(HERE)
        collect_debian(HERE)
        print(write_index(HERE))
    elif arguments.command == "export":
        export(HERE, sys.stdout.buffer)
    else:
        for line in download_sources(HERE, arguments.directory):
            print(f"not complete: {line}", file=sys.stderr)


if __name__ == "__main__":
    main()
