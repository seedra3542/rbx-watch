"""Interactive REPL (prompt_toolkit input with autocomplete + rich output) and one-shot CLI dispatch."""
from __future__ import annotations

import random
import shlex
import sys
import threading
import time
import traceback

from prompt_toolkit import PromptSession
from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
from prompt_toolkit.completion import Completer, Completion, ThreadedCompleter
from prompt_toolkit.formatted_text import HTML
from prompt_toolkit.history import FileHistory
from prompt_toolkit.styles import DynamicStyle, Style
from rich.text import Text

from . import theme
from . import watcher, watchlist
from .api import ApiError, Http, Roblox, Rolimons
from .cmdkit import GLOBAL_FLAGS, UsageError, split_flags, suggest
from .commands import (ALIASES, COMMANDS, REASON_EVIL_ONLY, REASON_NOT_IN_EVIL, Command, Ctx, active,
                       disabled_reason, hidden_now, invoke, resolve)
from .config import HISTORY_FILE, Config, CONFIG_DIR
from .friendbook import FriendBook
from .ui import IndentConsole, Loader, boot, header, placeholders, rule, tip_line
from . import tools, scouting, snapshots, evil, forge, bruter, alts, stalk  # noqa: F401  (register commands)

ERROR_LOG = CONFIG_DIR / "logs" / "errors.log"
_STYLES: dict[str, Style] = {}


def build_style() -> Style:
    """prompt_toolkit style for the current theme (cached per mode; DynamicStyle re-reads it every redraw)."""
    if theme.MODE not in _STYLES:
        _STYLES[theme.MODE] = Style.from_dict({
            "prompt": f"{theme.ACCENT} bold",
            "bottom-toolbar": "noreverse",
            "bottom-toolbar.text": "noreverse",
            "rule": theme.GRID,
            "accent": f"{theme.ACCENT} bold",
            "dim": theme.DIM,
            "completion-menu.completion": f"bg:{theme.MENU_BG} {theme.MENU_FG}",
            "completion-menu.completion.current": f"bg:{theme.ACCENT} #ffffff",
            "completion-menu.meta.completion": f"bg:{theme.MENU_BG} {theme.MENU_META}",
            "completion-menu.meta.completion.current": f"bg:{theme.ACCENT} {theme.MENU_META_CUR}",
        })
    return _STYLES[theme.MODE]


