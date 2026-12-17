"""
Start at login, through SMAppService (macOS 13+).

This registers aloud.app itself as a login item: it appears under System
Settings → General → Login Items with its own name and icon, the user can
switch it off there, and launchd opens it through LaunchServices like a
double-click. The old mechanism, a hand-written LaunchAgent plist that ran a
shell script, showed up as an anonymous background item and broke whenever
the project folder moved.

SMAppService only works when the process is a real app bundle, which it is
when launched as aloud.app (see macos/launcher.c). Run from a terminal
(`python -m app.main`) there is no bundle; `available()` says so and the
menu disables the toggle rather than pretending.
"""

import subprocess
from pathlib import Path

from Foundation import NSBundle

_OLD_AGENT = Path.home() / "Library/LaunchAgents/com.helzeiah.aloud.plist"

# SMAppServiceStatus
_NOT_REGISTERED, _ENABLED, _REQUIRES_APPROVAL, _NOT_FOUND = 0, 1, 2, 3


def _service():
    from ServiceManagement import SMAppService
    return SMAppService.mainAppService()


def available() -> bool:
    """True when running as aloud.app (not from a terminal)."""
    return NSBundle.mainBundle().bundleIdentifier() == "com.helzeiah.aloud"


def is_enabled() -> bool:
    if not available():
        return False
    try:
        return _service().status() in (_ENABLED, _REQUIRES_APPROVAL)
    except Exception:
        return False


def needs_approval() -> bool:
    try:
        return available() and _service().status() == _REQUIRES_APPROVAL
    except Exception:
        return False


def set_enabled(enabled: bool) -> bool:
    """Register or unregister; returns the resulting state."""
    if not available():
        return False
    svc = _service()
    try:
        if enabled:
            ok, err = svc.registerAndReturnError_(None)
        else:
            ok, err = svc.unregisterAndReturnError_(None)
        if not ok:
            print(f"login item: {'register' if enabled else 'unregister'} failed: {err}",
                  flush=True)
    except Exception as e:
        print(f"login item: {e}", flush=True)
    return is_enabled()


def open_settings():
    """System Settings → Login Items, where a pending approval is granted."""
    try:
        from ServiceManagement import SMAppService
        SMAppService.openSystemSettingsLoginItems()
    except Exception:
        subprocess.run(["open", "x-apple.systempreferences:com.apple.LoginItems-Settings.extension"],
                       check=False)


def migrate(config) -> None:
    """Once per install: retire the old LaunchAgent and register the app.

    Opening at login is the default — aloud is only useful if it's already
    in the menu bar when you select something. The `login_migrated` flag
    means a user who later turns it off stays off.
    """
    if not available() or config.get("login_migrated"):
        return
    if _OLD_AGENT.exists():
        subprocess.run(["launchctl", "unload", str(_OLD_AGENT)], check=False,
                       capture_output=True)
        _OLD_AGENT.unlink(missing_ok=True)
    set_enabled(True)
    config.set("login_migrated", True)
