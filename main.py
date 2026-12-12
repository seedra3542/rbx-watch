import sys

# Make sure box-drawing / block characters survive on legacy Windows consoles.
for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

if __name__ == "__main__":
    cli = [a for a in sys.argv[1:] if a != "--evil"]   # --evil only picks the theme (rbxhelper/theme.py)
    if "--watcher" in sys.argv:                 # hidden background engine (always-active mode)
        if getattr(sys, "frozen", False) and sys.platform == "win32":
            # The packaged exe is a console app: at login Windows gives it a window. Drop it at once.
            import ctypes, os
            ctypes.windll.kernel32.FreeConsole()
            sys.stdout = sys.stderr = open(os.devnull, "w")
        from rbxhelper.watcher import run_background
        run_background()
    elif "--dashboard" in sys.argv:
        from rbxhelper.dashboard import run_dashboard
        run_dashboard()
    elif cli and not cli[0].startswith("-"):
        # one-shot CLI: python main.py <command> [args] [--json] [--evil]
        from rbxhelper.shell import run_once
        sys.exit(run_once(cli))
    else:
        from rbxhelper.shell import run
        run()
