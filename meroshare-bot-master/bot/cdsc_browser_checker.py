"""Browser-assisted CDSC Allotment Verifier using Playwright CDP & ddddocr neural solver."""

from __future__ import annotations

import base64
import logging
import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)


def find_free_port() -> int:
    """Find an available TCP port for Chrome remote debugging."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("", 0))
        return int(s.getsockname()[1])


def find_browser_executable() -> Optional[str]:
    """Locate Google Chrome, bundled Playwright Chromium, or Microsoft Edge."""
    # Check bundled Playwright Chromium if configured
    playwright_browsers = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if playwright_browsers:
        pw_path = Path(playwright_browsers)
        for chrome_cand in pw_path.glob("chromium-*/chrome-win64/chrome.exe"):
            if chrome_cand.exists():
                return str(chrome_cand)

    # Check relative to python_portable if in portable mode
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
    Automated CDSC Allotment Checker that bypasses F5 BIG-IP WAF by running
    through an authentic Windows browser with neural CAPTCHA solving.
    """

    def __init__(self, timeout: int = 15):
        self.timeout = timeout
        self._ocr = None

    def _get_ocr(self) -> Any:
        if self._ocr is None:
            try:
                import ddddocr  # type: ignore[import-untyped]
                self._ocr = ddddocr.DdddOcr(show_ad=False)
            except Exception as e:
                logger.warning("Could not initialize ddddocr: %s", e)
        return self._ocr

    def fetch_company_list(self) -> List[Dict[str, Any]]:
        """Fetch live published IPO company list directly from https://iporesult.cdsc.com.np/ via browser."""
        browser_exe = find_browser_executable()
        if not browser_exe:
            return []
        try:
            from playwright.sync_api import sync_playwright

            from bot.api_client import MeroshareAPIClient
        except ImportError:
            return []

        port = find_free_port()
        temp_dir = tempfile.mkdtemp(prefix="cdsc_list_")
        proc = subprocess.Popen(
            [
                browser_exe,
                f"--remote-debugging-port={port}",
                f"--user-data-dir={temp_dir}",
                "--no-first-run",
                "--no-default-browser-check",
                "https://iporesult.cdsc.com.np/",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        time.sleep(2.5)
        try:
            MeroshareAPIClient.ensure_windows_proactor_policy()
            with sync_playwright() as p:
                browser = p.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
                context = browser.contexts[0]
                page = context.pages[0] if context.pages else context.new_page()
                page.wait_for_load_state("domcontentloaded", timeout=15000)
                time.sleep(1.0)
                data = page.evaluate("""async () => {
                    const r = await fetch('https://iporesult.cdsc.com.np/result/companyShares/fileUploaded');
                    if (!r.ok) return null;
                    return await r.json();
                }""")
                browser.close()
                if isinstance(data, dict):
                    body = data.get("body", {})
                    if isinstance(body, dict) and isinstance(body.get("companyShareList"), list):
                        return body["companyShareList"]
                    if isinstance(body, list):
                        return body
        except Exception as exc:
            logger.warning("Could not fetch live iporesult.cdsc.com.np company list: %s", exc)
        finally:
            try:
                proc.terminate()
                proc.kill()
            except Exception:
                pass
            shutil.rmtree(temp_dir, ignore_errors=True)
        return []

    def check_accounts_batch(
        self,
        company_name: str,
        accounts: List[Dict[str, Any]],
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
    ) -> List[Dict[str, Any]]:
        """
        Verify allotment outcomes for a list of accounts on iporesult.cdsc.com.np.
        Returns list of result dictionaries.
        """
        results: List[Dict[str, Any]] = []
        browser_exe = find_browser_executable()
        if not browser_exe:
            for acc in accounts:
                results.append({
                    "boid": acc.get("boid", ""),
                    "allotted": False,
                    "kitta": 0,
                    "status": "FAILED",
                    "message": "Chrome or Edge browser executable not found on system.",
                })
            return results

        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            for acc in accounts:
                results.append({
                    "boid": acc.get("boid", ""),
                    "allotted": False,
                    "kitta": 0,
                    "status": "FAILED",
                    "message": "Playwright is not installed in the environment.",
                })
            return results

        port = find_free_port()
        temp_dir = tempfile.mkdtemp(prefix="cdsc_run_")

        cmd = [
            browser_exe,
            f"--remote-debugging-port={port}",
            f"--user-data-dir={temp_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "https://iporesult.cdsc.com.np/",
        ]

        proc = subprocess.Popen(cmd)
        time.sleep(2.5)

        ocr = self._get_ocr()

        try:
            from bot.api_client import MeroshareAPIClient

            MeroshareAPIClient.ensure_windows_proactor_policy()
            with sync_playwright() as p:
                browser = p.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
                context = browser.contexts[0]
                page = context.pages[0] if context.pages else context.new_page()

                # Check for WAF block before waiting on #companyShare
                body_preview = (page.content() or "")[:1500].lower()
                if "request rejected" in body_preview or "requested url was rejected" in body_preview:
                    raise RuntimeError(
                        "iporesult.cdsc.com.np blocked this browser with F5 WAF ('Request Rejected'). "
                        "Switch to Meroshare Direct Portal for verified results."
                    )

                # Wait for main page to be interactive
                page.wait_for_selector("#companyShare", timeout=15000)

                # Select company
                page.click("#companyShare")
                time.sleep(0.4)

                # Search and select company in ng-select input with typing support
                full_target = re.sub(r"[^\w\s]", "", company_name.lower()).strip()
                clean_target = re.sub(r"\(.*?\)", "", company_name.lower())
                clean_target = re.sub(r"[^\w\s]", "", clean_target).strip()
                found_option = False

                # Type company name into ng-select search input if present
                search_input = page.locator("#companyShare input[type='text'], .ng-select-container input[type='text']")
                if search_input.count() > 0:
                    try:
                        search_input.first.fill(clean_target[:15])
                        time.sleep(0.4)
                    except Exception:
                        pass

                # Read all filtered options (prefer exact full-name match first so General Public != Foreign Employment)
                options = page.locator(".ng-dropdown-panel .ng-option").all()
                option_texts: List[str] = []
                for opt in options:
                    opt_text = opt.inner_text().strip()
                    option_texts.append(opt_text)
                    full_opt = re.sub(r"[^\w\s]", "", opt_text.lower()).strip()
                    if full_target and full_opt and (full_target == full_opt or full_target in full_opt):
                        opt.click()
                        found_option = True
                        break

                if not found_option:
                    # Prefer General Public option when target did not specify a reserved group
                    prefer_gp = not any(k in full_target for k in ("foreign", "migrant", "local", "affected", "employee"))
                    for opt in options:
                        opt_text = opt.inner_text().strip()
                        clean_opt = re.sub(r"\(.*?\)", "", opt_text.lower())
                        clean_opt = re.sub(r"[^\w\s]", "", clean_opt).strip()
                        if clean_target and clean_opt and (clean_target in clean_opt or clean_opt in clean_target):
                            if prefer_gp and any(k in opt_text.lower() for k in ("foreign", "migrant", "local", "affected")):
                                continue
                            opt.click()
                            found_option = True
                            break

                if not found_option:
                    # Match meaningful company tokens (never silently pick unrelated company)
                    stopwords = {"limited", "ltd", "company", "hydropower", "energy", "bank", "development"}
                    words = [w for w in clean_target.split() if len(w) > 3 and w not in stopwords]
                    for opt in options:
                        opt_text = opt.inner_text().strip()
                        if words and all(w in opt_text.lower() for w in words):
                            opt.click()
                            found_option = True
                            break

                if not found_option:
                    avail = ", ".join(option_texts[:5]) or "None"
                    raise RuntimeError(
                        f"Company '{company_name}' not found on iporesult.cdsc.com.np (result may not be published yet). "
                        f"Top listed: {avail}"
                    )

                time.sleep(0.3)

                total = len(accounts)
                for idx, acc in enumerate(accounts):
                    cap = str(acc.get("capital_id") or acc.get("capitalid") or acc.get("CapitalID") or "").strip()
                    usr = str(acc.get("username") or acc.get("Username") or "").strip()
                    raw_boid = acc.get("boid") or (f"{cap}{usr}" if cap and usr else "")
                    clean_boid = re.sub(r"\D", "", str(raw_boid).strip())
                    if len(clean_boid) < 16 and cap and usr:
                        clean_boid = f"{cap}{usr.zfill(8)}"

                    applicant_name = acc.get("name", f"Account #{idx+1}")
                    if progress_callback:
                        progress_callback(idx + 1, total, f"Checking [{idx+1}/{total}]: {applicant_name} ({clean_boid})")

                    if len(clean_boid) != 16:
                        results.append({
                            "boid": clean_boid,
                            "allotted": False,
                            "kitta": 0,
                            "status": "INVALID_BOID",
                            "message": f"Invalid BOID length ({len(clean_boid)} digits, expected 16)",
                        })
                        continue

                    # Fill BOID
                    page.fill("#boid", clean_boid)

                    # Solve Captcha with retry (up to 3 attempts), capturing the exact network response
                    # to avoid reading stale DOM alerts from the previous BOID.
                    from bot.ipo_result_checker import parse_cdsc_result_message

                    checked = False
                    for _attempt in range(3):
                        captcha_img = page.wait_for_selector("img[src^='data:image/png']", timeout=5000)
                        src = captcha_img.get_attribute("src") or "" if captcha_img else ""
                        if "," in src and ocr:
                            b64 = src.split(",")[1]
                            code = ocr.classification(base64.b64decode(b64))
                            page.fill("#userCaptcha", code)
                            time.sleep(0.2)

                        resp_json: Optional[Dict[str, Any]] = None
                        try:
                            with page.expect_response(lambda r: "/result/check" in r.url, timeout=10000) as resp_info:
                                page.click("button[type='submit']")
                            api_resp = resp_info.value
                            if api_resp.status == 200:
                                parsed = api_resp.json()
                                if isinstance(parsed, dict):
                                    resp_json = parsed
                        except Exception:
                            time.sleep(1.0)

                        if resp_json is not None:
                            api_msg = str(resp_json.get("message", "")).strip()
                            api_success = bool(resp_json.get("success", False))
                            if "invalid captcha" in api_msg.lower() or "captcha" in api_msg.lower():
                                try:
                                    page.click("button.btn i.fa-sync, button.btn i.fa-redo, button.btn:has-text('Refresh')")
                                    time.sleep(0.5)
                                except Exception:
                                    pass
                                continue

                            allotted, kitta, status = parse_cdsc_result_message(api_msg, success_flag=api_success)
                            results.append({
                                "boid": clean_boid,
                                "allotted": allotted,
                                "kitta": kitta,
                                "status": status,
                                "message": api_msg or ("Allotted" if allotted else "Not Allotted"),
                            })
                            checked = True
                            break

                        # Fallback DOM read only if network JSON was not intercepted
                        alerts = page.evaluate("""() => {
                            const els = document.querySelectorAll('.alert, p.text-success, p.text-danger, .result');
                            return Array.from(els).map(e => (e.innerText || '').trim()).filter(Boolean);
                        }""")
                        alert_str = " ".join(alerts)
                        if "invalid captcha" in alert_str.lower() or "captcha not matched" in alert_str.lower():
                            try:
                                page.click("button.btn i.fa-sync, button.btn i.fa-redo, button.btn:has-text('Refresh')")
                                time.sleep(0.5)
                            except Exception:
                                pass
                            continue

                        if not alert_str:
                            continue

                        allotted, kitta, status = parse_cdsc_result_message(alert_str, success_flag=False)
                        results.append({
                            "boid": clean_boid,
                            "allotted": allotted,
                            "kitta": kitta,
                            "status": status,
                            "message": alert_str,
                        })
                        checked = True
                        break

                    if not checked:
                        results.append({
                            "boid": clean_boid,
                            "allotted": False,
                            "kitta": 0,
                            "status": "FAILED",
                            "message": "Captcha validation retry exhausted.",
                        })

                    time.sleep(0.3)

        except Exception as exc:
            logger.error("CDSC browser verification error: %s", exc)
            for acc in accounts[len(results):]:
                results.append({
                    "boid": acc.get("boid", ""),
                    "allotted": False,
                    "kitta": 0,
                    "status": "FAILED",
                    "message": f"Browser verification error: {exc}",
                })
        finally:
            try:
                proc.terminate()
                proc.kill()
            except Exception:
                pass
            shutil.rmtree(temp_dir, ignore_errors=True)

        return results
