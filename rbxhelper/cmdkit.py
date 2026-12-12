"""Declarative command specs: argument/flag parsing, usage lines and typo suggestions.

Pure functions only (no I/O, no Roblox calls) so every rule here is testable on its own.
"""
from __future__ import annotations

import difflib
from dataclasses import dataclass, field
from typing import Any

from .api import ApiError

ARG_KINDS = ("user", "item", "group", "place", "int", "choice", "text", "path")
JOINED_KINDS = ("text", "item", "place", "path")   # a variadic arg of these kinds is one space-joined string
FLAG_TYPES = (bool, int, str, list)


class UsageError(ApiError):
    """Bad arguments for a command. Carries the usage line so the shell can show it."""

    def __init__(self, message: str, usage: str = ""):
        super().__init__(f"{message}" + (f"\n  usage: {usage}" if usage else ""))
        self.usage = usage


@dataclass
class Arg:
    name: str
    kind: str = "text"
    required: bool = True
    variadic: bool = False        # takes every remaining token (must be last)
    choices: tuple[str, ...] | None = None
    default: Any = None
    help: str = ""

    def __post_init__(self):
        if self.kind not in ARG_KINDS:
            raise ValueError(f"unknown arg kind {self.kind!r}")


@dataclass
class Flag:
    name: str                     # long name without dashes: "every" -> --every
    type: type = bool
    default: Any = None
    short: str | None = None      # one letter: "b" -> -b
    help: str = ""
    choices: tuple[str, ...] | None = None   # for str (one value) and list (each comma-separated value)
    metavar: str = ""

    def __post_init__(self):
        if self.type not in FLAG_TYPES:
            raise ValueError(f"unsupported flag type {self.type!r}")


@dataclass
class ParsedArgs:
    values: dict[str, Any] = field(default_factory=dict)
    flags: dict[str, Any] = field(default_factory=dict)

    def __getitem__(self, key: str) -> Any:
        if key in self.values:
            return self.values[key]
        return self.flags[key]

    def get(self, key: str, default: Any = None) -> Any:
        if key in self.values:
            return self.values[key]
        return self.flags.get(key, default)


# Flags every command accepts. The shell strips these off before the command's own parsing.
GLOBAL_FLAGS = [
    Flag("json", bool, False, help="print the result as JSON instead of tables"),
    Flag("limit", int, None, metavar="N", help="show at most N rows"),
    Flag("out", str, None, metavar="PATH", help="also write the result (JSON) to a file"),
    Flag("fresh", bool, False, help="skip the response cache for this command"),
]


def _arg_label(a: Arg) -> str:
    core = a.name + ("..." if a.variadic else "")
    if a.choices:
        core = "|".join(a.choices)
    return f"<{core}>" if a.required else f"[{core}]"


def _flag_label(f: Flag) -> str:
    if f.type is bool:
        return f"[--{f.name}]"
    meta = f.metavar or ("|".join(f.choices) if f.choices else f.name.upper())
    return f"[--{f.name} {meta}]"


def usage_line(name: str, args: list[Arg], flags: list[Flag]) -> str:
    return " ".join([name] + [_arg_label(a) for a in args] + [_flag_label(f) for f in flags])


def _coerce_flag(f: Flag, raw: str, usage: str) -> Any:
    if f.type is int:
        try:
            return int(raw)
        except ValueError:
            raise UsageError(f"--{f.name} needs a whole number, got '{raw}'", usage)
    if f.type is list:
        vals = [v.strip().lower() for v in raw.split(",") if v.strip()]
        if not vals:
            raise UsageError(f"--{f.name} needs at least one value", usage)
        if f.choices:
            bad = [v for v in vals if v not in f.choices]
            if bad:
                raise UsageError(f"--{f.name}: unknown '{bad[0]}' (choose from {', '.join(f.choices)})", usage)
        return vals
    if f.choices and raw.lower() not in f.choices:
        raise UsageError(f"--{f.name} must be one of {', '.join(f.choices)}", usage)
    return raw.lower() if f.choices else raw


