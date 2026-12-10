import sys

# Make sure box-drawing / block characters survive on legacy Windows consoles.
for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

if __name__ == "__main__":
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
    else:
        from rbxhelper.shell import run
        run()
