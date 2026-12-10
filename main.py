import sys

# Make sure box-drawing / block characters survive on legacy Windows consoles.
for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

if __name__ == "__main__":
    if "--watcher" in sys.argv:                 # hidden background engine (always-active mode)
        from rbxhelper.watcher import run_background
        run_background()
    elif "--dashboard" in sys.argv:
        from rbxhelper.dashboard import run_dashboard
        run_dashboard()
    else:
        from rbxhelper.shell import run
        run()
