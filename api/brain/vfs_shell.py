"""A bounded interpreter for read-only commands over VirtualFS."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from threading import Lock
from time import monotonic

import re2
from pydantic import BaseModel, Field

from .config import Settings
from .vfs import MISSING, Entry, VirtualFS

COMMANDS = "ls tree cat head tail grep find wc sort uniq cut stat pwd cd search".split()
WRITES = {"rm", "mv", "cp", "touch", "mkdir", "tee", "rmdir", "chmod", "chown", "ln", "truncate"}
WRITE_ERROR = (
    "Read-only file system. Use capture_source for new material, propose_update for a "
    "correction, or scratch_write for a note; delete, rename and approve in the console."
)
UNSUPPORTED = "Unsupported shell syntax; brain_shell only accepts read-only virtual commands"


class ShellFile(BaseModel):
    id: str
    path: str


class ShellResult(BaseModel):
    stdout: str = ""
    stderr: str = ""
    exit_code: int = 0
    truncated: bool = False
    contains_unreviewed: bool = False
    files: list[ShellFile] = Field(default_factory=list)


class ShellError(ValueError):
    def __init__(self, message: str, code: int = 2) -> None:
        super().__init__(message)
        self.code = code


class LimitError(ShellError):
    pass


@dataclass(frozen=True)
class Word:
    text: str
    pattern: str
    wildcard: bool = False


@dataclass
class Stage:
    words: list[Word] = field(default_factory=list)
    quiet: bool = False


def lex(command: str) -> Iterator[Word | str]:
    literal: list[str] = []
    pattern: list[str] = []
    wildcard = False
    started = False
    quote = ""
    i = 0

    def add(char: str, quoted: bool) -> None:
        nonlocal wildcard, started
        literal.append(char)
        if quoted and char in "*?[":
            pattern.append(f"[{char}]")
        else:
            pattern.append(char)
        wildcard |= not quoted and char in "*?["
        started = True

    def expands() -> bool:
        if i + 1 == len(command):
            return False
        next_char = command[i + 1]
        return next_char.isalnum() or next_char in "_({*#?@$!-"

    while i < len(command):
        char = command[i]
        if char == "\x00":
            raise ShellError(UNSUPPORTED)
        if quote:
            if char == quote:
                quote = ""
            elif quote == '"' and (char == "`" or (char == "$" and expands())):
                raise ShellError(UNSUPPORTED)
            elif quote == '"' and char == "\\" and command[i + 1 : i + 2] in ('"', "\\", "$", "`"):
                i += 1
                add(command[i], True)
            else:
                add(char, True)
            i += 1
            continue
        if char in "\"'":
            quote = char
            started = True
            i += 1
            continue
        if char == "\\":
            i += 1
            if i >= len(command) or command[i] in "\r\n\x00":
                raise ShellError(UNSUPPORTED)
            add(command[i], True)
            i += 1
            continue
        rest = command[i:]
        redirect = "2>/dev/null"
        operator = next((op for op in ("&&", "||", "|", ";") if rest.startswith(op)), "")
        if (
            not started
            and rest.startswith(redirect)
            and (len(rest) == len(redirect) or rest[len(redirect)] in " \t\r\n|;&")
        ):
            operator = redirect
        if char in " \t" or operator:
            if started:
                yield Word("".join(literal), "".join(pattern), wildcard)
                literal.clear()
                pattern.clear()
                started = wildcard = False
            if operator:
                yield operator
            i += len(operator) or 1
            continue
        if char == ">":
            raise ShellError(WRITE_ERROR, 1)
        if char in "<&`(){}\r\n" or (char == "$" and expands()):
            raise ShellError(UNSUPPORTED)
        add(char, False)
        i += 1
    if quote:
        raise ShellError("Unterminated quote")
    if started:
        yield Word("".join(literal), "".join(pattern), wildcard)


def parse(command: str, max_stages: int) -> list[tuple[str, list[Stage]]]:
    pipelines: list[tuple[str, list[Stage]]] = [(";", [Stage()])]
    for token in lex(command):
        _, stages = pipelines[-1]
        stage = stages[-1]
        if isinstance(token, Word):
            stage.words.append(token)
        elif token == "2>/dev/null":
            stage.quiet = True
        elif not stage.words:
            raise ShellError("Expected a command")
        elif token == "|":
            if len(stages) >= max_stages:
                raise LimitError("Pipeline stage limit exceeded")
            stages.append(Stage())
        else:
            pipelines.append((token, [Stage()]))
    if not pipelines[-1][1][-1].words:
        op, stages = pipelines[-1]
        if op == ";" and len(stages) == 1 and not stages[0].quiet:
            pipelines.pop()
        else:
            raise ShellError("Expected a command")
    for _, stages in pipelines:
        for stage in stages:
            name, *args = (word.text for word in stage.words)
            if name in WRITES or (
                name == "sed" and any(arg.startswith("-") and "i" in arg for arg in args)
            ):
                raise ShellError(WRITE_ERROR, 1)
            if name in {"for", "while", "until", "if", "case", "do", "function", "select"}:
                raise ShellError(UNSUPPORTED)
    return pipelines


@dataclass(frozen=True)
class Ref:
    entry: Entry
    context: str = "fs_read"


@dataclass(frozen=True)
class Piece:
    text: str
    refs: tuple[Ref, ...] = ()


def _lines(pieces: Iterable[Piece]) -> Iterator[Piece]:
    carry: list[str] = []
    refs: set[Ref] = set()
    for piece in pieces:
        start = 0
        while (end := piece.text.find("\n", start)) >= 0:
            carry.append(piece.text[start : end + 1])
            refs.update(piece.refs)
            yield Piece("".join(carry), tuple(refs))
            carry.clear()
            refs.clear()
            start = end + 1
        if start < len(piece.text):
            carry.append(piece.text[start:])
            refs.update(piece.refs)
    if carry:
        yield Piece("".join(carry), tuple(refs))


class Buffer:
    def __init__(self, max_bytes: int) -> None:
        self.pieces: list[Piece] = []
        self.size = 0
        self.max_bytes = max_bytes

    def add(self, piece: Piece) -> None:
        self.size += len(piece.text.encode("utf-8"))
        if self.size > self.max_bytes:
            raise LimitError("Stage byte limit exceeded")
        if piece.text:
            self.pieces.append(piece)


class ReturnedOutput:
    def __init__(self, max_chars: int) -> None:
        self.remaining = max_chars
        self.truncated = False
        self.stdout: list[str] = []
        self.stderr: list[str] = []
        self.refs: set[Ref] = set()

    def add(self, piece: Piece, *, error: bool = False) -> None:
        value = piece.text
        if len(value) > self.remaining:
            self.truncated = True
            value = value[: value.rfind("\n", 0, self.remaining) + 1]
            self.remaining = len(value)
        self.remaining -= len(value)
        if value:
            (self.stderr if error else self.stdout).append(value)
            self.refs.update(piece.refs)


_active: dict[tuple[str, str], int] = {}
_active_lock = Lock()


def acquire(key: tuple[str, str], maximum: int) -> bool:
    with _active_lock:
        count = _active.get(key, 0)
        if count >= maximum:
            return False
        _active[key] = count + 1
        return True


def release(key: tuple[str, str]) -> None:
    with _active_lock:
        count = _active[key]
        if count == 1:
            del _active[key]
        else:
            _active[key] = count - 1


def _name(entry: Entry) -> str:
    return entry.path.rsplit("/", 1)[-1] or "/"


def _absolute(cwd: str, path: str) -> str:
    parts = [] if path.startswith("/") else cwd.strip("/").split("/")
    parts = [part for part in parts if part]
    for part in path.split("/"):
        if part == "..":
            if parts:
                parts.pop()
        elif part not in ("", "."):
            parts.append(part)
    return "/" + "/".join(parts)


def _flags(args: list[Word], allowed: str) -> tuple[set[str], list[Word]]:
    flags: set[str] = set()
    for index, arg in enumerate(args):
        if arg.text == "--":
            return flags, args[index + 1 :]
        if not arg.text.startswith("-") or arg.text == "-":
            return flags, args[index:]
        if not set(arg.text[1:]) <= set(allowed):
            raise ShellError("Unsupported option")
        flags.update(arg.text[1:])
    return flags, []


def _number(value: str) -> int:
    if not value.isascii() or not value.isdecimal() or len(value) > 9:
        raise ShellError("Expected a non-negative integer")
    return int(value)


def _directory(entry: Entry) -> Entry:
    if not entry.directory:
        raise ShellError("Not a directory", 1)
    return entry


class Shell:
    def __init__(self, fs: VirtualFS, settings: Settings, deadline: float | None = None) -> None:
        self.fs = fs
        self.settings = settings
        self.deadline = (
            deadline if deadline is not None else monotonic() + settings.fs_timeout_seconds
        )
        self.cwd = "/"
        self.scanned = 0
        self.sources_read: set[str] = set()
        self.output = ReturnedOutput(settings.fs_max_output_chars)

    def check_time(self) -> None:
        if monotonic() >= self.deadline:
            raise LimitError("Command timed out")

    def _scan(self, text: str) -> None:
        self.scanned += len(text.encode("utf-8"))
        if self.scanned > self.settings.fs_max_scan_bytes:
            raise LimitError("Scan byte limit exceeded")

    def _read(self, entry: Entry) -> Iterator[Piece]:
        if entry.directory:
            raise ShellError("Is a directory", 1)
        ref = (
            Ref(entry)
            if entry.source_file or entry.knowledge_file or entry.kind == "entity"
            else None
        )
        for text in self.fs.read(entry):
            self.check_time()
            if entry.source_file:
                self.sources_read.add(entry.id)
            self._scan(text)
            yield Piece(text, (ref,) if ref else ())

    def _children(self, entry: Entry) -> Iterator[Entry]:
        for child in self.fs.children(entry):
            self.check_time()
            yield child

    def _expand(self, word: Word) -> Iterator[Entry]:
        self.check_time()
        path = _absolute(self.cwd, word.pattern if word.wildcard else word.text)
        if not word.wildcard:
            entry = self.fs.lookup(path)
            if word.text.endswith("/"):
                _directory(entry)
            yield entry
            return

        def walk(parent: Entry, parts: list[str]) -> Iterator[Entry]:
            if not parts:
                if not word.text.endswith("/") or parent.directory:
                    yield parent
                return
            pattern, *remaining = parts
            for child in self._children(parent):
                if fnmatchcase(_name(child), pattern) and (not remaining or child.directory):
                    yield from walk(child, remaining)

        found = False
        for entry in walk(self.fs.lookup("/"), [part for part in path.split("/") if part]):
            found = True
            yield entry
        if not found:
            raise FileNotFoundError(MISSING)

    def _paths(self, args: list[Word], default: str | None = None) -> Iterator[Entry]:
        if not args and default is not None:
            args = [Word(default, default)]
        for arg in args:
            yield from self._expand(arg)

    def _one(self, args: list[Word], default: str | None = None) -> Entry:
        paths = self._paths(args, default)
        entry = next(paths, None)
        if entry is None or next(paths, None) is not None:
            raise ShellError("Expected one path")
        return entry

    def _walk(self, entry: Entry, depth: int = 0, maximum: int | None = None):
        self.check_time()
        yield entry, depth
        if entry.directory and (maximum is None or depth < maximum):
            for child in self._children(entry):
                if not child.recursive_opt_in:
                    yield from self._walk(child, depth + 1, maximum)

    def _input(self, args: list[Word], stdin: list[Piece] | None) -> Iterator[Piece]:
        if not args:
            if stdin is None:
                raise ShellError("Expected a file path or piped input")
            yield from stdin
        else:
            for entry in self._paths(args):
                yield from self._read(entry)

    def _compare(self, args: list[Word], stdin: list[Piece] | None, output: Buffer) -> int:
        flags, args = _flags(args, "inlcvrFE")
        if not args:
            raise ShellError("Expected a grep pattern")
        pattern, *paths = args
        if "F" in flags and "E" in flags:
            raise ShellError("Choose either -F or -E")
        options = re2.Options()
        options.log_errors = False
        options.case_sensitive = "i" not in flags
        options.literal = "E" not in flags
        try:
            regex = re2.compile(pattern.text, options=options)
        except re2.error:
            raise ShellError("Invalid RE2 pattern") from None

        def match(lines: Iterable[Piece], path: str | None) -> int:
            count = 0
            prefix = (
                f"{path}:" if path and (len(paths) > 1 or "r" in flags or paths[0].wildcard) else ""
            )
            for number, line in enumerate(_lines(lines), 1):
                self.check_time()
                if bool(regex.search(line.text.removesuffix("\n"))) == ("v" in flags):
                    continue
                count += 1
                if "l" in flags:
                    output.add(Piece(f"{path or '(standard input)'}\n"))
                    break
                if "c" not in flags:
                    line_prefix = prefix + (f"{number}:" if "n" in flags else "")
                    output.add(
                        Piece(
                            line_prefix + line.text,
                            tuple(Ref(ref.entry, "fs_search") for ref in line.refs),
                        )
                    )
            if "c" in flags and "l" not in flags:
                output.add(Piece(f"{prefix}{count}\n"))
            return count

        if not paths and stdin is not None:
            for piece in stdin:
                self._scan(piece.text)
            return 0 if match(stdin, None) else 1
        if not paths and "r" not in flags:
            raise ShellError("Expected a file path or piped input")
        matches = 0
        seen: set[str] = set()
        for root in self._paths(paths, "."):
            if root.directory and "r" not in flags:
                raise ShellError("Is a directory", 1)
            for entry, _ in self._walk(root, maximum=None if "r" in flags else 0):
                if not entry.directory and entry.path not in seen:
                    seen.add(entry.path)
                    matches += match(self._read(entry), entry.path)
        return 0 if matches else 1

    def _list(self, args: list[Word], output: Buffer) -> bool:
        flags, args = _flags(args, "l1")
        count = 0
        for root in self._paths(args, "."):
            for entry in self._children(root) if root.directory else (root,):
                if count >= self.settings.fs_max_ls_entries:
                    output.add(Piece("Listing limited; use find or search.\n"))
                    return True
                kind = "directory " if entry.directory else "file "
                output.add(Piece((kind if "l" in flags else "") + _name(entry) + "\n"))
                count += 1
        return False

    def _walk_command(self, name: str, args: list[Word], output: Buffer) -> None:
        maximum = None
        pattern = None
        kind = None
        paths: list[Word] = []
        i = 0
        while i < len(args):
            value = args[i].text
            if value in {"-maxdepth", "-name", "-type", "-L"}:
                if i + 1 == len(args):
                    raise ShellError("Missing option value")
                i += 1
                option = args[i].text
                if value == "-maxdepth" or (value == "-L" and name == "tree"):
                    maximum = _number(option)
                elif value == "-name" and name == "find":
                    pattern = option
                elif value == "-type" and option in {"d", "f"} and name == "find":
                    kind = option
                else:
                    raise ShellError("Unsupported option")
            elif value.startswith("-"):
                raise ShellError("Unsupported option")
            else:
                paths.append(args[i])
            i += 1
        seen: set[str] = set()
        for root in self._paths(paths, "."):
            for entry, depth in self._walk(root, maximum=maximum):
                if entry.path in seen:
                    continue
                seen.add(entry.path)
                if pattern is not None and not fnmatchcase(_name(entry), pattern):
                    continue
                if kind is not None and entry.directory != (kind == "d"):
                    continue
                label = f"{'  ' * depth}{_name(entry)}" if name == "tree" and depth else entry.path
                output.add(Piece(label + "\n"))

    def _stage(self, stage: Stage, stdin: list[Piece] | None, output: Buffer) -> int:
        name, *args = stage.words
        match name.text:
            case "pwd":
                if args:
                    raise ShellError("pwd takes no arguments")
                output.add(Piece(self.cwd + "\n"))
            case "cd":
                self.cwd = _directory(self._one(args, "/")).path
            case "ls":
                self.output.truncated |= self._list(args, output)
            case "tree" | "find":
                self._walk_command(name.text, args, output)
            case "stat":
                if not args:
                    raise ShellError("Expected a file path")
                for entry in self._paths(args):
                    output.add(
                        Piece(f"{entry.path}\nType: {'directory' if entry.directory else 'file'}\n")
                    )
            case "cat":
                for piece in self._input(
                    args[1:] if args and args[0].text == "--" else args, stdin
                ):
                    output.add(piece)
            case "head" | "tail":
                self._head_tail(name.text, args, stdin, output)
            case "grep":
                return self._compare(args, stdin, output)
            case "wc":
                self._count(args, stdin, output)
            case "sort" | "uniq" | "cut":
                self._filter(name.text, args, stdin, output)
            case "search":
                if not 1 <= len(args) <= 2 or not args[0].text.strip():
                    raise ShellError("Usage: search QUERY [PATH]")
                path = self._one(args[1:], "/knowledge")
                for hit in self.fs.search(args[0].text, path, 20):
                    self.check_time()
                    if hit.entry.source_file:
                        self.sources_read.add(hit.entry.id)
                    self._scan(hit.text)
                    output.add(
                        Piece(f"{hit.entry.path}:{hit.text}\n", (Ref(hit.entry, "fs_search"),))
                    )
            case _:
                raise ShellError("Command not supported; see ls / and cat /README.md", 127)
        return 0

    def _head_tail(self, name: str, args: list[Word], stdin: list[Piece] | None, output: Buffer):
        count = 10
        if args and args[0].text == "-n":
            if len(args) == 1:
                raise ShellError("Missing line count")
            count, args = _number(args[1].text), args[2:]
        elif args and args[0].text != "--" and args[0].text.startswith("-"):
            count, args = _number(args[0].text[1:]), args[1:]
        if args and args[0].text == "--":
            args = args[1:]
        if not count:
            if not args and stdin is None:
                raise ShellError("Expected a file path or piped input")
            for entry in self._paths(args):
                if entry.directory:
                    raise ShellError("Is a directory", 1)
            return
        lines = _lines(self._input(args, stdin))
        if name == "head":
            for index, line in enumerate(lines, 1):
                output.add(line)
                if index >= count:
                    break
        else:
            tail: deque[tuple[Piece, int]] = deque()
            size = 0
            for line in lines:
                if len(tail) == count:
                    size -= tail.popleft()[1]
                weight = len(line.text.encode("utf-8"))
                tail.append((line, weight))
                size += weight
                if size > self.settings.fs_max_stage_bytes:
                    raise LimitError("Stage byte limit exceeded")
            for line, _ in tail:
                output.add(line)

    def _count(self, args: list[Word], stdin: list[Piece] | None, output: Buffer):
        flags, paths = _flags(args, "lwmc")
        flags = flags or {"l", "w", "c"}

        def count(pieces: Iterable[Piece], path: str = "") -> None:
            totals = dict.fromkeys("lwmc", 0)
            in_word = False
            for piece in pieces:
                self.check_time()
                text = piece.text
                totals["l"] += text.count("\n")
                totals["m"] += len(text)
                totals["c"] += len(text.encode("utf-8"))
                if "w" in flags:
                    totals["w"] += len(text.split()) - int(
                        bool(in_word and text and not text[0].isspace())
                    )
                    if text:
                        in_word = not text[-1].isspace()
            output.add(
                Piece(" ".join(str(totals[key]) for key in "lwmc" if key in flags) + path + "\n")
            )

        if paths:
            for entry in self._paths(paths):
                count(self._read(entry), " " + entry.path)
        else:
            count(self._input([], stdin))

    def _filter(self, name: str, args: list[Word], stdin: list[Piece] | None, output: Buffer):
        if name == "cut":
            self._cut(args, stdin, output)
            return
        flags, paths = _flags(args, "rnu" if name == "sort" else "cd")
        lines = _lines(self._input(paths, stdin))
        if name == "sort":
            bounded = Buffer(self.settings.fs_max_stage_bytes)
            for line in lines:
                bounded.add(line)

            def key(line: Piece):
                if "n" not in flags:
                    return line.text.removesuffix("\n")
                number = line.text.split(maxsplit=1)
                try:
                    value = float(number[0])
                except (IndexError, ValueError):
                    return 0.0
                return value if value == value else 0.0

            previous = None
            for line in sorted(bounded.pieces, key=key, reverse="r" in flags):
                self.check_time()
                if "u" not in flags or key(line) != previous:
                    output.add(Piece(line.text.removesuffix("\n") + "\n", line.refs))
                    previous = key(line)
            return

        previous_line = None
        count = 0

        def emit() -> None:
            if previous_line is not None and ("d" not in flags or count > 1):
                prefix = f"{count} " if "c" in flags else ""
                output.add(Piece(prefix + previous_line.text, previous_line.refs))

        for line in lines:
            self.check_time()
            if previous_line is not None and previous_line.text.removesuffix(
                "\n"
            ) == line.text.removesuffix("\n"):
                count += 1
            else:
                emit()
                previous_line, count = line, 1
        emit()

    def _cut(self, args: list[Word], stdin: list[Piece] | None, output: Buffer):
        delimiter = "\t"
        mode = ""
        ranges: list[tuple[int, int | None]] = []
        while args and args[0].text.startswith("-"):
            raw, *args = args
            option = raw.text
            if option == "--":
                break
            if option[:2] not in {"-d", "-f", "-c"}:
                raise ShellError("Unsupported option")
            value = option[2:]
            if not value:
                if not args:
                    raise ShellError("Missing option value")
                value, args = args[0].text, args[1:]
            if option[:2] == "-d":
                if len(value) != 1:
                    raise ShellError("Expected one delimiter character")
                delimiter = value
            else:
                if mode:
                    raise ShellError("Choose either -f or -c")
                mode = option[1]
                for item in value.split(","):
                    start, sep, end = item.partition("-")
                    first = _number(start) if start else 1
                    last = (_number(end) if end else None) if sep else _number(item)
                    if not first or (last is not None and last < first):
                        raise ShellError("Invalid cut range")
                    ranges.append((first - 1, last))
        if not mode:
            raise ShellError("Expected -f or -c")
        for line in _lines(self._input(args, stdin)):
            self.check_time()
            text = line.text.removesuffix("\n")
            if mode == "f" and delimiter not in text:
                output.add(line)
                continue
            values = text if mode == "c" else text.split(delimiter)
            merged: list[tuple[int, int]] = []
            for first, last in sorted((a, min(b or len(values), len(values))) for a, b in ranges):
                if first >= last:
                    continue
                if merged and first <= merged[-1][1]:
                    merged[-1] = merged[-1][0], max(merged[-1][1], last)
                else:
                    merged.append((first, last))
            join = "" if mode == "c" else delimiter
            selected = join.join(value for first, last in merged for value in values[first:last])
            output.add(
                Piece(
                    selected + ("\n" if line.text.endswith("\n") else ""),
                    line.refs,
                )
            )

    def run(self, command: str, cwd: str = "/") -> ShellResult:
        code = 0
        try:
            if max(len(command), len(cwd)) > self.settings.fs_max_command_chars:
                raise LimitError("Command length limit exceeded")
            pipelines = parse(command, self.settings.fs_max_pipeline_stages)
            self.cwd = _directory(self.fs.lookup(_absolute("/", cwd))).path
            for operator, stages in pipelines:
                if (operator == "&&" and code != 0) or (operator == "||" and code == 0):
                    continue
                stdin = None
                for stage in stages:
                    self.check_time()
                    buffer = Buffer(self.settings.fs_max_stage_bytes)
                    try:
                        code = self._stage(stage, stdin, buffer)
                    except LimitError:
                        raise
                    except FileNotFoundError:
                        code = 1
                        if not stage.quiet:
                            self.output.add(Piece(MISSING + "\n"), error=True)
                    except ValueError as exc:
                        code = exc.code if isinstance(exc, ShellError) else 2
                        if not stage.quiet:
                            self.output.add(Piece(str(exc) + "\n"), error=True)
                    stdin = buffer.pieces
                for piece in stdin or ():
                    self.output.add(piece)
            self.check_time()
        except (ShellError, FileNotFoundError) as exc:
            code = exc.code if isinstance(exc, ShellError) else 1
            self.output.add(Piece(str(exc) + "\n"), error=True)
            if isinstance(exc, LimitError):
                self.output.truncated = True
        return self.result(code)

    def result(self, code: int) -> ShellResult:
        entries = {ref.entry for ref in self.output.refs if ref.entry.id}
        files = sorted({(entry.path, entry.id) for entry in entries})
        return ShellResult(
            stdout="".join(self.output.stdout),
            stderr="".join(self.output.stderr),
            exit_code=code,
            truncated=self.output.truncated,
            contains_unreviewed=any(entry.source_file for entry in entries),
            files=[ShellFile(path=path, id=record_id) for path, record_id in files],
        )
