"""Cut files into meaningful pieces: functions, methods, classes, headings, or line windows. Code is parsed
and never run. Files come from strangers, so nothing here may take much longer for a strange file."""

from __future__ import annotations

import ast
import re
import warnings
from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from .projects import Piece, SourceFile

WINDOW = 60
MAX_TEXT = 12_000
MAX_NAME = 200
MAX_CALLS = 300
MAX_DEFINITIONS = 2000  # In one file. Generated files with more are cut into windows.
MAX_CODE_LINE = 1000
JS = re.compile(r"""^[ \t]*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?(?:
    (?P<cls>class|interface)\s+(?P<c>[A-Za-z_$][\w$]*)
  | (?:async\s+)?function\s*+\*?\s*+(?P<f>[A-Za-z_$][\w$]*)
  | (?:const|let|var)\s+(?P<a>[A-Za-z_$][\w$]*)\s*(?::[^=\n]+)?=\s*(?:async\s*)?
      (?:\([^)\n]*\)|[A-Za-z_$][\w$]*)\s*(?::[^=\n]+)?=>
  | (?:(?:public|private|protected|static|async|get|set|readonly)\s+)*
      (?P<m>(?!(?:if|for|while|switch|catch|return|function|with)\b)[A-Za-z_$][\w$]*)
      \s*\([^;\n]*\)\s*(?::[^{\n]{1,200})?\{
)""", re.M | re.X)
GO = re.compile(
    r"^(?:func\s+(?:\(\s*\w++\s+\*?(?P<r>\w++)[^)\n]*\)\s*)?(?P<f>\w+)|type\s+(?P<c>\w+)\s+(?:struct|interface))", re.M
)
RUST = re.compile(
    r"^[ \t]*(?:pub(?:\([^)\n]*\))?\s+)?(?:(?:async|const|unsafe)\s+)*"
    r"(?:fn\s+(?P<f>\w+)|(?P<cls>impl|trait|struct|enum)(?:<[^>\n]*>)?\s+"
    r"(?:[^{\n]{1,300}?\sfor\s+)?(?P<c>\w+))", re.M
)
BRACE_LANGUAGES = {"javascript": JS, "typescript": JS, "go": GO, "rust": RUST}
STRINGS = re.compile(
    r"//[^\n]*|/\*.*?(?:\*/|\Z)|(?<!\\)(?:'(?:\\.|[^'\\\n])*+'|\"(?:\\.|[^\"\\\n])*+\"|`(?:\\.|[^`\\])*+`)", re.S
)
CALL = re.compile(r"\b([A-Za-z_$][\w$]*)\s*\(")
KEYWORDS = {
    "if", "for", "while", "switch", "catch", "return", "function", "func", "fn", "match", "await", "typeof",
    "constructor", "super",
}
DEFINITIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
type Definition = ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
# Python prints a warning about odd string escapes in the code it parses. It would fill our log.
warnings.filterwarnings("ignore", category=SyntaxWarning, module="uploaded")


def cut(file: SourceFile) -> list[Piece]:
    lines = file.text.split("\n")
    pieces: list[Piece] | None = None
    if file.language == "python":
        pieces = _python(file.path, file.text, lines)
    elif file.language == "markdown":
        pieces = _markdown(file.path, lines)
    elif file.language in BRACE_LANGUAGES and max(map(len, lines)) <= MAX_CODE_LINE:
        pieces = _braces(file.path, file.text, lines, BRACE_LANGUAGES[file.language])
    if pieces is None:
        starts = range(1, len(lines) + 1, WINDOW)
        pieces = [p for s in starts for p in _piece(file.path, lines, s, min(s + WINDOW - 1, len(lines)), "window")]
    return pieces


def _piece(
    path: str, lines: Sequence[str], start: int, end: int, kind: str = "module", name: str = ""
) -> list[Piece]:
    while start <= end and not lines[start - 1].strip():
        start += 1
    while end >= start and not lines[end - 1].strip():
        end -= 1
    text = _join(lines, start, end)
    if not re.search(r"\w", text):
        return []
    calls = [] if kind == "section" else _calls_in(text)
    return [Piece(kind, (name or path)[:MAX_NAME], start, end, lines[start - 1].strip()[:200], "", text, calls)]


