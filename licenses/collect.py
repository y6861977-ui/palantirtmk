"""Collect the license texts that must travel with the program.

Standard library only, because it runs at the end of the image build and later
inside the finished image.

    collect.py installed           add the Python and Debian parts of this image
    collect.py export > file.tar   everything for the installation kit
    collect.py check               fail if a license text or a source is missing
    collect.py sources DIRECTORY   download the sources for the kit, needs git
"""

import argparse
import base64
import hashlib
import html
import importlib.metadata
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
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
# Tells the kit builder that something is missing, unlike a crash of this script.
MISSING_EXIT = 3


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


def open_url(url: str, login: str = "") -> Any:
    """Open an address, trying again when the server does not answer."""
    request = urllib.request.Request(url, headers={"User-Agent": "collect.py"})
    if login:
        token = base64.b64encode(login.encode()).decode()
        request.add_header("Authorization", f"Basic {token}")
    for wait in (2, 10, 0):
        try:
            return urllib.request.urlopen(request, timeout=60)
        except (urllib.error.URLError, TimeoutError) as error:
            # a page that does not exist will not exist in ten seconds either
            if not wait or getattr(error, "code", 500) in (401, 403, 404, 410):
                raise
            time.sleep(wait)


def git_tree_id(path: Path) -> str:
    """Return the id Git gives to the files inside a tar archive.

    An archive that is packed on request has another checksum each time. The id
    of its files stays the same.
    """
    root: dict[str, Any] = {}
    with tarfile.open(path) as archive:
        for member in archive:
            parts = member.name.strip("/").split("/")[1:]
            if not parts:
                continue
            folder = root
            for part in parts[:-1]:
                folder = folder.setdefault(part, {})
            if member.isdir():
                folder.setdefault(parts[-1], {})
            elif member.issym():
                folder[parts[-1]] = ("120000", member.linkname.encode())
            else:
                file = archive.extractfile(member)
                mode = "100755" if member.mode & 0o100 else "100644"
                folder[parts[-1]] = (mode, file.read() if file else b"")

    def digest(kind: str, content: bytes) -> bytes:
        header = f"{kind} {len(content)}\0".encode()
        return hashlib.sha1(header + content, usedforsecurity=False).digest()

    def tree(folder: dict[str, Any]) -> bytes:
        lines = b""
        # Git sorts a folder as if its name ended with a slash
        for name in sorted(
            folder, key=lambda key: key + "/" * isinstance(folder[key], dict)
        ):
            entry = folder[name]
            if isinstance(entry, dict):
                lines += f"40000 {name}\0".encode() + tree(entry)
            else:
                lines += f"{entry[0]} {name}\0".encode() + digest("blob", entry[1])
        return digest("tree", lines)

    return tree(root).hex()


def fetch_archive(entry: dict[str, Any], target: Path) -> None:
    """Download one file and compare it with the checksum of the entry."""
    with open_url(entry["url"]) as reply, target.open("wb") as file:
        shutil.copyfileobj(reply, file)
    if "tree" in entry:
        expected, found = entry["tree"], git_tree_id(target)
    else:
        expected, found = entry["sha256"], sha256(target)
    if expected != found:
        raise ValueError(f"checksum {expected} expected, {found} received")


def fetch_commit(entry: dict[str, Any], target: Path) -> None:
    """Pack the files of one Git commit. The commit id is their checksum."""
    commit = entry["commit"]
    with tempfile.TemporaryDirectory(dir=target.parent) as folder:

        def git(*command: str) -> bytes:
            result = subprocess.run(
                ["git", "-C", folder, *command],
                capture_output=True,
                timeout=1800,
                env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
            )
            if result.returncode:
                error = result.stderr.decode("utf-8", "replace").strip()
                raise OSError(error[-300:] or f"git {command[0]} failed")
            return result.stdout

        git("init", "--quiet", "--bare")
        # give up on a server that stopped sending; large projects take minutes
        # before the first byte
        git("config", "http.lowSpeedLimit", "1000")
        git("config", "http.lowSpeedTime", "300")
        # names that Windows refuses are fine, the files never leave the archive
        git("config", "core.protectNTFS", "false")
        for wait in (2, 10, 0):
            try:
                git("fetch", "--quiet", "--depth", "1", entry["git"], commit)
                break
            except OSError:
                if not wait:
                    raise
                time.sleep(wait)
        # projects leave files out of their release archives, we hand over all
        (Path(folder) / "info").mkdir(exist_ok=True)
        (Path(folder) / "info" / "attributes").write_text(
            "* -export-ignore -export-subst -text\n", "utf-8"
        )
        git(
            "archive",
            "--format=tar.gz",
            f"--prefix={target.name.split('.tar')[0]}/",
            f"--output={target}",
            commit,
            *entry.get("paths", []),
        )


def fetch_revision(entry: dict[str, Any], target: Path) -> None:
    """Pack one Subversion revision, read over HTTP without a svn program."""
    base, login = entry["svn"], entry.get("login", "")

    def read(path: str) -> bytes:
        with open_url(base + path, login) as reply:
            return bytes(reply.read())

    def files(folder: str) -> list[str]:
        found = []
        for link in re.findall(r'<li><a href="([^"]+)">', read(folder).decode()):
            path = folder + html.unescape(link)
            if link != "../":
                found += files(path) if path.endswith("/") else [path]
        return found

    checksum = hashlib.sha256()
    with tarfile.open(target, "w:gz") as archive:
        for path in sorted(files("")):
            content = read(path)
            name = urllib.parse.unquote(path)
            checksum.update(f"{hashlib.sha256(content).hexdigest()}  {name}\n".encode())
            member = tarfile.TarInfo(f"{target.name.split('.tar')[0]}/{name}")
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content))
    if checksum.hexdigest() != entry["sha256"]:
        raise ValueError(
            f"checksum {entry['sha256']} expected, {checksum.hexdigest()} received"
        )