class RbxCompleter(Completer):
    def __init__(self, ctx: Ctx):
        self.ctx = ctx

    def _users(self, word: str):
        """Username suggestions. Order: your friends, then recent lookups, then live search."""
        ctx, w, seen = self.ctx, word.lower(), set()
        mode = ctx.cfg.autofill
        sources = []
        if mode in ("friends", "all"):
            ctx.friendbook.ensure()          # retries on its own if an earlier load failed
            sources.append(("friend", list(ctx.friend_names)))
        sources.append(("recent", list(reversed(ctx.cfg.recent_users))))
        for meta, pool in sources:
            n = 0
            for name in pool:
                low = name.lower()
                if low.startswith(w) and low not in seen:
                    seen.add(low)
                    yield Completion(name, start_position=-len(word), display_meta=meta)
                    n += 1
                    if n >= 25:
                        break
        if mode == "all" and len(w) >= 3:
            try:  # runs in a worker thread (ThreadedCompleter), so blocking is fine
                for u in ctx.rbx.search_users(word, 10):
                    if u["name"].lower() not in seen:
                        seen.add(u["name"].lower())
                        yield Completion(u["name"], start_position=-len(word),
                                         display_meta=f"user · {u['displayName']}")
            except Exception:
                pass  # a failed search must never hide the friend/recent results above

    def _items(self, word: str):
        w, n = word.lower(), 0
        for cand in self.ctx.item_names:
            if cand.lower().startswith(w) or (len(w) >= 2 and w in cand.lower()):
                yield Completion(cand, start_position=-len(word), display_meta="limited")
                n += 1
                if n >= 12:
                    break

    def _options(self, word: str, opts):
        w = word.lower()
        for text_, meta in opts:
            if text_.lower().startswith(w):
                yield Completion(text_, start_position=-len(word), display_meta=meta)

    def get_completions(self, document, complete_event):
        try:
            yield from self._complete(document)
        except Exception:
            return  # autofill must never raise; the next keystroke simply tries again

    def _complete(self, document):
        text = document.text_before_cursor.lstrip("/")
        parts = text.split()
        typing_new = text.endswith(" ")

        # First word → commands (with descriptions shown as meta)
        if len(parts) == 0 or (len(parts) == 1 and not typing_new):
            prefix = parts[0].lower() if parts else ""
            for name, c in COMMANDS.items():
                if name.startswith(prefix) and not disabled_reason(self.ctx.cfg, name):
                    yield Completion(name, start_position=-len(prefix), display_meta=active(c).desc)
            return

        hit = resolve(parts[0])
        if not hit:
            return
        c = active(hit[1])
        word = "" if typing_new else parts[-1]
        done = parts[1:] if typing_new else parts[1:-1]

        if c.spec and word.startswith("-"):
            yield from self._options(word, [(f"--{f.name}", f.help) for f in c.flags + GLOBAL_FLAGS])
            return
        if c.completer:                     # command-specific argument completion
            opts = c.completer(self.ctx, done, len(done))
            if opts == "user":
                yield from self._users(word)
            elif opts:
                yield from self._options(word, opts)
            return
        if c.spec:
            kind, choices = self._spec_slot(c, done)
            if kind == "user":
                yield from self._users(word)
            elif kind == "item":
                yield from self._items(word)
            elif choices:
                yield from self._options(word, [(x, "") for x in choices])
            return
        if c.arg == "user":
            yield from self._users(word)
        elif c.arg == "item":
            yield from self._items(word)

    @staticmethod
    def _spec_slot(c: Command, done: list[str]):
        """(arg kind, choices) of the positional slot being typed, skipping flags and their values."""
        valued = {f"--{f.name}" for f in c.flags + GLOBAL_FLAGS if f.type is not bool}
        n, skip = 0, False
        for tok in done:
            if skip:
                skip = False
                continue
            if tok.startswith("-"):
                skip = tok in valued
                continue
            n += 1
        if not c.args:
            return None, None
        a = c.args[min(n, len(c.args) - 1)] if (n < len(c.args) or c.args[-1].variadic) else None
        return (a.kind, a.choices) if a else (None, None)


# ====================================================================== dispatch
def _log_crash(argv: list[str]) -> str:
    try:
        ERROR_LOG.parent.mkdir(parents=True, exist_ok=True)
        with ERROR_LOG.open("a", encoding="utf-8") as f:
            f.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')}  {' '.join(argv[:1])} (args hidden)\n")
            f.write(traceback.format_exc() + "\n")
        return str(ERROR_LOG)
    except OSError:
        return ""


