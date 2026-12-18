"""High-speed, resilient REST API client for Meroshare CDSC Nepal."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import queue
import random
import re
import shutil
import sys
import tempfile
import threading
import time
from typing import Any, Dict, Iterator, List, Optional, Tuple

import requests

try:
    from curl_cffi import requests as c_requests
    HAS_CURL_CFFI = True
except ImportError:
    HAS_CURL_CFFI = False

from bot.cooldown_manager import CooldownManager
from bot.models import MeroshareNetworkError

logger = logging.getLogger("MeroshareAPIClient")
BASE_URL = "https://webbackend.cdsc.com.np/api"


class MeroshareAPIClient:
    """High-speed, retry-resilient REST API client for Meroshare CDSC Nepal."""

    def __init__(self, timeout: int = 15, max_retries: int = 3, retry_backoff: float = 0.5):
        self.timeout = timeout
        self.max_retries = max_retries
        self.retry_backoff = retry_backoff
        self._capitals_cache: Optional[List[Dict[str, Any]]] = None
        self.session: Any = None
        self._local = threading.local()
        self._init_session()

    @staticmethod
    def is_waf_rejected(status_code: int, text: str, content_type: str = "") -> bool:
        """Detect F5 BIG-IP ASM WAF rejection or non-JSON HTML challenge responses."""
        if status_code in (403, 429):
            return True
        lower = (text or "").lower()
        if any(
            marker in lower
            for marker in (
                "request rejected",
                "the requested url was rejected",
                "please consult with your administrator",
                "bobcmn",
                "tspd",
            )
        ):
            return True
        stripped = (text or "").lstrip()
        if "text/html" in (content_type or "").lower() and stripped and not stripped.startswith(("{", "[")):
            return True
        if stripped.startswith("<") and not stripped.startswith(("{", "[")):
            return True
        return False

    @staticmethod
    def ensure_windows_proactor_policy() -> None:
        """Ensure WindowsProactorEventLoopPolicy so asyncio subprocesses (Playwright) never raise NotImplementedError."""
        if sys.platform == "win32":
            try:
                if not isinstance(asyncio.get_event_loop_policy(), asyncio.WindowsProactorEventLoopPolicy):
                    asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
            except Exception:
                pass

    @classmethod
    def _start_sync_playwright(cls) -> Any:
        """Start Playwright sync manager with Windows Proactor policy guaranteed."""
        os.environ.setdefault("NODE_NO_WARNINGS", "1")
        cls.ensure_windows_proactor_policy()
        from playwright.sync_api import sync_playwright

        return sync_playwright().start()

    @staticmethod
    def _launch_headless_playwright_browser(playwright_inst: Any) -> Any:
        """Launch Chromium via Playwright, falling back to discovered Chrome/Edge/bundled executable."""
        launch_args = ["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"]
        try:
            return playwright_inst.chromium.launch(headless=True, args=launch_args)
        except Exception:
            from bot.cdsc_browser_checker import find_browser_executable

            exe = find_browser_executable()
            if exe:
                return playwright_inst.chromium.launch(executable_path=exe, headless=True, args=launch_args)
            raise

    @contextlib.contextmanager
    def browser_session(self) -> Iterator[None]:
        """
        Scope a lazy, dedicated-thread Playwright browser page on https://meroshare.cdsc.com.np/
        for the current batch so F5 WAF-protected endpoints share one browser session cleanly
        and never conflict with Streamlit/Uvicorn asyncio event loops.
        """
        prev_state = getattr(self._local, "session_state", None)
        state: Dict[str, Any] = {"active": True, "worker": None}
        self._local.session_state = state
        try:
            yield
        finally:
            self._close_thread_browser_state(state)
            self._local.session_state = prev_state

    @staticmethod
    def _close_thread_browser_state(state: Optional[Dict[str, Any]]) -> None:
        if not state:
            return
        worker = state.get("worker")
        if worker is not None:
            try:
                worker.close()
            except Exception:
                pass
            state["worker"] = None

    def _start_browser_worker(self) -> Any:
        """Spawn a clean OS thread (no active asyncio loop) owning a single Playwright Chromium page."""
        client_ref = self

        class _PlaywrightBrowserWorker:
            def __init__(self) -> None:
                self._req_q: "queue.Queue[Optional[Tuple[str, str, Optional[str], Optional[Dict[str, Any]], queue.Queue[Tuple[bool, Any]]]]]" = queue.Queue()
                self._thread = threading.Thread(target=self._run, name="meroshare-pw-worker", daemon=True)
                self._thread.start()

            def _run(self) -> None:
                pw = None
                browser = None
                page = None
                fetch_script = """async ([method, url, token, bodyStr]) => {
                    const headers = { 'Accept': 'application/json, text/plain, */*' };
                    if (token) headers['Authorization'] = token;
                    const opts = { method: method, headers: headers };
                    if (bodyStr !== null) {
                        headers['Content-Type'] = 'application/json';
                        opts.body = bodyStr;
                    }
                    const res = await fetch(url, opts);
                    const text = await res.text();
                    return { status: res.status, text: text };
                }"""
                try:
                    while True:
                        item = self._req_q.get()
                        if item is None:
                            break
                        method, url, token, json_payload, resp_q = item
                        try:
                            if page is None or page.is_closed():
                                pw = client_ref._start_sync_playwright()
                                browser = client_ref._launch_headless_playwright_browser(pw)
                                page = browser.new_page()
                                page.goto("https://meroshare.cdsc.com.np/#/login", wait_until="domcontentloaded", timeout=30000)

                            body_str = json.dumps(json_payload) if json_payload is not None else None
                            res = page.evaluate(fetch_script, [method.upper(), url, token, body_str])
                            status_code, resp_text = int(res.get("status", 0)), str(res.get("text", ""))
                            if client_ref.is_waf_rejected(status_code, resp_text):
                                try:
                                    page.wait_for_load_state("networkidle", timeout=4000)
                                    res = page.evaluate(fetch_script, [method.upper(), url, token, body_str])
                                    status_code, resp_text = int(res.get("status", 0)), str(res.get("text", ""))
                                except Exception:
                                    pass
                            resp_q.put((True, (status_code, resp_text)))
                        except Exception as exc:
                            resp_q.put((False, exc))
                finally:
                    for obj, m in ((page, "close"), (browser, "close"), (pw, "stop")):
                        if obj is not None:
                            try:
                                getattr(obj, m)()
                            except Exception:
                                pass

            def fetch(
                self,
                method: str,
                url: str,
                token: Optional[str] = None,
                json_payload: Optional[Dict[str, Any]] = None,
            ) -> Tuple[int, str]:
                resp_q: "queue.Queue[Tuple[bool, Any]]" = queue.Queue(maxsize=1)
                self._req_q.put((method, url, token, json_payload, resp_q))
                ok, result = resp_q.get(timeout=90)
                if ok:
                    return result  # type: ignore[no-any-return]
                raise result

            def close(self) -> None:
                self._req_q.put(None)
                self._thread.join(timeout=10)

        return _PlaywrightBrowserWorker()

    def _browser_fetch(
        self,
        method: str,
        url: str,
        token: Optional[str] = None,
        json_payload: Optional[Dict[str, Any]] = None,
    ) -> Tuple[int, str]:
        """Execute HTTP fetch inside genuine Chromium origin on a clean worker thread (asyncio-safe)."""
        state = getattr(self._local, "session_state", None)
        if state and state.get("active"):
            worker = state.get("worker")
            if worker is None:
                worker = self._start_browser_worker()
                state["worker"] = worker
            return worker.fetch(method, url, token=token, json_payload=json_payload)  # type: ignore[no-any-return]

        worker = self._start_browser_worker()
        try:
            return worker.fetch(method, url, token=token, json_payload=json_payload)  # type: ignore[no-any-return]
        finally:
            worker.close()

    def _init_session(self) -> None:
        """Initialize or reset HTTP session with authentic Chrome impersonation."""
        if HAS_CURL_CFFI:
            self.session = c_requests.Session(impersonate="chrome124")
        else:
            self.session = requests.Session()
        self.session.headers.update({
            "Accept": "application/json, text/plain, */*",
            "Origin": "https://meroshare.cdsc.com.np",
            "Referer": "https://meroshare.cdsc.com.np/",
        })

    def _request_with_retry(
        self,
        method: str,
        url: str,
        headers: Optional[Dict[str, str]] = None,
        json_payload: Optional[Dict[str, Any]] = None,
        timeout: Optional[int] = None,
    ) -> requests.Response:
        """Executes HTTP request with jittered exponential backoff on transient network faults and 429/5xx status codes."""
        last_error: Optional[Exception] = None
        req_timeout = timeout or self.timeout
        retry_status_codes = {429, 500, 502, 503, 504}

        for attempt in range(1, self.max_retries + 1):
            try:
                if method.upper() == "GET":
                    resp = self.session.get(url, headers=headers, timeout=req_timeout)
                elif method.upper() == "POST":
                    resp = self.session.post(url, json=json_payload, headers=headers, timeout=req_timeout)
                else:
                    resp = self.session.request(method.upper(), url, json=json_payload, headers=headers, timeout=req_timeout)

                # Check for retryable server status codes
                if resp.status_code in retry_status_codes and attempt < self.max_retries:
                    wait_time = random.uniform(0.6, 1.2) * (self.retry_backoff * (2 ** (attempt - 1)))
                    logger.warning(
                        "Server status %d on %s %s (attempt %d/%d). Retrying with jitter in %.2fs...",
                        resp.status_code, method, url, attempt, self.max_retries, wait_time,
                    )
                    time.sleep(wait_time)
                    continue

                return resp  # type: ignore[no-any-return]
            except Exception as exc:
                last_error = exc
                if attempt < self.max_retries:
                    wait_time = random.uniform(0.6, 1.2) * (self.retry_backoff * (2 ** (attempt - 1)))
                    logger.warning(
                        "Network error on %s %s (attempt %d/%d): %s. Retrying in %.2fs...",
                        method, url, attempt, self.max_retries, exc, wait_time,
                    )
                    time.sleep(wait_time)

        raise MeroshareNetworkError(f"Request failed after {self.max_retries} attempts: {last_error}")

    def get_capitals(self) -> List[Dict[str, Any]]:
        """Fetch and cache list of all DP / Capital institutions."""
        if self._capitals_cache is not None:
            return self._capitals_cache

        url = f"{BASE_URL}/meroShare/capital/"
        try:
            resp = self._request_with_retry("GET", url)
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, list):
                    self._capitals_cache = data
                    return self._capitals_cache
            logger.warning("Capitals endpoint responded with status %d", resp.status_code)
        except MeroshareNetworkError as exc:
            logger.error("Failed to load capitals: %s", exc)
        except Exception as exc:
            logger.error("Unexpected error fetching capitals: %s", exc)
        return []

    def resolve_capital_id(self, capital_id_str: str) -> Optional[int]:
        """Convert a user's Capital ID string (e.g. '13016500' or '165') into the numeric clientId."""
        clean = capital_id_str.strip()
        if not clean:
            return None

        capitals = self.get_capitals()
        if not capitals:
            logger.warning("No capitals list available to resolve '%s'", capital_id_str)
            return None

        # 1. Try exact numeric id match
        if clean.isdigit():
            c_int = int(clean)
            for cap in capitals:
                if cap.get("id") == c_int:
                    return int(cap["id"])

        # 2. CDSC DP code often starts with 130...
        dp_num = clean[3:] if clean.startswith("130") else clean

        # 3. Try exact code match
        for cap in capitals:
            cap_code = str(cap.get("code", "")).strip()
            if cap_code == clean or cap_code == dp_num:
                return int(cap["id"])

        # 4. Try partial code match
        for cap in capitals:
            cap_code = str(cap.get("code", "")).strip()
            if dp_num and (dp_num in cap_code or cap_code in dp_num):
                return int(cap["id"])

        return None

    def login(self, capital_id_str: str, username: str, password: str) -> Tuple[bool, str, Optional[str]]:
        """
        Authenticate against Meroshare.
        Returns: (success: bool, message: str, token: Optional[str])
        """
        clean_cap = capital_id_str.strip()
        if not clean_cap:
            return False, "Capital ID / DP code is empty or missing in account configuration.", None

        client_id = self.resolve_capital_id(clean_cap)
        if not client_id:
            return False, f"Could not find Capital ID '{clean_cap}' in CDSC DP list", None

        # Clean fresh session for authentication
        self._init_session()

        url = f"{BASE_URL}/meroShare/auth/"
        payload: Dict[str, Any] = {
            "clientId": client_id,
            "username": username.strip(),
            "password": password.strip(),
        }

        try:
            resp = self._request_with_retry("POST", url, json_payload=payload)
            if resp.status_code == 200:
                if self.is_waf_rejected(resp.status_code, resp.text, resp.headers.get("content-type", "")):
                    CooldownManager().record_cooldown("CDSC Firewall rejected login request (Temporary IP cooldown)")
                    return False, "CDSC Firewall rejected login request (Temporary IP cooldown)", None

                # Meroshare returns HTTP 200 with restricted token when account/demat/password is expired
                login_body: Dict[str, Any] = {}
                if resp.content:
                    try:
                        parsed_body = resp.json()
                        if isinstance(parsed_body, dict):
                            login_body = parsed_body
                    except Exception:
                        pass

                if login_body.get("accountExpired"):
                    exp_msg = str(login_body.get("message") or "Account Expired. Please renew to continue.").strip()
                    return False, f"Meroshare Account Expired: {exp_msg}", None
                if login_body.get("dematExpired"):
                    exp_msg = str(login_body.get("message") or "Demat Account Expired. Please renew to continue.").strip()
                    return False, f"Demat Account Expired: {exp_msg}", None
                if login_body.get("passwordExpired") or login_body.get("changePassword"):
                    exp_msg = str(login_body.get("message") or "Password Expired. Please change password on Meroshare.").strip()
                    return False, f"Meroshare Password Expired: {exp_msg}", None

                # Meroshare returns token in header 'Authorization'
                token = resp.headers.get("Authorization") or resp.headers.get("authorization")
                if not token and login_body:
                    token = login_body.get("Authorization") or login_body.get("token")

                if token:
                    return True, "Login successful", str(token)
                return False, "Login responded with 200 but Authorization token was missing", None

            if resp.status_code == 401:
                return False, "Invalid username or password", None

            if resp.status_code in (403, 429):
                CooldownManager().record_cooldown(f"CDSC rate limit / firewall restriction (HTTP {resp.status_code})")
                return False, "CDSC Firewall rejected login request (Temporary IP cooldown)", None

            # Parse XML/JSON error message
            msg = resp.text
            match = re.search(r"<message>(.*?)</message>", msg)
            if match:
                return False, match.group(1), None

            try:
                data = resp.json()
                if isinstance(data, dict) and data.get("message"):
                    return False, str(data["message"]), None
            except Exception:
                pass

            return False, f"Login failed with status {resp.status_code}", None
        except MeroshareNetworkError as exc:
            return False, f"Network error during login: {exc.message}", None
        except Exception as exc:
            return False, f"Unexpected error during login: {exc}", None

    def get_user_details(self, token: str) -> Optional[Dict[str, Any]]:
        """Fetch own details like DEMAT number, customerId, BOID, etc."""
        url = f"{BASE_URL}/meroShare/ownDetail/"
        headers = {"Authorization": token}
        try:
            resp = self._request_with_retry("GET", url, headers=headers)
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, dict):
                    return data
            logger.warning("ownDetail responded with status %d", resp.status_code)
        except Exception as exc:
            logger.warning("Could not fetch user details: %s", exc)
        return None

    def get_applicable_issues(self, token: str) -> List[Dict[str, Any]]:
        """Fetch all currently open IPO / FPO / Right share issues."""
        url = f"{BASE_URL}/meroShare/companyShare/applicableIssue/"
        headers = {"Authorization": token}
        payload: Dict[str, Any] = {
            "filterFieldParams": [
                {"key": "companyIssue.companyISIN.script", "alias": "Scrip"},
                {"key": "companyIssue.companyISIN.company.name", "alias": "Company Name"},
                {"key": "companyIssue.assignedToClient.name", "value": "", "alias": "Issue Manager"},
            ],
            "page": 1,
            "size": 50,
            "searchRoleViewConstants": "VIEW_APPLICABLE_SHARE",
            "filterDateParams": [
                {"key": "minIssueOpenDate", "condition": "", "alias": "", "value": ""},
                {"key": "maxIssueCloseDate", "condition": "", "alias": "", "value": ""},
            ],
        }

        try:
            resp = self._request_with_retry("POST", url, headers=headers, json_payload=payload, timeout=45)
            ctype = resp.headers.get("content-type", "") if hasattr(resp, "headers") and isinstance(resp.headers, dict) else ""
            waf_blocked = self.is_waf_rejected(resp.status_code, resp.text, ctype)
            if resp.status_code == 200 and not waf_blocked:
                data = resp.json()
                if isinstance(data, dict):
                    obj = data.get("object", [])
                    return obj if isinstance(obj, list) else []
                elif isinstance(data, list):
                    return data

            if waf_blocked:
                logger.info("applicableIssue blocked by F5 WAF on direct REST; retrying via browser fetch...")
                try:
                    b_status, b_text = self._browser_fetch("POST", url, token=token, json_payload=payload)
                except Exception as browser_exc:
                    err_info = f"{type(browser_exc).__name__}: {browser_exc}".strip(": ")
                    raise MeroshareNetworkError(
                        f"WAF browser fetch failed for open issues ({err_info})"
                    ) from browser_exc
                if b_status == 200 and not self.is_waf_rejected(b_status, b_text):
                    data = json.loads(b_text)
                    if isinstance(data, dict):
                        obj = data.get("object", [])
                        return obj if isinstance(obj, list) else []
                    elif isinstance(data, list):
                        return data
                if self.is_waf_rejected(b_status, b_text):
                    raise MeroshareNetworkError("CDSC Firewall rejected applicableIssue request (Temporary IP cooldown)")

            logger.warning("applicableIssue responded with status %d: %s", resp.status_code, resp.text[:120])
        except MeroshareNetworkError:
            raise
        except Exception as exc:
            err_info = f"{type(exc).__name__}: {exc}".strip(": ")
            logger.warning("Could not retrieve applicable issues via API: %s", err_info)
        return []

    def get_banks(self, token: str, include_details: bool = True) -> List[Dict[str, Any]]:
        """Fetch user's registered CRN bank accounts and optionally attach /bank/{id} linked accounts."""
        url = f"{BASE_URL}/meroShare/bank/"
        headers = {"Authorization": token}
        banks_list: List[Dict[str, Any]] = []
        try:
            resp = self._request_with_retry("GET", url, headers=headers)
            if resp.status_code == 200 and not self.is_waf_rejected(resp.status_code, resp.text):
                data = resp.json()
                if isinstance(data, list):
                    banks_list = data
                elif isinstance(data, dict) and isinstance(data.get("object"), list):
                    banks_list = data["object"]
            elif self.is_waf_rejected(resp.status_code, resp.text):
                b_status, b_text = self._browser_fetch("GET", url, token=token)
                if b_status == 200 and not self.is_waf_rejected(b_status, b_text):
                    data = json.loads(b_text)
                    if isinstance(data, list):
                        banks_list = data
                    elif isinstance(data, dict) and isinstance(data.get("object"), list):
                        banks_list = data["object"]
            else:
                logger.warning("bank endpoint responded with status %d", resp.status_code)
        except Exception as exc:
            logger.error("Error retrieving banks: %s", exc)
            raise MeroshareNetworkError(f"Could not load bank accounts: {exc}") from exc

        if include_details and banks_list:
            for b in banks_list:
                if isinstance(b, dict) and b.get("id") is not None and "_linked_accounts" not in b:
                    b["_linked_accounts"] = self.get_bank_details(token, int(b["id"]))
        return banks_list

    def get_bank_details(self, token: str, bank_id: int) -> List[Dict[str, Any]]:
        """Fetch linked bank account numbers, branch IDs, and customer IDs for a bank ID (/api/meroShare/bank/{bank_id})."""
        url = f"{BASE_URL}/meroShare/bank/{int(bank_id)}"
        headers = {"Authorization": token}
        try:
            resp = self._request_with_retry("GET", url, headers=headers)
            if resp.status_code == 200 and not self.is_waf_rejected(resp.status_code, resp.text):
                data = resp.json()
                if isinstance(data, list):
                    return data
                if isinstance(data, dict):
                    return [data]
            elif self.is_waf_rejected(resp.status_code, resp.text):
                b_status, b_text = self._browser_fetch("GET", url, token=token)
                if b_status == 200 and not self.is_waf_rejected(b_status, b_text):
                    data = json.loads(b_text)
                    if isinstance(data, list):
                        return data
                    if isinstance(data, dict):
                        return [data]
            logger.warning("bank/%s responded with status %d", bank_id, resp.status_code)
        except Exception as exc:
            logger.warning("Could not load bank account details for bank %s: %s", bank_id, exc)
        return []

    def check_customer_can_apply(self, token: str, company_share_id: int, demat: str) -> Tuple[bool, str]:
        """Verify customer eligibility for a share issue (/api/meroShare/applicantForm/customerType/{id}/{demat})."""
        if not demat:
            return True, ""
        url = f"{BASE_URL}/meroShare/applicantForm/customerType/{int(company_share_id)}/{demat}"
        headers = {"Authorization": token}
        try:
            resp = self._request_with_retry("GET", url, headers=headers)
            status_code = resp.status_code
            text = resp.text
            if self.is_waf_rejected(status_code, text):
                status_code, text = self._browser_fetch("GET", url, token=token)
            try:
                data = json.loads(text)
            except Exception:
                data = {}
            msg = str(data.get("message", "")).strip() if isinstance(data, dict) else ""
            if status_code in (200, 202):
                return True, msg or "Customer can apply."
            return False, msg or f"Customer ineligible (status {status_code})"
        except Exception as exc:
            logger.warning("Could not verify customer eligibility for %s: %s", company_share_id, exc)
            return True, ""

    def get_portfolio_via_browser(
        self,
        token: str = "",
        demat: str = "",
        client_code: str = "",
        page: Any = None,
        capital_id: str = "",
        username: str = "",
        password: str = "",
    ) -> Optional[Dict[str, Any]]:
        """
        Fallback portfolio fetcher via authentic Chrome/Edge browser context.
        Bypasses F5 BIG-IP ASM WAF on /api/meroShareView/myPortfolio/ by executing fetch()
        within an authentic browser session origin (https://meroshare.cdsc.com.np/).
        If an active Playwright `page` is provided, reuses it immediately (completes in ~0.2s).
        Otherwise launches a temporary headless Chrome session via CDP.
        """
        fetch_js = """async (args) => {
            let [tok, dmt, cc] = args;
            let res = await fetch('https://webbackend.cdsc.com.np/api/meroShareView/myPortfolio/', {
                method: 'POST',
                headers: {
                    'Authorization': tok,
                    'Content-Type': 'application/json'
                },
                body: JSON.stringify({
                    sortBy: 'script',
                    demat: [dmt],
                    clientCode: cc,
                    page: 1,
                    size: 500,
                    sortAsc: true
                })
            });
            if (!res.ok) return {error: `myPortfolio returned status ${res.status}`};
            return await res.json();
        }"""

        # Fast path: existing browser page provided (e.g. from batch portfolio sync)
        if page:
            try:
                if not page.url.startswith("https://meroshare.cdsc.com.np"):
                    page.goto("https://meroshare.cdsc.com.np/", timeout=15000)
                data = page.evaluate(fetch_js, [token, demat, client_code])
                if isinstance(data, dict) and ("meroShareMyPortfolio" in data or "meroSharePortfolio" in data):
                    return data
                elif isinstance(data, dict) and "error" in data:
                    logger.warning("Browser portfolio JS error: %s", data["error"])
            except Exception as exc:
                logger.warning("Fast-path browser portfolio query failed: %s", exc)

        # Standalone path: spin up headless Chrome session
        tmp_dir = tempfile.mkdtemp(prefix="ms_port_")
        proc = None
        try:
            import subprocess

            from playwright.sync_api import sync_playwright

            from bot.cdsc_browser_checker import find_browser_executable, find_free_port

            exe = find_browser_executable()
            if not exe:
                logger.warning("No Chrome/Edge executable found for browser portfolio fallback")
                return None

            port = find_free_port()
            proc = subprocess.Popen(
                [exe, f"--remote-debugging-port={port}", f"--user-data-dir={tmp_dir}", "--headless=new", "about:blank"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            time.sleep(1.0)
            self.ensure_windows_proactor_policy()
            with sync_playwright() as p:
                browser = p.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
                bpage = browser.contexts[0].new_page()
                bpage.goto("https://meroshare.cdsc.com.np/", timeout=20000)

                # If token already exists, perform direct token fetch
                if token and demat:
                    data = bpage.evaluate(fetch_js, [token, demat, client_code])
                elif capital_id and username and password:
                    # Fallback to UI form login if no token provided
                    from bot.func import login
                    dp = capital_id[3:] if capital_id.startswith("130") else capital_id
                    bpage.goto("https://meroshare.cdsc.com.np/#/login", timeout=20000)
                    login(bpage, dp, username, password)
                    time.sleep(1.5)
                    login_js = """async () => {
                        let tok = sessionStorage.getItem('Authorization') || localStorage.getItem('Authorization');
                        if (!tok) return {"error": "Token not found in browser storage after login"};
                        let uRes = await fetch('https://webbackend.cdsc.com.np/api/meroShare/ownDetail/', {headers: {'Authorization': tok}});
                        if (!uRes.ok) return {"error": `ownDetail returned status ${uRes.status}`};
                        let user = await uRes.json();
                        let pRes = await fetch('https://webbackend.cdsc.com.np/api/meroShareView/myPortfolio/', {
                            method: 'POST',
                            headers: {'Authorization': tok, 'Content-Type': 'application/json'},
                            body: JSON.stringify({sortBy: 'script', demat: [user.demat], clientCode: user.clientCode, page: 1, size: 500, sortAsc: true})
                        });
                        if (!pRes.ok) return {"error": `myPortfolio returned status ${pRes.status}`};
                        return await pRes.json();
                    }"""
                    data = bpage.evaluate(login_js)
                else:
                    data = None

                browser.close()
                if isinstance(data, dict) and ("meroShareMyPortfolio" in data or "meroSharePortfolio" in data):
                    return data
                elif isinstance(data, dict) and "error" in data:
                    logger.warning("Browser portfolio JS error: %s", data["error"])
        except Exception as exc:
            logger.error("Browser-assisted portfolio fetch failed: %s", exc)
        finally:
            if proc:
                try:
                    proc.kill()
                except Exception:
                    pass
            shutil.rmtree(tmp_dir, ignore_errors=True)
        return None

    def get_portfolio(
        self,
        token: str,
        demat: str,
        client_code: str = "",
        account_creds: Optional[Dict[str, str]] = None,
        browser_page: Any = None,
        **kwargs: Any,
    ) -> Optional[Dict[str, Any]]:
        """
        Fetch user's stock holdings and portfolio valuation from Meroshare.
        Returns dict containing holding rows and aggregate valuation, or None on error.
        Automatically falls back to browser-assisted query if CDSC WAF blocks direct REST call.
        """
        url = f"{BASE_URL}/meroShareView/myPortfolio/"
        headers = {"Authorization": token}
        payload: Dict[str, Any] = {
            "sortBy": "script",
            "demat": [str(demat).strip()],
            "clientCode": str(client_code or "").strip(),
            "page": 1,
            "size": 500,
            "sortAsc": True,
        }
        try:
            resp = self._request_with_retry("POST", url, headers=headers, json_payload=payload, timeout=45)
            if resp.status_code == 200 and not self.is_waf_rejected(resp.status_code, resp.text):
                data = resp.json()
                if isinstance(data, dict):
                    return data
            elif self.is_waf_rejected(resp.status_code, resp.text):
                b_status, b_text = self._browser_fetch("POST", url, token=token, json_payload=payload)
                if b_status == 200 and not self.is_waf_rejected(b_status, b_text):
                    b_data = json.loads(b_text)
                    if isinstance(b_data, dict):
                        return b_data
                logger.warning("Browser fetch for myPortfolio returned status %d", b_status)
            else:
                # Fallback to alternate endpoint if non-WAF error
                alt_url = f"{BASE_URL}/meroShare/portfolio/"
                resp_alt = self._request_with_retry("POST", alt_url, headers=headers, json_payload=payload)
                if resp_alt.status_code == 200 and not self.is_waf_rejected(resp_alt.status_code, resp_alt.text):
                    data_alt = resp_alt.json()
                    if isinstance(data_alt, dict):
                        return data_alt
                logger.warning("Portfolio endpoint responded with status %d", resp.status_code)
        except Exception as exc:
            logger.warning("Could not fetch portfolio for DEMAT %s via API: %s", demat, exc)

        # Final fallback via explicit browser_page if provided by caller
        if browser_page is not None:
            cap = (account_creds or {}).get("capital_id", "")
            usr = (account_creds or {}).get("username", "")
            pwd = (account_creds or {}).get("password", "")
            return self.get_portfolio_via_browser(
                token=token,
                demat=demat,
                client_code=client_code,
                page=browser_page,
                capital_id=cap,
                username=usr,
                password=pwd,
            )
        return None

    @staticmethod
    def _matches_company_query(item: Dict[str, Any], company_name: str) -> bool:
        """Match a Meroshare issue/application record against a company name or scrip query."""
        if not company_name or not company_name.strip():
            return False
        query = re.sub(r"\s+", " ", company_name.lower()).strip()
        clean_query = re.sub(r"\(.*?\)", "", query).strip()
        cname = re.sub(r"\s+", " ", str(item.get("companyName", "")).lower()).strip()
        clean_cname = re.sub(r"\(.*?\)", "", cname).strip()
        scrip = str(item.get("scrip", "")).lower().strip()
        if not cname and not scrip:
            return False
        if query == scrip or (scrip and re.search(rf"\b{re.escape(scrip)}\b", query)):
            return True
        if query in cname or cname in query:
            return True
        if clean_query and clean_cname and (clean_query in clean_cname or clean_cname in clean_query):
            return True
        return False

    def get_applied_issues(self, token: str, size: int = 100) -> List[Dict[str, Any]]:
        """Fetch the user's applied IPO/FPO/Right Share records via /applicantForm/active/search/."""
        search_url = f"{BASE_URL}/meroShare/applicantForm/active/search/"
        search_payload = {
            "filterFieldParams": [
                {"key": "companyShare.companyIssue.companyISIN.script", "alias": "Scrip"},
                {"key": "companyShare.companyIssue.companyISIN.company.name", "alias": "Company Name"},
            ],
            "page": 1,
            "size": size,
            "searchRoleViewConstants": "VIEW_APPLICANT_FORM_COMPLETE",
            "filterDateParams": [],
        }
        headers = {"Authorization": token}
        try:
            resp = self._request_with_retry("POST", search_url, headers=headers, json_payload=search_payload, timeout=30)
            if resp.status_code == 200 and not self.is_waf_rejected(resp.status_code, resp.text):
                data = resp.json()
                obj = data.get("object", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
                return obj if isinstance(obj, list) else []
            if self.is_waf_rejected(resp.status_code, resp.text):
                b_status, b_text = self._browser_fetch("POST", search_url, token=token, json_payload=search_payload)
                if b_status == 200 and not self.is_waf_rejected(b_status, b_text):
                    sdata = json.loads(b_text)
                    obj = sdata.get("object", []) if isinstance(sdata, dict) else []
                    return obj if isinstance(obj, list) else []
        except Exception as exc:
            logger.warning("Could not fetch applied issues list: %s", exc)
        return []

    def check_application_status(
        self, token: str, company_share_id: int, demat: str = "", company_name: str = ""
    ) -> Optional[Dict[str, Any]]:
        """Check if user has already applied or get application/eligibility status."""
        url = f"{BASE_URL}/meroShare/applicantForm/active/{company_share_id}"
        headers = {"Authorization": token}
        try:
            resp = self._request_with_retry("GET", url, headers=headers)
            if resp.status_code == 200 and not self.is_waf_rejected(resp.status_code, resp.text):
                data = resp.json()
                return data if isinstance(data, dict) else None
            if self.is_waf_rejected(resp.status_code, resp.text):
                items = self.get_applied_issues(token, size=100)
                for item in items:
                    if int(item.get("companyShareId", 0)) == int(company_share_id):
                        return item
                if company_name:
                    for item in items:
                        if self._matches_company_query(item, company_name):
                            return item
                if demat:
                    can_apply, reason = self.check_customer_can_apply(token, company_share_id, demat)
                    if not can_apply:
                        return {"actionStatus": "ineligible", "statusName": reason or "NOT_ELIGIBLE"}
        except Exception as exc:
            logger.warning("Could not check application status for company %s: %s", company_share_id, exc)
        return None

    def get_application_report(
        self, token: str, company_share_id: int, company_name: str = ""
    ) -> Optional[Dict[str, Any]]:
        """Get official application report and allotment status across applied issues."""
        status = self.check_application_status(token, company_share_id, company_name=company_name)
        if status and status.get("applicantFormId"):
            # Fetch detail report if we have applicantFormId
            detail_url = f"{BASE_URL}/meroShare/applicantForm/report/detail/{status['applicantFormId']}"
            try:
                d_resp = self._request_with_retry("GET", detail_url, headers={"Authorization": token})
                d_json: Optional[Dict[str, Any]] = None
                if d_resp.status_code == 200 and not self.is_waf_rejected(d_resp.status_code, d_resp.text):
                    parsed = d_resp.json()
                    if isinstance(parsed, dict):
                        d_json = parsed
                elif d_resp.status_code == 401:
                    return {
                        "statusName": "ACCOUNT_EXPIRED",
                        "meroshareRemark": "Meroshare returned 401 Role Not Authorized (Meroshare/Demat account or password may be expired). Renew account or check BOID on iporesult.cdsc.com.np.",
                    }
                elif self.is_waf_rejected(d_resp.status_code, d_resp.text):
                    b_status, b_text = self._browser_fetch("GET", detail_url, token=token)
                    if b_status == 200 and not self.is_waf_rejected(b_status, b_text):
                        parsed = json.loads(b_text)
                        if isinstance(parsed, dict):
                            d_json = parsed
                    elif b_status == 401:
                        return {
                            "statusName": "ACCOUNT_EXPIRED",
                            "meroshareRemark": "Meroshare returned 401 Role Not Authorized (Meroshare/Demat account or password may be expired). Renew account or check BOID on iporesult.cdsc.com.np.",
                        }
                if d_json is not None:
                    if status.get("companyName") and "companyName" not in d_json:
                        d_json["companyName"] = status["companyName"]
                    if status.get("scrip") and "scrip" not in d_json:
                        d_json["scrip"] = status["scrip"]
                    return d_json
            except Exception:
                pass
            return status
        if status:
            return status
        url = f"{BASE_URL}/meroShare/applicantForm/report/"
        headers = {"Authorization": token}
        payload: Dict[str, Any] = {"page": 1, "size": 50, "filterDate": "", "searchWord": ""}
        try:
            resp = self._request_with_retry("POST", url, headers=headers, json_payload=payload, timeout=45)
            if resp.status_code == 200 and not self.is_waf_rejected(resp.status_code, resp.text):
                data = resp.json()
                items = data.get("object", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
                for item in items:
                    if int(item.get("companyShareId", 0)) == int(company_share_id):
                        return item
                if company_name:
                    for item in items:
                        if self._matches_company_query(item, company_name):
                            return item
        except Exception as exc:
            logger.warning("Could not query application report for company %s: %s", company_share_id, exc)
        return None

    def apply_ipo(
        self,
        token: str,
        user_details: Dict[str, Any],
        bank_info: Dict[str, Any],
        company_share_id: int,
        kitta: int,
        crn: str,
        txn_pin: str,
        share_criteria_id: Optional[int] = None,
    ) -> Tuple[bool, str]:
        """
        Submit the IPO application via Meroshare REST API (/api/meroShare/applicantForm/share/apply),
        with transparent Chromium fetch fallback when F5 BIG-IP ASM WAF challenges direct HTTP POSTs.
        Returns: (success: bool, status_message: str)
        """
        url = f"{BASE_URL}/meroShare/applicantForm/share/apply"
        headers = {"Authorization": token}

        demat = str(user_details.get("demat") or user_details.get("boid") or "").strip()
        boid = str(user_details.get("boid") or demat).strip()
        bank_id = bank_info.get("bankId") or bank_info.get("id")
        customer_id = (
            bank_info.get("customerId")
            or bank_info.get("bankCustomerId")
            or user_details.get("id")
            or user_details.get("customerId")
            or 0
        )

        account_number = bank_info.get("accountNumber") or bank_info.get("accountNo") or ""
        account_branch_id = bank_info.get("accountBranchId") or bank_info.get("branchId") or bank_id
        account_type_id = bank_info.get("accountTypeId") or 1

        payload: Dict[str, Any] = {
            "demat": demat,
            "boid": boid,
            "accountNumber": str(account_number),
            "customerId": customer_id,
            "appliedKitta": str(kitta),
            "crnNumber": str(crn).strip(),
            "bankId": bank_id,
            "companyShareId": int(company_share_id),
            "accountBranchId": account_branch_id,
            "transactionPIN": str(txn_pin).strip(),
            "accountTypeId": account_type_id,
        }
        if share_criteria_id is not None:
            payload["shareCriteriaId"] = share_criteria_id

        try:
            resp = self._request_with_retry("POST", url, headers=headers, json_payload=payload, timeout=45)
            status_code = resp.status_code
            resp_text = resp.text

            if self.is_waf_rejected(status_code, resp_text):
                logger.info("apply endpoint blocked by F5 WAF on direct REST; retrying via browser fetch...")
                status_code, resp_text = self._browser_fetch("POST", url, token=token, json_payload=payload)
                if self.is_waf_rejected(status_code, resp_text):
                    return False, "CDSC Firewall rejected request (Temporary IP cooldown)"

            if status_code in (200, 201):
                try:
                    data = json.loads(resp_text) if resp_text.lstrip().startswith("{") else resp.json()
                    msg = data.get("message", "Share Applied Successfully") if isinstance(data, dict) else "Share Applied Successfully"
                    return True, str(msg)
                except Exception:
                    return True, "Share Applied Successfully"

            # Parse JSON / list / XML error
            err_msg: Any = resp_text[:200]
            match = re.search(r"<message>(.*?)</message>", resp_text)
            if match:
                err_msg = match.group(1)
            else:
                try:
                    err_json = json.loads(resp_text)
                    if isinstance(err_json, dict):
                        err_msg = err_json.get("message") or err_json.get("error") or str(err_json)
                    elif isinstance(err_json, list):
                        msgs = [str(item.get("message", item)) if isinstance(item, dict) else str(item) for item in err_json]
                        err_msg = "; ".join(msgs)
                except Exception:
                    pass

            msg_str = str(err_msg)
            if re.search(r"\balready\b|duplicate|previous|applied", msg_str, re.IGNORECASE):
                return False, f"Already Applied: {msg_str}"
            if re.search(r"balance|insufficient", msg_str, re.IGNORECASE):
                return False, f"Insufficient Balance: {msg_str}"
            if re.search(r"crn", msg_str, re.IGNORECASE):
                return False, f"CRN Error: {msg_str}"
            if re.search(r"pin", msg_str, re.IGNORECASE):
                return False, f"Invalid PIN: {msg_str}"

            return False, f"Application declined ({status_code}): {msg_str}"
        except MeroshareNetworkError as exc:
            return False, f"Application network error: {exc.message}"
        except Exception as exc:
            return False, f"Application error: {exc}"