def _join(lines: Sequence[str], start: int, end: int) -> str:
    return "\n".join(lines[start - 1 : end])[:MAX_TEXT]


def _calls_in(text: str, but: str = "") -> list[str]:
    return _names(set(CALL.findall(text)) - KEYWORDS - {but})


def _names(names: Iterable[str]) -> list[str]:
    return sorted(n for n in names if len(n) <= MAX_NAME)[:MAX_CALLS]


def _rest(path: str, lines: Sequence[str], used: Iterable[tuple[int, int]]) -> list[Piece]:
    """Module-level code between definitions."""
    pieces, taken = list[Piece](), set[int]()
    for a, b in used:
        taken.update(range(a, b + 1))
    start = None
    for n in range(1, len(lines) + 2):
        free = n <= len(lines) and n not in taken
        if free and start is None:
            start = n
        if start and (not free or n - start >= WINDOW):
            pieces += _piece(path, lines, start, n - 1)
            start = n if free else None
    return pieces


# Python


def _python(path: str, text: str, lines: Sequence[str]) -> list[Piece] | None:
    """None when the file cannot be parsed. It is still searchable as plain windows."""
    try:
        body = ast.parse(text, "uploaded").body
        tops = [node for node in body if isinstance(node, DEFINITIONS)]
        pieces = [p for node in tops for p in _definition(node, lines, "", inside_class=False)]
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None
    return pieces + _rest(path, lines, [(_first_line(n), n.end_lineno or n.lineno) for n in tops])


def _first_line(node: Definition) -> int:
    return min([node.lineno, *(d.lineno for d in node.decorator_list)])


def _definition(node: Definition, lines: Sequence[str], prefix: str, *, inside_class: bool) -> list[Piece]:
    start, end, name = _first_line(node), node.end_lineno or node.lineno, f"{prefix}{node.name}"[:MAX_NAME]
    signature = " ".join(line.strip() for line in lines[node.lineno - 1 : max(node.lineno, node.body[0].lineno - 1)])
    signature, doc = signature[:300], (ast.get_docstring(node) or "")[:MAX_TEXT]
    if not isinstance(node, ast.ClassDef):
        kind = "method" if inside_class else "function"
        return [Piece(kind, name, start, end, signature, doc, _join(lines, start, end), _python_calls(node))]
    members = [n for n in node.body if isinstance(n, DEFINITIONS)]
    head = min([end, *(_first_line(m) - 1 for m in members)])
    pieces = [Piece("class", name, start, end, signature, doc, _join(lines, start, head).rstrip())]
    for member in members:
        pieces += _definition(member, lines, f"{name}.", inside_class=True)
    return pieces


def _python_calls(node: ast.AST) -> list[str]:
    called = [n.func for n in ast.walk(node) if isinstance(n, ast.Call)]
    return _names({f.id for f in called if isinstance(f, ast.Name)} | {
        f.attr for f in called if isinstance(f, ast.Attribute)
    })


# Languages with braces


@dataclass(frozen=True)
class _Found:
    start: int
    end: int
    name: str
    is_class: bool
    is_method: bool
    receiver: str | None


class _Code:
    """A file without its strings and comments, and where its brackets close."""

    def __init__(self, text: str):
        # Blanked and not removed, so braces inside them do not count and every position stays the same.
        self.text = STRINGS.sub(lambda m: re.sub(r"[^\n]", " ", m[0]), text)
        self.braces, self.brackets = _pairs(self.text, "{", "}"), _pairs(self.text, "(", ")")
        self._opens = sorted(self.braces)
        self._semicolons = [m.start() for m in re.finditer(";", self.text)]
        self._newlines = [m.start() for m in re.finditer("\n", self.text)]

    def line(self, position: int) -> int:
        return bisect_left(self._newlines, position) + 1

    def body(self, match: re.Match[str]) -> int | None:
        """Position of the brace that opens the body. Braces inside the parameter list do not count."""
        at = match.end()
        if match[0].endswith("{"):
            return at - 1
        if match[0].endswith("=>"):  # An arrow function may have an expression instead of a body.
            body = re.compile(r"\s*\{").match(self.text, at)
            return body.end() - 1 if body else None
        if params := re.compile(r"\s*(?:<[^>{]{0,300}>)?\s*\(").match(self.text, at):
            closed = self.brackets[params.end() - 1]
            at = closed + 1 if closed is not None else at
        i = bisect_left(self._opens, at)
        if i == len(self._opens):
            return None
        opening = self._opens[i]
        return opening if bisect_left(self._semicolons, at) == bisect_left(self._semicolons, opening) else None