def dispatch(ctx: Ctx, argv: list[str], loader: Loader | None = None) -> int:
    """Run one command line. Exit-code style result: 0 ok · 1 failed · 2 usage error · 130 cancelled."""
    console = ctx.console
    hit = resolve(argv[0])
    if not hit:
        names = [n for n, c in COMMANDS.items() if not hidden_now(n, c)] + \
            [al for al, n in ALIASES.items() if not hidden_now(n, COMMANDS[n])]
        close = suggest(argv[0], names)
        hint = f" Did you mean: {', '.join(close)}?" if close else " Type ? for help."
        console.print(f"[red]Unknown command '{argv[0]}'.[/]{hint}")
        return 2
    name, base = hit
    why = disabled_reason(ctx.cfg, name)
    if why:
        fix = ("evil on" if why == REASON_EVIL_ONLY else "evil off" if why == REASON_NOT_IN_EVIL
               else "settings trading on" if "trading" in why else f"settings enable {name}")
        verb = "Switch with" if why in (REASON_EVIL_ONLY, REASON_NOT_IN_EVIL) else "Re-enable with"
        console.print(f"[yellow]✗ '{name}' is unavailable:[/] {why}. {verb} [bold]{fix}[/].")
        return 1
    c = active(base)
    try:
        rest, gl = split_flags(argv[1:], GLOBAL_FLAGS, strict=False)
    except UsageError as e:
        console.print(f"[red]✗[/] {e}")
        return 2
    if not c.spec and name != "export":
        if gl["json"] or gl["out"] or gl["limit"] is not None:
            console.print(f"[yellow]![/] '{name}' is a classic command: --json / --out / --limit don't apply to it "
                          f"(see help {name}).")
            return 2
        stray = next((t for t in rest if t.startswith("--") and len(t) > 2), None)
        if stray:
            upgraded = base.evil is not None and base.evil.spec and \
                any(stray.split("=")[0] == f"--{f.name}" for f in base.evil.flags)
            console.print(f"[yellow]![/] '{name}' doesn't take {stray}"
                          + (" in normal mode — the evil-mode version does: [bold]evil on[/]" if upgraded
                             else f" (see help {name})"))
            return 2
    ctx.opts, ctx.emitted = gl, False
    ctx.rbx.h.fresh = bool(gl["fresh"])
    code = 0
    try:
        if loader and not c.interactive and not gl["json"]:
            loader.set_title(c.loading or base.loading or f"Running {name}…")
            loader.start()
            try:
                invoke(ctx, base, rest)
            finally:
                loader.stop()
        else:
            invoke(ctx, base, rest)
        if (gl["json"] or gl["out"]) and c.spec and not ctx.emitted:
            console.print("[yellow]![/] this run produced no structured result (see the message above)")
            code = 1
    except (KeyboardInterrupt, EOFError):
        console.print("[grey50]cancelled[/]")
        code = 130
    except UsageError as e:
        console.print(f"[red]✗[/] {e}")
        code = 2
    except ApiError as e:
        console.print(f"[red]✗[/] {e}")
        code = 1
    except Exception as e:  # keep the REPL alive no matter what
        where = _log_crash(argv)
        console.print(f"[red]unexpected error:[/] {type(e).__name__}: {e}"
                      + (f"  [grey50](traceback → {where})[/]" if where else ""))
        code = 1
    finally:
        ctx.opts, ctx.rbx.h.fresh = {}, False
    return code


def _make_ctx(console) -> Ctx:
    cfg = Config()
    if cfg.evil and not theme.is_evil() and "--evil" not in sys.argv:
        theme.set_mode("evil")                 # theme read the same file at import; keep them in step
    http = Http(cfg)
    return Ctx(console=console, cfg=cfg, rbx=Roblox(http), rol=Rolimons(http))


def run_once(argv: list[str]) -> int:
    """One-shot CLI: `python main.py <command> [args] [--json]`. No banner, no spinner."""
    console = IndentConsole()
    ctx = _make_ctx(console)
    CONFIG_DIR.mkdir(exist_ok=True)
    resolved = resolve(argv[0])
    if resolved and not disabled_reason(ctx.cfg, resolved[0]) and active(resolved[1]).interactive \
            and not sys.stdin.isatty():
        console.print(f"[red]✗[/] '{argv[0]}' is interactive and needs a terminal")
        return 2
    # built only when a command actually asks: creating a PromptSession needs a real console
    ctx.ask_secret = lambda msg: PromptSession().prompt(msg, is_password=True)
    return dispatch(ctx, argv)


