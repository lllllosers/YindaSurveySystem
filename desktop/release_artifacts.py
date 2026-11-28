
"""File and identity checks shared by the Desktop package builders."""

from hashlib import file_digest
import os
from pathlib import Path
import re
import zipfile


EXE = "YindaSurveySystem.exe"
INFO = "RELEASE_INFO.txt"
MANIFEST = "FULL_MANIFEST.sha256"
TEMPLATE_NAMES = frozenset(f"form_2_{number}_V1.xlsx" for number in range(1, 15))
REQUIRED_PACKAGE_FILES = frozenset({
    EXE, INFO, "README.md", "_internal/sqlite3.dll", "_internal/assets/app_icon.ico",
    "_internal/PySide6/plugins/platforms/qwindows.dll",
    *(f"templates/excel/{name}" for name in TEMPLATE_NAMES),
})
PROGRAM_FILES = {EXE, INFO, MANIFEST, "_internal", "templates", "README.md", "RELEASE_NOTES.md"}
ARTIFACT_KINDS = ("verification", "candidate", "release")
DATA_DIRS = {"local_data", "data", "backup", "backups", "upgrade_backups", "storage"}
DATA_SUFFIXES = {".db", ".sqlite", ".sqlite3", ".ydtask", ".ydresult", ".dump"}
VERSION_RE = re.compile(r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}")
COMMIT_RE = re.compile(r"[0-9a-f]{40}")
HASH_RE = re.compile(r"[0-9a-f]{64}")
DEVICE_RE = re.compile(r"(?:con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])(?:\.|$)", re.I)


def checked_version(value):
    if not VERSION_RE.fullmatch(value):
        raise ValueError(f"Invalid product version: {value!r}. Use major.minor.patch.")
    return value


