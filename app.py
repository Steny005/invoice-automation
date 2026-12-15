"""Desktop launcher for DO-to-Invoice Automation.

Starts the FastAPI + SQLite backend locally and opens a dedicated native
Edge/Chrome Desktop App window (no browser tabs/address bar).
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

import uvicorn


def _find_app_browser() -> str | None:
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    for c in candidates:
        if Path(c).exists():
            return c
    return shutil.which("msedge") or shutil.which("chrome")


def _wait_for_server(url: str, timeout_s: float = 10.0) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{url}/api/health", timeout=1.0) as r:
                if r.status == 200:
                    return True
        except Exception:
            time.sleep(0.2)
    return False


def _launch_desktop_window(url: str) -> None:
    if not _wait_for_server(url):
        return
    browser = _find_app_browser()
    if browser:
        profile_dir = Path(__file__).resolve().parent / "data" / "desktop_profile"
        profile_dir.mkdir(parents=True, exist_ok=True)
        subprocess.Popen(
            [
                browser,
                f"--app={url}",
                f"--user-data-dir={profile_dir}",
                "--window-size=1420,900",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    else:
        webbrowser.open(url)


def main() -> None:
    parser = argparse.ArgumentParser(description="DO-to-Invoice Desktop App")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=int(os.getenv("APP_PORT", "8765")))
    parser.add_argument("--no-window", action="store_true", help="Run API server only without opening desktop window")
    args = parser.parse_args()

    url = f"http://{args.host}:{args.port}"
    if not args.no_window:
        threading.Thread(target=_launch_desktop_window, args=(url,), daemon=True).start()

    print(f"DO-to-Invoice Desktop running at {url}")
    uvicorn.run("backend.main:app", host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