# ====================================================================== REPL
def run():
    console = IndentConsole()
    ctx = _make_ctx(console)
    cfg = ctx.cfg
    loader = Loader(console)
    ctx.step, ctx.stop_loader = loader.set, loader.stop
    console.before_output = loader.stop     # results never interleave with the animation

    CONFIG_DIR.mkdir(exist_ok=True)

    def toolbar():
        mode = cfg.autofill
        extra = ""
        if mode != "recent" and ctx.friendbook and ctx.friendbook.error:
            extra = " <ansired>· friend load failed, retrying</ansired>"
        evil_tag = " <accent>† evil</accent>" if theme.is_evil() else ""
        return HTML(
            rule() + "\n"
            f"{evil_tag} <accent>⏵⏵ autofill: {mode}</accent>"
            f" <dim>· cookie: {'on' if cfg.cookie else 'off'} · friends: {len(ctx.friend_names)}"
            f" · ? for help · tab to complete</dim>{extra}")

    def message():
        return HTML(rule() + "\n<prompt>❯ </prompt>")

    style = DynamicStyle(build_style)
    session: PromptSession = PromptSession(
        history=FileHistory(str(HISTORY_FILE)),
        auto_suggest=AutoSuggestFromHistory(),
        completer=ThreadedCompleter(RbxCompleter(ctx)),
        complete_while_typing=True,
        style=style,
        bottom_toolbar=toolbar,
        reserve_space_for_menu=0,   # keep the framed prompt tight; the menu floats over/above it
    )
    secret_session: PromptSession = PromptSession(style=style)  # separate: is_password is sticky per session
    ctx.ask_secret = lambda msg: secret_session.prompt(msg, is_password=True)

    # --- background loads (Rolimons items for autocomplete, API ping, your friends)
    ready = {"rol": None, "api": None}

    def preload():
        try:
            items = ctx.rol.items().values()
            names = []
            for i in items:
                names.append(i["name"])
                if i["acronym"]:
                    names.append(i["acronym"])
            ctx.item_names = sorted(set(names))
            ready["rol"] = (True, f"{len(ctx.item_names)} items")
        except Exception:
            ready["rol"] = (False, "unavailable")

    def ping():
        try:
            ctx.rbx.user(1)
            ready["api"] = (True, "online")
        except Exception:
            ready["api"] = (False, "unreachable")
    threading.Thread(target=preload, daemon=True).start()
    threading.Thread(target=ping, daemon=True).start()

    ctx.friendbook = FriendBook(ctx)
    ctx.on_autofill_change = lambda: ctx.friendbook.ensure(force=True)
    ctx.friendbook.ensure(force=True)

    def friends_check():
        if cfg.autofill == "recent":
            return True, "autofill: recent lookups"
        if not cfg.cookie:
            return False, "no cookie — run `cookie`"
        fb = ctx.friendbook
        if fb._busy or not fb._last_try:
            return None
        return (not fb.error), (f"{len(ctx.friend_names)} friends" if not fb.error else "retrying in background")

    # --- animated welcome
    console.print()
    header(console, ctx)
    boot(console, [("Roblox API", lambda: ready["api"]),
                   ("Rolimons data", lambda: ready["rol"]),
                   ("Friend autofill", friends_check)])
    tip_line(console)
    if cfg.always_active and sys.platform == "win32":
        for note in watcher.ensure_always_active():
            console.print(f"[grey50]Rbx Watch (always active): {note}[/]")
    if cfg.cookie_error:
        console.print(f"[yellow]![/] {cfg.cookie_error}\n")
    elif not cfg.cookie:
        console.print("[grey50]No cookie set — run [bold]cookie[/] only if you want your own friends list "
                      "(autofill, friends-in-server) or to launch as your account.[/]\n")

    while True:
        try:
            line = session.prompt(message, placeholder=HTML(f"<dim>{random.choice(placeholders())}</dim>")).strip()
        except KeyboardInterrupt:
            continue
        except EOFError:
            break
        line = line.lstrip("/")  # allow Claude-Code-style /help
        if not line:
            continue
        if line.lower() in ("exit", "quit", "q"):
            break
        try:
            argv = shlex.split(line)
        except ValueError as e:
            console.print(f"[red]{e}[/]")
            continue
        console.print(Text.assemble(("◆ ", f"bold {theme.ACCENT}"), (argv[0].lower(), "bold"),
                                    ((" " + " ".join(argv[1:])) if argv[1:] else "", "grey62")))
        console.indent = 2          # results sit under their ◆ line, like Claude Code
        try:
            dispatch(ctx, argv, loader)
        finally:
            console.indent = 0
        console.print()
    if watchlist.dashboard_alive():
        watchlist.request_stop()
        console.print("[grey50]watchlist dashboard closed[/]")
    if cfg.always_active:
        console.print("[grey50]Rbx Watch keeps running in the background (always active)[/]")
    console.print("[grey50]bye![/]")
