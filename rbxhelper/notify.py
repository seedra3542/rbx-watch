"""Windows desktop (toast) notifications via built-in PowerShell — no extra packages needed."""
from __future__ import annotations

import base64
import html
import subprocess
import sys

# Windows PowerShell's own AppUserModelID: toasts from it are allowed without registering an app.
_APP_ID = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"


def toast(title: str, body: str) -> bool:
    """Show a bottom-right Windows notification. Returns False if it couldn't be launched."""
    if sys.platform != "win32":
        return False
    t = html.escape(title[:80], quote=True).replace("'", "''")
    b = html.escape(body[:200], quote=True).replace("'", "''")
    script = (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null;"
        "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null;"
        "$x = New-Object Windows.Data.Xml.Dom.XmlDocument;"
        f"$x.LoadXml('<toast><visual><binding template=\"ToastGeneric\"><text>{t}</text><text>{b}</text></binding></visual></toast>');"
        f"$n = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{_APP_ID}');"
        "$n.Show([Windows.UI.Notifications.ToastNotification]::new($x));"
    )
    encoded = base64.b64encode(script.encode("utf-16-le")).decode()
    try:
        subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
                          "-EncodedCommand", encoded],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return True
    except OSError:
        return False
