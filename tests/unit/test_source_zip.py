import io
import stat
import zipfile

import pytest

from foundation.domain.errors import InvalidInput
from foundation.domain.source_zip import MAX_FILE, MAX_FILES, open_source_zip


def pack(files: dict[str, str | bytes], method: int = zipfile.ZIP_DEFLATED) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", method) as z:
        for name, content in files.items():
            z.writestr(name, content)
    return buffer.getvalue()


def read(data: bytes) -> dict[str, bytes]:
    with open_source_zip(data) as source:
        return source.read_all(source.entries)


def test_reads_files_without_the_folder_around_them_and_leaves_out_large_ones() -> None:
    data = pack({"app-1/a.py": "x", "app-1/b/c.py": "y", "app-1/big.py": b" " * (MAX_FILE + 1), "__MACOSX/a": "z"})
    with open_source_zip(data) as source:
        assert source.read_all(source.entries) == {"a.py": b"x", "b/c.py": b"y"}
        assert source.file_count == 4 and source.read("missing.py") is None


def test_links_are_left_out() -> None:
    link = zipfile.ZipInfo("link.py")
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr(link, "/etc/passwd")
        z.writestr("a.py", "x")
    assert read(buffer.getvalue()) == {"a.py": b"x"}


@pytest.mark.parametrize("path", ["../x.py", "a/../../x.py", "/x.py", "C:/x.py", "..\\x.py", "a\nb.py", "a" * 401])
def test_unsafe_paths_are_refused(path: str) -> None:
    with pytest.raises(InvalidInput, match="unsafe"):
        read(pack({path: "x"}))


@pytest.mark.parametrize("data,reason", [
    (b"", "not a readable zip"), (pack({"a.py": "x = 1" * 99})[:-30], "not a readable zip"),
    (pack({"a.py": "x"}, zipfile.ZIP_LZMA), "compression"),
    (pack({f"{n}.py": "" for n in range(MAX_FILES + 1)}), "source files"),
    (pack({f"{n}.py": b" " * MAX_FILE for n in range(60)}), "larger than 20 MB"),
], ids=["empty", "cut", "method", "count", "bomb"])
def test_unusable_zips_are_refused(data: bytes, reason: str) -> None:
    with pytest.raises(InvalidInput, match=reason):
        read(data)