def sha256(path: Path) -> str:
    """Return the checksum of a file."""
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def source_entries(root: Path) -> list[tuple[str, str, Any, dict[str, Any]]]:
    """List every source to hand over: file name, origin, how to fetch it, entry."""
    result = []
    for item in read_json(root / "components.json"):
        if not item["share_source"]:
            continue
        entries = list(item.get("archives", []))
        if item.get("source_list"):
            # not read_json: a list that is not there must not count as empty
            path = root / "source-lists" / item["source_list"]
            entries += json.loads(path.read_text("utf-8"))

        for entry in entries:
            if "git" in entry:
                origin = f"{entry['git']} {entry['commit']}"
                name = f"{entry['name']}-{entry['commit'][:12]}.tar.gz"
                fetch: Any = fetch_commit
            elif "svn" in entry:
                origin = entry["svn"]
                name = f"{entry['name']}-r{entry['revision']}.tar.gz"
                fetch = fetch_revision
            else:
                origin = entry["url"]
                name = entry.get("name") or origin.rsplit("/", 1)[-1]
                fetch = fetch_archive
            folder = f"{item['id']}/" if item.get("source_list") else f"{item['id']}-"
            result.append((folder + name, origin, fetch, entry))
            for path, part in entry.get("submodules", {}).items():
                label = f"{entry['name']}-{path.replace('/', '-')}"
                result.append(
                    (
                        f"{folder}{label}-{part['commit'][:12]}.tar.gz",
                        f"{part['git']} {part['commit']}, goes to {path} "
                        f"in {entry['name']}",
                        fetch_commit,
                        part,
                    )
                )
    return result


def missing_sources(root: Path) -> list[str]:
    """Name the parts whose source we cannot hand over in full."""
    return [
        f"{item['name']}: {item.get('note', '')}"
        for item in read_json(root / "components.json")
        if item["share_source"] and item.get("source_incomplete")
    ]


def missing_texts(root: Path) -> list[str]:
    """Name the packages of this image that have no license text."""
    return [
        item["id"]
        for kind in ("python", "npm", "debian")
        for item in read_json(root / kind / "index.json")
        if not item["texts"]
    ]


def check(root: Path) -> list[str]:
    """Return why no kit may be built from this image, or an empty list."""
    problems = []
    if image_variant() != KIT_VARIANT:
        problems.append(f"the image is '{image_variant()}', not '{KIT_VARIANT}'")
    for kind in ("python", "npm", "debian"):
        # an empty list means that the image build did not collect anything
        if not read_json(root / kind / "index.json"):
            problems.append(f"the list of the {kind} packages is missing")
    problems += [f"no license text: {name}" for name in missing_texts(root)]
    for item in read_json(root / "components.json"):
        for text in item["texts"]:
            if not (root / "texts" / text).is_file():
                problems.append(f"no license text: {item['name']}, {text}")
    problems += [f"source is missing: {name}" for name in missing_sources(root)]
    problems += [
        f"the source list is for another version: {text}"
        for text in changed_versions(
            read_json(root / "components.json"),
            read_json(root / "python" / "index.json"),
        )
    ]
    return problems


def download_sources(root: Path, output: Path) -> list[str]:
    """Download the listed sources and return what is still missing."""
    output.mkdir(parents=True, exist_ok=True)

    def download(source: tuple[str, str, Any, dict[str, Any]]) -> tuple[str, str]:
        name, origin, fetch, entry = source
        target = output / name
        target.parent.mkdir(exist_ok=True)
        # its own folder, so that nothing half finished looks like a source
        with tempfile.TemporaryDirectory(dir=output) as folder:
            part = Path(folder) / target.name
            try:
                fetch(entry, part)
            except (OSError, ValueError, subprocess.TimeoutExpired) as error:
                return "", f"{name} from {origin}: {error}"
            part.replace(target)
        print(f"{name}", file=sys.stderr)
        return f"{sha256(target)}  {name}  {origin}", ""

    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(download, source_entries(root)))

    missing = missing_sources(root) + [error for _, error in results if error]
    patch = root / "nginx-vod-module" / "palantirtmk.patch"
    shutil.copyfile(patch, output / "nginx-vod-module-palantirtmk.patch")
    for name, lines in (
        ("SOURCES.txt", [line for line, _ in results if line]),
        ("MISSING.txt", missing),
    ):
        (output / name).write_text("".join(f"{line}\n" for line in lines), "utf-8")
    return missing


def main() -> None:
    """Run the command given on the command line."""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("installed")
    commands.add_parser("export")
    commands.add_parser("check")
    commands.add_parser("sources").add_argument("directory", type=Path)
    arguments = parser.parse_args()

    if arguments.command == "installed":
        collect_python(HERE)
        collect_debian(HERE)
        print(write_index(HERE))
    elif arguments.command == "export":
        export(HERE, sys.stdout.buffer)
    else:
        if arguments.command == "check":
            problems = check(HERE)
        else:
            problems = download_sources(HERE, arguments.directory)
        for line in problems:
            print(f"missing: {line}", file=sys.stderr)
        if problems:
            raise SystemExit(MISSING_EXIT)


if __name__ == "__main__":
    main()