def _coerce_arg(a: Arg, raw: str, usage: str) -> Any:
    if a.kind == "int":
        try:
            return int(raw)
        except ValueError:
            raise UsageError(f"<{a.name}> must be a whole number, got '{raw}'", usage)
    if a.choices is not None:
        if raw.lower() not in a.choices:
            raise UsageError(f"<{a.name}> must be one of {', '.join(a.choices)}, got '{raw}'", usage)
        return raw.lower()
    return raw


def split_flags(argv: list[str], flags: list[Flag], usage: str = "", strict: bool = True
                ) -> tuple[list[str], dict[str, Any]]:
    """Pull the given flags out of argv. Returns (positional tokens, {flag name: value}).

    strict=False leaves unknown --flags in the positional list (used for the global pass, so a
    command's own flags survive to its own parse).
    """
    by_long = {f.name: f for f in flags}
    by_short = {f.short: f for f in flags if f.short}
    out = {f.name: (False if f.type is bool and f.default is None else f.default) for f in flags}
    pos: list[str] = []
    i, literal = 0, False
    while i < len(argv):
        tok = argv[i]
        i += 1
        if literal:
            pos.append(tok)
            continue
        if tok == "--":
            literal = True
            if not strict:
                pos.append(tok)       # the command's own parse needs to see it too
            continue
        f, raw = None, None
        if tok.startswith("--") and len(tok) > 2:
            name, eq, val = tok[2:].partition("=")
            f = by_long.get(name.lower())
            if f is None:
                if strict:
                    raise UsageError(f"unknown flag '{tok}'", usage)
                pos.append(tok)
                continue
            raw = val if eq else None
        elif tok.startswith("-") and len(tok) == 2 and tok[1].isalpha():
            f = by_short.get(tok[1])
            if f is None:
                if strict:
                    raise UsageError(f"unknown flag '{tok}'", usage)
                pos.append(tok)
                continue
        else:
            pos.append(tok)
            continue
        if f.type is bool:
            if raw is not None:
                if raw.lower() in ("1", "true", "yes", "on"):
                    out[f.name] = True
                elif raw.lower() in ("0", "false", "no", "off"):
                    out[f.name] = False
                else:
                    raise UsageError(f"--{f.name} is on/off, got '{raw}'", usage)
            else:
                out[f.name] = True
            continue
        if raw is None:
            if i >= len(argv):
                raise UsageError(f"--{f.name} needs a value", usage)
            raw = argv[i]
            i += 1
        out[f.name] = _coerce_flag(f, raw, usage)
    return pos, out


def parse(args: list[Arg], flags: list[Flag], argv: list[str], usage: str = "") -> ParsedArgs:
    """Parse a command line (without the command name) against its spec."""
    if any(a.variadic for a in args[:-1]):
        raise ValueError("only the last Arg may be variadic")
    pos, fl = split_flags(argv, flags, usage, strict=True)
    values: dict[str, Any] = {}
    k = 0
    for a in args:
        if a.variadic:
            rest = pos[k:]
            k = len(pos)
            if not rest:
                if a.required:
                    raise UsageError(f"missing <{a.name}>", usage)
                values[a.name] = a.default
            elif a.kind in JOINED_KINDS:
                values[a.name] = " ".join(rest)          # names with spaces: "game tower defense"
            else:
                values[a.name] = [_coerce_arg(a, r, usage) for r in rest]
            continue
        if k < len(pos):
            values[a.name] = _coerce_arg(a, pos[k], usage)
            k += 1
        elif a.required:
            raise UsageError(f"missing <{a.name}>", usage)
        else:
            values[a.name] = a.default
    if k < len(pos):
        raise UsageError(f"unexpected '{pos[k]}'", usage)
    return ParsedArgs(values, fl)


def suggest(word: str, names: list[str], n: int = 3) -> list[str]:
    """Closest command names for a typo: prefix matches first, then difflib similarity."""
    word = word.lower()
    if not word:
        return []
    pref = [x for x in names if x.startswith(word)]
    close = difflib.get_close_matches(word, names, n=n, cutoff=0.6)
    out: list[str] = []
    for x in pref + close:
        if x not in out:
            out.append(x)
    return out[:n]
