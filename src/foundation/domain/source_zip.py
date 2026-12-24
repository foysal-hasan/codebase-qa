"""Reads chosen files from an uploaded zip. The zip is hostile until proven otherwise: nothing is written to
disk, sizes are counted while unpacking, and files that nobody asked for are not unpacked at all."""

from __future__ import annotations

import io
import re
import stat
import zipfile
import zlib
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass

from .errors import InvalidInput

MAX_ENTRIES = 20_000
MAX_FILES = 5_000
MAX_FILE = 500_000  # bytes, unpacked
MAX_TOTAL = 20_000_000
MAX_PATH = 400
DAMAGED = (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError, ValueError, OSError)
UNSAFE = re.compile(r"^/|^[A-Za-z]:|(?:^|/)\.\.(?:/|$)|[\x00-\x1f\x7f\ud800-\udfff]")


@contextmanager
def open_zip(data: bytes) -> Iterator[zipfile.ZipFile]:
    """Damage that shows only while files are read is reported in the same way."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            yield archive
    except DAMAGED as e:
        raise InvalidInput("This is not a readable zip file. It may be damaged or password protected.") from e


@dataclass(frozen=True)
class SourceZip:
    archive: zipfile.ZipFile
    entries: Mapping[str, zipfile.ZipInfo]  # by path, without links and without the folder around everything
    file_count: int  # all files in the zip, also those that are not in `entries`

    def read(self, path: str) -> bytes | None:
        """None if there is no such file or it is too large. The size in the zip's directory can be a lie, so it
        is counted again."""
        entry = self.entries.get(path)
        if entry is None:
            return None
        if entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise InvalidInput("The zip uses an unusual compression method. Create it with the default settings.")
        if entry.file_size > MAX_FILE:
            return None
        with self.archive.open(entry) as file:
            content = file.read(MAX_FILE + 1)
        return content if len(content) <= MAX_FILE else None

    def read_all(self, paths: Iterable[str]) -> dict[str, bytes]:
        """Files that are too large are left out."""
        wanted = list(paths)
        if len(wanted) > MAX_FILES:
            raise InvalidInput(f"The zip has more than {MAX_FILES:,} source files. Upload one part of the project.")
        contents, total = dict[str, bytes](), 0
        for path in wanted:
            content = self.read(path)
            if content is None:
                continue
            total += len(content)
            if total > MAX_TOTAL:
                raise InvalidInput(f"The source files are larger than {MAX_TOTAL // 1_000_000} MB together.")
            contents[path] = content
        return contents


@contextmanager
def open_source_zip(data: bytes, max_entries: int = MAX_ENTRIES) -> Iterator[SourceZip]:
    with open_zip(data) as archive:
        files = [e for e in archive.infolist() if not e.is_dir()]
        if len(files) > max_entries:
            raise InvalidInput(f"The zip has more than {max_entries:,} files. Leave out dependencies and build output.")
        yield SourceZip(archive, _by_path(files), len(files))


def _by_path(files: Iterable[zipfile.ZipInfo]) -> dict[str, zipfile.ZipInfo]:
    named: dict[str, zipfile.ZipInfo] = {}
    for entry in files:
        path = entry.filename.replace("\\", "/").removeprefix("./")
        if UNSAFE.search(path) or len(path) > MAX_PATH:
            raise InvalidInput("The zip has a file with an unsafe or very long path.")
        if path.startswith("__MACOSX/") or is_link(entry):
            continue
        if path in named:
            raise InvalidInput(f"The zip has the file {path} twice.")
        named[path] = entry
    return without_common_folder(named)


def is_link(entry: zipfile.ZipInfo) -> bool:
    return stat.S_ISLNK(entry.external_attr >> 16)


def without_common_folder[T](named: dict[str, T]) -> dict[str, T]:
    """Paths without the folder that wraps everything: its name often changes from one download to the next."""
    roots = {path.split("/", 1)[0] if "/" in path else "" for path in named}
    if len(roots) == 1 and (root := roots.pop()):
        return {path.removeprefix(root).lstrip("/"): value for path, value in named.items()}
    return named
