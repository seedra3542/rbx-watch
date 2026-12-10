"""Interactive REPL: prompt_toolkit input with autocomplete + rich output."""
from __future__ import annotations

import random
import shlex
import sys
import threading

from prompt_toolkit import PromptSession
from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
from prompt_toolkit.completion import Completer, Completion, ThreadedCompleter
from prompt_toolkit.formatted_text import HTML
from prompt_toolkit.history import FileHistory
from prompt_toolkit.styles import Style
from rich.console import Console
from rich.panel import Panel
from rich.text import Text

from .api import ApiError, Http, Roblox, Rolimons
from .commands import AUTOFILL_MODES, COMMANDS, Ctx, disabled_reason
from .config import HISTORY_FILE, Config, CONFIG_DIR
from .friendbook import FriendBook
from .theme import ACCENT
from . import watcher, watchlist
from .ui import IndentConsole, Loader, boot, header, rule, tip_line, PLACEHOLDERS
from . import tools, scouting  # noqa: F401  (register extra commands)

STYLE = Style.from_dict({
    "prompt": f"{ACCENT} bold",
    "bottom-toolbar": "noreverse",
    "bottom-toolbar.text": "noreverse",
    "rule": "#3a3a3a",
    "accent": f"{ACCENT} bold",
    "dim": "#8a8a8a",
    "completion-menu.completion": "bg:#262626 #d0d0d0",
    "completion-menu.completion.current": f"bg:{ACCENT} #ffffff",
    "completion-menu.meta.completion": "bg:#262626 #808080",
    "completion-menu.meta.completion.current": f"bg:{ACCENT} #dfe6ff",
})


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

    def get_completions(self, document, complete_event):
        try:
            yield from self._complete(document)
        except Exception:
            return  # autofill must never raise; the next keystroke simply tries again

    def _complete(self, document):
        text = document.text_before_cursor
        parts = text.split()
        typing_new = text.endswith(" ")

        # First word → commands (with descriptions shown as meta)
        if len(parts) == 0 or (len(parts) == 1 and not typing_new):
            prefix = parts[0].lower() if parts else ""
            for name, c in COMMANDS.items():
                if name.startswith(prefix) and not disabled_reason(self.ctx.cfg, name):
                    yield Completion(name, start_position=-len(prefix), display_meta=c.desc)
            return

        cmd = COMMANDS.get(parts[0].lower())
        if not cmd:
            return
        word = "" if typing_new else parts[-1]
        kind = cmd.arg
        if cmd.completer:                     # command-specific argument completion
            done = parts[1:] if typing_new else parts[1:-1]
            opts = cmd.completer(self.ctx, done, len(done))
            if opts == "user":
                yield from self._users(word)
            elif opts:
                w = word.lower()
                for text_, meta in opts:
                    if text_.lower().startswith(w):
                        yield Completion(text_, start_position=-len(word), display_meta=meta)
            return
        if kind == "user":
            yield from self._users(word)
            return
        elif kind == "item":
            pool, meta = self.ctx.item_names, "limited"
        else:
            return
        w = word.lower()
        n = 0
        for cand in pool:
            if cand.lower().startswith(w) or (kind == "item" and len(w) >= 2 and w in cand.lower()):
                yield Completion(cand if " " not in cand else f'{cand}', start_position=-len(word),
                                 display_meta=meta)
                n += 1
                if n >= 12:
                    break


LOADING = {
    "user": "Pulling profile…", "scout": "Scouting…", "compare": "Comparing players…",
    "friends": "Reading friend list…", "server": "Checking who's in their server…",
    "inventory": "Counting limiteds…", "groups": "Reading groups…", "group": "Reading group…",
    "deals": "Scanning the market…", "item": "Checking Rolimons…", "game": "Fetching game stats…",
    "servers": "Listing servers…", "activity": "Piecing together activity…", "avatar": "Rendering avatar…",
    "bestserver": "Scanning servers…", "connections": "Mapping connections…", "search": "Searching…",
    "export": "Building export…", "follows": "Reading follow list…", "staff": "Reading leadership…",
}