def _pairs(text: str, opening: str, closing: str) -> dict[int, int | None]:
    pairs: dict[int, int | None] = {}
    waiting: list[int] = []
    for m in re.finditer(f"[{re.escape(opening + closing)}]", text):
        if m[0] == opening:
            pairs[m.start()] = None
            waiting.append(m.start())
        elif waiting:
            pairs[waiting.pop()] = m.start()
    return pairs


def _braces(path: str, text: str, lines: Sequence[str], pattern: re.Pattern[str]) -> list[Piece] | None:
    found = _find_definitions(_Code(text), pattern)
    if found is None:
        return None
    pieces, used = list[Piece](), list[tuple[int, int]]()
    parents: list[tuple[_Found, str]] = []
    for i, d in enumerate(found):
        parents = [(p, name) for p, name in parents if p.end >= d.end and p.start <= d.start]
        parent, outer = parents[-1] if parents else (None, d.receiver)
        if (parent and not parent.is_class) or (d.is_method and not parent):
            continue  # A nested helper, or a call that only looks like a method.
        name = (f"{outer}.{d.name}" if outer else d.name)[:MAX_NAME]
        kind = "class" if d.is_class else "method" if outer else "function"
        body = _join(lines, d.start, _class_head(found, i) if d.is_class else d.end)
        signature, doc = lines[d.start - 1].strip()[:300], _comment_above(lines, d.start)
        calls = [] if d.is_class else _calls_in(body, but=d.name)
        pieces.append(Piece(kind, name, d.start, d.end, signature, doc, body, calls))
        parents.append((d, name))
        if not parent:
            used.append((d.start, d.end))
    return pieces + _rest(path, lines, used)


def _find_definitions(code: _Code, pattern: re.Pattern[str]) -> list[_Found] | None:
    found: list[_Found] = []
    for m in pattern.finditer(code.text):
        groups = {k: v for k, v in m.groupdict().items() if v}
        name = next((groups[k] for k in ("c", "f", "a", "m") if k in groups), None)
        if name is None:
            continue
        opening = code.body(m)
        if opening is not None:
            closed = code.braces[opening]
            end = code.line(closed if closed is not None else len(code.text))
        elif "a" in groups:
            end = code.line(m.end())
        else:
            continue
        start = m.start() + len(m[0]) - len(m[0].lstrip())
        found.append(_Found(code.line(start), end, name, "c" in groups, "m" in groups, groups.get("r")))
        if len(found) > MAX_DEFINITIONS:
            return None
    return found


def _class_head(found: Sequence[_Found], i: int) -> int:
    """The last line before the first member."""
    start, end = found[i].start, found[i].end
    after = bisect_right(found, start, key=lambda d: d.start)
    return min(end, found[after].start - 1) if after < len(found) else end


def _comment_above(lines: Sequence[str], start: int) -> str:
    above: list[str] = []
    for line in reversed(lines[max(0, start - 12) : start - 1]):
        if not re.match(r"\s*(//|/?\*)", line):
            break
        above.insert(0, line.strip(" /*\t"))
    return " ".join(above).strip()


def _markdown(path: str, lines: Sequence[str]) -> list[Piece]:
    heads, fenced = list[int](), False
    for n, line in enumerate(lines, 1):
        if line.lstrip().startswith("```"):
            fenced = not fenced
        elif not fenced and re.match(r"#{1,6}\s+\S", line):
            heads.append(n)
    pieces = _piece(path, lines, 1, (heads[0] if heads else len(lines) + 1) - 1, "section")
    for a, b in zip(heads, [*heads[1:], len(lines) + 1], strict=False):
        pieces += _piece(path, lines, a, b - 1, "section", lines[a - 1].strip("# \t"))
    return pieces
