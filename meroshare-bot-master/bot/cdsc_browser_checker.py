"""Browser discovery utilities and CDSC result portal helpers for Meroshare AutoPilot."""

from __future__ import annotations

import logging
import os
import socket
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)


def find_free_port() -> int:
    """Find an available TCP port for local Chromium remote debugging."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("", 0))
        return int(s.getsockname()[1])


def find_browser_executable() -> Optional[str]:
    """Locate bundled Playwright Chromium, Google Chrome, or Microsoft Edge."""
    playwright_browsers = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if playwright_browsers:
        pw_path = Path(playwright_browsers)
        for chrome_cand in pw_path.glob("chromium-*/chrome-win64/chrome.exe"):
            if chrome_cand.exists():
                return str(chrome_cand)

    root_portable = Path(__file__).resolve().parent.parent.parent / "python_portable" / "playwright_browsers"
    if root_portable.exists():
        for chrome_cand in root_portable.glob("chromium-*/chrome-win64/chrome.exe"):
            if chrome_cand.exists():
                return str(chrome_cand)

    candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        "/usr/bin/google-chrome",
        "/usr/bin/chromium-browser",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    ]
    for p in candidates:
        if Path(p).exists():
            return p
    return None


class CDSCBrowserChecker:
    """
    Compatibility wrapper for iporesult.cdsc.com.np checks.

    Note: https://iporesult.cdsc.com.np/ enforces F5 BIG-IP Bot Defense (which rejects
    automated CDP/Playwright browsers with 'Request Rejected') and per-BOID CAPTCHA.
    Automated verification should use Meroshare Direct Portal; immediate result-day
    lookups should be opened in the user's standard browser via the BOID Assistant.
    """

    def __init__(self, timeout: int = 15):
        self.timeout = timeout

    def fetch_company_list(self) -> List[Dict[str, Any]]:
        """Automated CDP fetching is blocked by CDSC F5 Bot Defense; return empty list."""
        return []

    def check_accounts_batch(
        self,
        company_name: str,
        accounts: List[Dict[str, Any]],
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
    ) -> List[Dict[str, Any]]:
        """Return clear guidance without launching a blocked CDP Chrome window."""
        del company_name, progress_callback
        results: List[Dict[str, Any]] = []
        for acc in accounts:
            results.append({
                "boid": acc.get("boid", ""),
                "allotted": False,
                "kitta": 0,
                "status": "MANUAL_REQUIRED",
                "message": (
                    "iporesult.cdsc.com.np enforces F5 Bot Defense and CAPTCHA on automated browsers. "
                    "Use Meroshare Direct Portal for automated checks or open iporesult.cdsc.com.np in your browser."
                ),
            })
        return results