def calculate_sha256(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def checked_path(path):
    path = Path(os.path.abspath(path))
    for location in (path, *path.parents):
        reject_link(location)
    return path


def reject_link(path):
    if path.is_symlink() or path.is_junction():
        raise RuntimeError(f"Symbolic links and junctions are not package inputs: {path}")


def create_output(path):
    path = checked_path(path)
    if any(
        (parent / INFO).exists() or parent.name.casefold() in DATA_DIRS
        for parent in (path, *path.parents)
    ):
        raise RuntimeError(f"Choose an output outside installations and data folders: {path}")
    # The output directory is our exclusive reservation. Never delete or reuse it.
    path.mkdir(parents=True, exist_ok=False)
    return path


def check_member(name):
    parts = name.split("/")
    if any(
        not part
        or part.endswith((".", " "))
        or DEVICE_RE.match(part)
        or re.search(r'[\\:*?"<>|\x00-\x1f]', part)
        or part.casefold() in DATA_DIRS
        or part.casefold().startswith(".env")
        or Path(part).suffix.casefold() in DATA_SUFFIXES
        or re.search(r"\.(?:db|sqlite3?)-(?:wal|shm|journal)$", part, re.I)
        for part in parts
    ):
        raise RuntimeError(f"Unsafe package member or runtime data: {name}")
    return parts


def scan_tree(root):
    if not root.is_dir():
        raise RuntimeError(f"Missing package directory: {root}")
    reject_link(root)
    files = {}
    names = set()
    pending = [root]
    while pending:
        for path in pending.pop().iterdir():
            reject_link(path)
            name = path.relative_to(root).as_posix()
            check_member(name)
            if name.casefold() in names:
                raise RuntimeError(f"Case-insensitive package path collision: {name}")
            names.add(name.casefold())
            if path.is_dir():
                pending.append(path)
            elif path.is_file():
                files[name] = path
            else:
                raise RuntimeError(f"Unsupported package object: {path}")
    return files


def release_info(root):
    values = {}
    for line in (root / INFO).read_text(encoding="utf-8-sig").splitlines():
        key, separator, value = line.partition("=")
        if separator and key in {"Version", "GitCommit", "ExecutableSHA256", "ArtifactKind"}:
            if key in values:
                raise RuntimeError(f"Duplicate release identity field: {key}")
            values[key] = value
    version = values.get("Version", "")
    if not version.startswith("V"):
        raise RuntimeError("Full package is missing its Version identity.")
    return {
        "version": checked_version(version[1:]),
        "kind": values.get("ArtifactKind", ""),
        "commit": values.get("GitCommit", ""),
        "exe_sha256": values.get("ExecutableSHA256", ""),
    }


def check_release_resources(root, files):
    if missing := REQUIRED_PACKAGE_FILES - files.keys():
        raise RuntimeError(f"Full package is missing required resources: {sorted(missing)}")
    if unexpected := {path.name for path in root.iterdir()} - PROGRAM_FILES:
        raise RuntimeError(f"Unexpected full package entries: {sorted(unexpected)}")


def write_release_manifest(root):
    """Record original hashes once, in a newly built package."""
    files = scan_tree(root)
    check_release_resources(root, files)
    with (root / MANIFEST).open("x", encoding="utf-8", newline="\n") as stream:
        for name, path in sorted(files.items()):
            stream.write(f"{calculate_sha256(path)}\t{name}\n")


def read_original_manifest(root):
    """Use the original full ZIP and its retained checksum as the source of truth."""
    archive_path = checked_path(root.with_name(root.name + ".zip"))
    checksum_path = checked_path(archive_path.with_name(archive_path.name + ".sha256.txt"))
    if not archive_path.is_file() or not checksum_path.is_file():
        raise RuntimeError("Keep the original full ZIP and its SHA-256 sidecar beside the extracted directory.")
    if checksum_path.read_text(encoding="ascii").splitlines() != [
        f"{calculate_sha256(archive_path)}  {archive_path.name}"
    ]:
        raise RuntimeError("Original full ZIP SHA-256 sidecar does not match.")
    with zipfile.ZipFile(archive_path) as archive:
        if archive.namelist().count(MANIFEST) != 1:
            raise RuntimeError("Original full ZIP must contain exactly one full manifest.")
        return archive.read(MANIFEST)


def verify_release_tree(root, *, original_manifest=None):
    files = scan_tree(root)
    check_release_resources(root, files)
    if MANIFEST not in files:
        raise RuntimeError("Full package has no original file manifest.")
    data = files.pop(MANIFEST).read_bytes()
    if original_manifest is not None and data != original_manifest:
        raise RuntimeError("Extracted manifest differs from the original full ZIP.")
    hashes = {}
    folded_names = set()
    for line in data.decode("utf-8").splitlines():
        digest, separator, name = line.partition("\t")
        if not separator or not HASH_RE.fullmatch(digest):
            raise RuntimeError("Invalid full package manifest record.")
        check_member(name)
        if name.casefold() in folded_names:
            raise RuntimeError(f"Duplicate full package manifest path: {name}")
        folded_names.add(name.casefold())
        hashes[name] = digest
    if hashes.keys() != files.keys():
        missing = sorted(hashes.keys() - files.keys())
        extra = sorted(files.keys() - hashes.keys())
        raise RuntimeError(f"Full package file set differs from its manifest: missing={missing}, extra={extra}")
    for name, path in files.items():
        if calculate_sha256(path) != hashes[name]:
            raise RuntimeError(f"Full package SHA-256 mismatch: {name}")
    identity = release_info(root)
    if identity["kind"] not in ARTIFACT_KINDS or not COMMIT_RE.fullmatch(identity["commit"]):
        raise RuntimeError("Full package has no valid artifact kind or source commit.")
    if identity["kind"] == "release" and "RELEASE_NOTES.md" not in files:
        raise RuntimeError("Release package is missing its approved delivery notes.")
    if identity["exe_sha256"] != hashes[EXE]:
        raise RuntimeError("Full package executable SHA-256 does not match its identity.")
    return identity


def package_zip(tree, zip_path):
    files = scan_tree(tree)
    with zipfile.ZipFile(zip_path, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, path in sorted(files.items()):
            archive.write(path, name)
    with zipfile.ZipFile(zip_path) as archive:
        if sorted(archive.namelist()) != sorted(files) or archive.testzip() is not None:
            raise RuntimeError(f"ZIP content or CRC check failed: {zip_path}")
    checksum = zip_path.with_name(zip_path.name + ".sha256.txt")
    with checksum.open("x", encoding="ascii", newline="\n") as stream:
        stream.write(f"{calculate_sha256(zip_path)}  {zip_path.name}\n")
    return checksum