def run():
    console = IndentConsole()
    cfg = Config()
    http = Http(cfg)
    ctx = Ctx(console=console, cfg=cfg, rbx=Roblox(http), rol=Rolimons(http))
    loader = Loader(console)
    ctx.step, ctx.stop_loader = loader.set, loader.stop
    console.before_output = loader.stop     # results never interleave with the animation

    CONFIG_DIR.mkdir(exist_ok=True)

    def toolbar():
        mode = cfg.autofill
        extra = ""
        if mode != "recent" and ctx.friendbook and ctx.friendbook.error:
            extra = " <ansired>· friend load failed, retrying</ansired>"
        return HTML(
            rule() + "\n"
            f" <accent>⏵⏵ autofill: {mode}</accent>"
            f" <dim>· cookie: {'on' if cfg.cookie else 'off'} · friends: {len(ctx.friend_names)}"
            f" · ? for help · tab to complete</dim>{extra}")

    def message():
        return HTML(rule() + "\n<prompt>❯ </prompt>")

    session: PromptSession = PromptSession(
        history=FileHistory(str(HISTORY_FILE)),
        auto_suggest=AutoSuggestFromHistory(),
        completer=ThreadedCompleter(RbxCompleter(ctx)),
        complete_while_typing=True,
        style=STYLE,
        bottom_toolbar=toolbar,
        reserve_space_for_menu=0,   # keep the framed prompt tight; the menu floats over/above it
    )
    secret_session: PromptSession = PromptSession(style=STYLE)  # separate: is_password is sticky per session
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
        except Exception as e:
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
        console.print("[yellow]![/] No cookie yet — run [bold]cookie[/] to unlock friends, presence and "
                      "the friends-in-server check.\n")

    while True:
        try:
            line = session.prompt(message, placeholder=HTML(f"<dim>{random.choice(PLACEHOLDERS)}</dim>")).strip()
        except KeyboardInterrupt:
            continue
        except EOFError:
            break
        line = line.lstrip("/")  # allow Claude-Code-style /help
        if line == "?":
            line = "help"
        if not line:
            continue
        if line.lower() in ("exit", "quit", "q"):
            break
        try:
            argv = shlex.split(line)
        except ValueError as e:
            console.print(f"[red]{e}[/]")
            continue
        name = argv[0].lower()
        cmd = COMMANDS.get(name)
        if not cmd:
            close = [n for n in COMMANDS if n.startswith(name[:2])]
            hint = f" Did you mean: {', '.join(close)}?" if close else " Type ? for help."
            console.print(f"[red]Unknown command '{argv[0]}'.[/]{hint}")
            continue
        console.print(Text.assemble(("◆ ", f"bold {ACCENT}"), (name, "bold"),
                                    ((" " + " ".join(argv[1:])) if argv[1:] else "", "grey62")))
        why = disabled_reason(cfg, name)
        if why:
            console.indent = 2
            console.print(f"[yellow]✗ '{name}' is unavailable:[/] {why}. "
                          f"Re-enable with [bold]{'settings trading on' if 'trading' in why else f'settings enable {name}'}[/].")
            console.indent = 0
            console.print()
            continue
        console.indent = 2          # results sit under their ◆ line, like Claude Code
        try:
            if cmd.interactive:   # prompts / live views: no spinner
                cmd.fn(ctx, argv[1:])
            else:
                loader.set_title(LOADING.get(name, f"Running {name}…"))
                loader.start()
                try:
                    cmd.fn(ctx, argv[1:])
                finally:
                    loader.stop()
        except (KeyboardInterrupt, EOFError):
            console.print("[grey50]cancelled[/]")
        except ApiError as e:
            console.print(f"[red]✗[/] {e}")
        except Exception as e:  # keep the REPL alive no matter what
            console.print(f"[red]unexpected error:[/] {type(e).__name__}: {e}")
        finally:
            console.indent = 0
        console.print()
    if watchlist.dashboard_alive():
        watchlist.request_stop()
        console.print("[grey50]watchlist dashboard closed[/]")
    if cfg.always_active:
        console.print("[grey50]Rbx Watch keeps running in the background (always active)[/]")
    console.print("[grey50]bye![/]")
