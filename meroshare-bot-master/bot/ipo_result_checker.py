"""CDSC IPO allotment result checker and Meroshare verification engine."""

from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests

logger = logging.getLogger(__name__)

BASE_RESULT_URL = "https://iporesult.cdsc.com.np/result"
CDSC_HOME_URL = "https://iporesult.cdsc.com.np/"

BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Origin": "https://iporesult.cdsc.com.np",
    "Referer": "https://iporesult.cdsc.com.np/",
    "Sec-Ch-Ua": '"Chromium";v="124", "Google Chrome";v="124", "Not-A.Brand";v="99"',
    "Sec-Ch-Ua-Mobile": "?0",
    "Sec-Ch-Ua-Platform": '"Windows"',
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-origin",
    "Connection": "keep-alive",
}

FALLBACK_COMPANIES: List[Dict[str, Any]] = [
    {"id": 300, "name": "Him Parbat Hydropower Limited (For General Public)", "scrip": "HPHL"},
    {"id": 299, "name": "Nabil Growth Fund", "scrip": "NABILGF"},
    {"id": 298, "name": "Citizens Super 50", "scrip": "CTZSU50"},
    {"id": 297, "name": "Aashutosh Energy Limited (For Foreign Employment)", "scrip": "AEL"},
    {"id": 296, "name": "Him Parbat Hydropower Limited (For Foreign Employment)", "scrip": "HPHL"},
    {"id": 295, "name": "6% RBBL Debenture 2089", "scrip": "RBBLD89"},
    {"id": 294, "name": "Muktinath Mutual Fund 2", "scrip": "MNMFII"},
    {"id": 293, "name": "NIC Asia Equity Opportunity Fund", "scrip": "NICEOF"},
    {"id": 292, "name": "Beni Hydropower Project Limited(For General Public)", "scrip": "BENI"},
    {"id": 291, "name": "7% Laxmi Sunrise Debenture 2092", "scrip": "LSBD2092"},
    {"id": 290, "name": "6.25% Prime Bank Debenture 2093", "scrip": "PDB2093"},
    {"id": 289, "name": "Mount Everest Power Development Limited (For General Public)", "scrip": "MEPDL"},
    {"id": 288, "name": "Sarvottam Paints Industries Ltd. (For General Public)", "scrip": "SARVPIL"},
    {"id": 287, "name": "Siddhartha Equity Fund 2", "scrip": "SIDEQFMF2"},
    {"id": 286, "name": "Sanima Equity Fund - II (General Public)", "scrip": "SAEF2"},
]


def parse_cdsc_result_message(msg: str, success_flag: bool = False) -> Tuple[bool, int, str]:
    """
    Accurately parse CDSC iporesult.cdsc.com.np messages (handles both 'Alloted' and 'Allotted'
    spellings as well as 'Alloted quantity : 10' and 'allotted 10 units' formats).
    Returns: (allotted: bool, kitta: int, status: str)
    """
    text = (msg or "").strip()
    lower = text.lower()

    if "invalid boid" in lower:
        return False, 0, "INVALID_BOID"

    is_explicit_not_allotted = (
        "not alloted" in lower
        or "not allotted" in lower
        or "sorry" in lower
        or "no record" in lower
    )
    if is_explicit_not_allotted:
        return False, 0, "NOT_ALLOTTED"

    # Match "Alloted quantity : 10", "allotted 10 units/shares/kitta", "quantity: 10"
    kitta = 0
    qty_match = re.search(
        r"(?:allot(?:ted|ed)\s+quantity\s*[:\-]?\s*([0-9]+)|allot(?:ted|ed)\s*[:\-]?\s*([0-9]+)\s*(?:units?|shares?|kitta)?|quantity\s*[:\-]\s*([0-9]+))",
        text,
        re.IGNORECASE,
    )
    if qty_match:
        kitta = int(next(g for g in qty_match.groups() if g is not None))

    is_allotted = bool(
        kitta > 0
        or (success_flag and not is_explicit_not_allotted)
        or "congratulation" in lower
        or ("alloted" in lower and not is_explicit_not_allotted)
        or ("allotted" in lower and not is_explicit_not_allotted)
    )
    if is_allotted:
        return True, kitta or 10, "ALLOTTED"

    return False, 0, "FAILED"


class IPOResultChecker:
    """Advanced bulk IPO allotment checker for CDSC Nepal (iporesult.cdsc.com.np)."""

    is_waf_active: bool = False

    def __init__(self, timeout: int = 15, cache_file_path: Optional[str] = None):
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update(BROWSER_HEADERS)
        self._cached_companies: Optional[List[Dict[str, Any]]] = None
        self._warmed = False
        self.is_waf_active = False

        if cache_file_path:
            self._cache_file = Path(cache_file_path)
        else:
            base_dir = Path(__file__).resolve().parent.parent
            self._cache_file = base_dir / "data" / "cached_allotment_companies.json"

    def _warm_session(self) -> None:
        """Warm session by hitting home URL to receive preliminary cookies."""
        if self._warmed:
            return
        try:
            warm_headers = self.session.headers.copy()
            warm_headers["Accept"] = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
            warm_headers["Sec-Fetch-Dest"] = "document"
            warm_headers["Sec-Fetch-Mode"] = "navigate"
            self.session.get(CDSC_HOME_URL, headers=warm_headers, timeout=self.timeout)
            self._warmed = True
        except Exception as e:
            logger.debug("Session warm failed: %s", e)

    def _load_fallback_companies(self) -> List[Dict[str, Any]]:
        """Load company list from local disk cache or fallback constant."""
        if self._cache_file.exists():
            try:
                with open(self._cache_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, list) and len(data) > 0:
                        return data
            except Exception as e:
                logger.warning("Could not read disk company cache: %s", e)
        return list(FALLBACK_COMPANIES)

    def _save_cache_companies(self, companies: List[Dict[str, Any]]) -> None:
        """Persist fresh company list to local disk cache."""
        try:
            self._cache_file.parent.mkdir(parents=True, exist_ok=True)
            with open(self._cache_file, "w", encoding="utf-8") as f:
                json.dump(companies, f, indent=2, ensure_ascii=False)
        except Exception as e:
            logger.warning("Could not persist company cache: %s", e)

    def _is_waf_response(self, resp: requests.Response) -> bool:
        """Check if response triggered CDSC F5 BIG-IP WAF block or challenge."""
        if resp.status_code in (403, 429):
            return True
        text = resp.text.strip()
        if any(marker in text for marker in ["Request Rejected", "Forbidden", "bobcmn", "TSPD"]):
            return True
        content_type = resp.headers.get("content-type", "").lower()
        if "text/html" in content_type and not (text.startswith("{") or text.startswith("[")):
            return True
        if text.startswith("<") and not (text.startswith("{") or text.startswith("[")):
            return True
        return False

    def get_company_list(self, force_refresh: bool = False) -> Tuple[bool, str, List[Dict[str, Any]]]:
        """
        Fetch uploaded company shares from CDSC portal.
        Falls back seamlessly to local cache if CDSC WAF firewall rejects the connection.
        Returns: (success: bool, message: str, company_list: List[Dict])
        """
        if not force_refresh and self._cached_companies:
            return True, "Loaded from cache", self._cached_companies

        self._warm_session()
        url = f"{BASE_RESULT_URL}/companyShares/fileUploaded"

        try:
            resp = self.session.get(url, timeout=self.timeout)
            if resp.status_code == 200 and not self._is_waf_response(resp):
                try:
                    data = resp.json()
                    body = data.get("body", [])
                    companies = body.get("companyShareList", []) if isinstance(body, dict) else (body if isinstance(body, list) else [])
                    if companies:
                        self._cached_companies = companies
                        self.is_waf_active = False
                        self._save_cache_companies(companies)
                        return True, f"Fetched {len(companies)} companies live from CDSC", companies
                except Exception:
                    pass

            if self._is_waf_response(resp):
                self.is_waf_active = True
                fallback = self._load_fallback_companies()
                self._cached_companies = fallback
                return (
                    True,
                    f"CDSC WAF active (Cloud/Foreign IP restricted). Loaded {len(fallback)} companies from offline database.",
                    fallback,
                )

            # Other status code
            fallback = self._load_fallback_companies()
            self._cached_companies = fallback
            return True, f"Server returned {resp.status_code}. Loaded {len(fallback)} companies from offline cache.", fallback

        except Exception as e:
            logger.warning("CDSC result connection error: %s", e)
            self.is_waf_active = True
            fallback = self._load_fallback_companies()
            self._cached_companies = fallback
            return True, f"Network offline. Loaded {len(fallback)} companies from offline cache.", fallback

    def check_boid(self, company_share_id: int, boid: str) -> Dict[str, Any]:
        """
        Check allotment result for a single 16-digit BOID.
        Returns:
            {
                "boid": str,
                "allotted": bool,
                "kitta": int,
                "status": str ("ALLOTTED" | "NOT_ALLOTTED" | "INVALID_BOID" | "WAF_BLOCKED" | "FAILED"),
                "message": str,
                "raw": dict
            }
        """
        clean_boid = re.sub(r"\D", "", str(boid).strip())
        if len(clean_boid) != 16:
            return {
                "boid": boid,
                "allotted": False,
                "kitta": 0,
                "status": "INVALID_BOID",
                "message": f"Invalid BOID length ({len(clean_boid)} digits, expected 16)",
                "raw": {},
            }

        url = f"{BASE_RESULT_URL}/result/check"
        payload: Dict[str, Any] = {
            "companyShareId": int(company_share_id),
            "boid": clean_boid,
        }
        headers = self.session.headers.copy()
        headers["Content-Type"] = "application/json"

        try:
            resp = self.session.post(url, json=payload, headers=headers, timeout=self.timeout)
            if self._is_waf_response(resp):
                self.is_waf_active = True
                return {
                    "boid": clean_boid,
                    "allotted": False,
                    "kitta": 0,
                    "status": "WAF_BLOCKED",
                    "message": "CDSC WAF Firewall rejected request (VPN or Cloud IP blocked)",
                    "raw": {},
                }

            if resp.status_code == 200:
                try:
                    data = resp.json()
                    success = bool(data.get("success", False))
                    msg = str(data.get("message", "")).strip()
                    allotted, kitta, status = parse_cdsc_result_message(msg, success_flag=success)

                    return {
                        "boid": clean_boid,
                        "allotted": allotted,
                        "kitta": kitta,
                        "status": status,
                        "message": msg or ("Allotted" if allotted else ("Not Allotted" if status == "NOT_ALLOTTED" else "Unrecognized server response")),
                        "raw": data,
                    }
                except Exception:
                    pass

            return {
                "boid": clean_boid,
                "allotted": False,
                "kitta": 0,
                "status": "FAILED",
                "message": f"Server status {resp.status_code}",
                "raw": {},
            }

        except Exception as e:
            return {
                "boid": clean_boid,
                "allotted": False,
                "kitta": 0,
                "status": "FAILED",
                "message": f"Connection error: {str(e)}",
                "raw": {},
            }

    def check_bulk(
        self,
        company_share_id: int,
        accounts: List[Dict[str, Any]],
        progress_callback: Optional[Callable[[int, int, str, Dict[str, Any]], None]] = None,
        delay: float = 0.4,
    ) -> Dict[str, Any]:
        """Check IPO result for multiple Demat accounts in bulk."""
        allotted_list: List[Dict[str, Any]] = []
        not_allotted_list: List[Dict[str, Any]] = []
        waf_blocked_list: List[Dict[str, Any]] = []
        errors_list: List[Dict[str, Any]] = []
        details_list: List[Dict[str, Any]] = []
        total_kitta = 0

        total = len(accounts)

        for idx, acc in enumerate(accounts, start=1):
            name = acc.get("name", f"Account #{idx}")
            boid = acc.get("boid", "").strip()
            if not boid:
                cap = str(acc.get("capital_id", "")).strip()
                usr = str(acc.get("username", "")).strip()
                boid = f"{cap}{usr}"

            res = self.check_boid(company_share_id, boid)

            detail = {
                "name": name,
                "boid": boid,
                "allotted": res["allotted"],
                "kitta": res["kitta"],
                "status": res["status"],
                "message": res["message"],
            }
            details_list.append(detail)

            if res["status"] == "ALLOTTED":
                allotted_list.append(detail)
                total_kitta += res["kitta"]
            elif res["status"] == "NOT_ALLOTTED":
                not_allotted_list.append(detail)
            elif res["status"] == "WAF_BLOCKED":
                waf_blocked_list.append(detail)
            else:
                errors_list.append(detail)

            if progress_callback:
                progress_callback(idx, total, name, detail)

            time.sleep(delay)

        return {
            "total": total,
            "allotted": allotted_list,
            "not_allotted": not_allotted_list,
            "waf_blocked": waf_blocked_list,
            "errors": errors_list,
            "total_kitta": total_kitta,
            "details": details_list,
        }

    def get_meroshare_companies(
        self,
        api_client: Any,
        accounts: List[Dict[str, Any]],
    ) -> Tuple[bool, str, List[Dict[str, Any]]]:
        """Fetch real companyShareIds from Meroshare application history using the first valid account."""
        if not api_client or not accounts:
            return False, "No accounts available to fetch Meroshare application list", []

        for acc in accounts[:3]:
            cap = str(acc.get("capital_id", "") or acc.get("capitalid", "")).strip()
            usr = str(acc.get("username", "")).strip()
            pwd = str(acc.get("password", "")).strip()
            if not (cap and usr and pwd):
                continue
            ok, _msg, token = api_client.login(cap, usr, pwd)
            if not ok or not token:
                continue
            if hasattr(api_client, "get_applied_issues"):
                with api_client.browser_session():
                    applied = api_client.get_applied_issues(token, size=50)
                if applied:
                    seen_ids: set[int] = set()
                    companies: List[Dict[str, Any]] = []
                    for item in applied:
                        cid = item.get("companyShareId")
                        if cid is None:
                            continue
                        cid_int = int(cid)
                        if cid_int in seen_ids:
                            continue
                        seen_ids.add(cid_int)
                        cname = str(item.get("companyName", "Unknown")).strip()
                        scrip = str(item.get("scrip", "")).strip()
                        label = f"{cname} ({scrip})" if scrip and scrip.lower() not in cname.lower() else cname
                        companies.append({
                            "id": cid_int,
                            "name": label,
                            "company_name": cname,
                            "scrip": scrip,
                            "source": "meroshare",
                        })
                    if companies:
                        return True, f"Loaded {len(companies)} applied companies directly from Meroshare", companies
        return False, "Could not fetch applied companies from Meroshare", []

    def check_via_meroshare(
        self,
        api_client: Any,
        account: Dict[str, Any],
        company_share_id: int,
        company_name: str = "",
    ) -> Dict[str, Any]:
        """
        Check allotment status directly through logged-in Meroshare session.
        Uses /api/meroShare/applicantForm/active/search/ and /report/detail/{applicantFormId}
        with accurate receivedKitta, statusName ('Alloted'/'Not Alloted'/'Verified'), and stageName parsing.
        """
        cap = str(account.get("capital_id", "") or account.get("capitalid", "")).strip()
        usr = str(account.get("username", "")).strip()
        pwd = str(account.get("password", "")).strip()
        name = str(account.get("name", usr or "Account"))
        boid = account.get("boid") or f"{cap}{usr.zfill(8) if usr.isdigit() else usr}"

        if not (cap and usr and pwd):
            fail_msg = "Missing account credentials for Meroshare login"
            if not pwd:
                fail_msg = "Password missing or encrypted on another PC (DPAPI machine-lock). Re-enter password or switch to CDSC Browser AI Solver."
            return {
                "name": name,
                "boid": boid,
                "allotted": False,
                "kitta": 0,
                "status": "AUTH_FAILED",
                "message": fail_msg,
            }

        ok, msg, token = api_client.login(cap, usr, pwd)
        if not ok or not token:
            from bot.executor import is_ip_cooldown_signal

            if is_ip_cooldown_signal("", msg):
                return {
                    "name": name,
                    "boid": boid,
                    "allotted": False,
                    "kitta": 0,
                    "status": "IP_COOLDOWN",
                    "message": msg,
                }
            msg_lower = msg.lower()
            if "expired" in msg_lower:
                exp_status = "PASSWORD_EXPIRED" if "password" in msg_lower else "ACCOUNT_EXPIRED"
                return {
                    "name": name,
                    "boid": boid,
                    "allotted": False,
                    "kitta": 0,
                    "status": exp_status,
                    "message": f"{msg} — Renew on Meroshare or check BOID {boid} on iporesult.cdsc.com.np.",
                }
            return {
                "name": name,
                "boid": boid,
                "allotted": False,
                "kitta": 0,
                "status": "AUTH_FAILED",
                "message": f"Meroshare login failed: {msg}",
            }

        # Check report or active form (matching by companyShareId OR company_name)
        status_info = None
        if hasattr(api_client, "get_application_report"):
            try:
                status_info = api_client.get_application_report(token, company_share_id, company_name=company_name)
            except TypeError:
                status_info = api_client.get_application_report(token, company_share_id)
        if not status_info:
            try:
                status_info = api_client.check_application_status(token, company_share_id, company_name=company_name)
            except TypeError:
                status_info = api_client.check_application_status(token, company_share_id)

        if not status_info:
            return {
                "name": name,
                "boid": boid,
                "allotted": False,
                "kitta": 0,
                "status": "NOT_APPLIED",
                "message": "No application record found for this company in Demat account",
            }

        status_name = str(status_info.get("statusName", "")).strip()
        status_upper = status_name.upper()
        stage_name = str(status_info.get("stageName", "")).strip().upper()
        status_desc = str(status_info.get("statusDescription", "")).strip()
        remark = str(status_info.get("meroshareRemark") or status_info.get("reasonOrRemark") or "").strip()

        if status_upper in ("ACCOUNT_EXPIRED", "PASSWORD_EXPIRED", "ROLE_NOT_AUTHORIZED"):
            return {
                "name": name,
                "boid": boid,
                "allotted": False,
                "kitta": 0,
                "status": status_upper,
                "message": remark or "Meroshare account/password expired — renew on Meroshare or check BOID on iporesult.cdsc.com.np.",
            }

        raw_received = status_info.get("receivedKitta")
        if raw_received is None:
            raw_received = status_info.get("allottedKitta")
        if raw_received is None:
            raw_received = status_info.get("allotedKitta")

        received_int: Optional[int] = None
        if raw_received is not None and str(raw_received).strip() != "":
            try:
                received_int = int(float(raw_received))
            except (ValueError, TypeError):
                received_int = None

        applied_kitta = int(float(status_info.get("appliedKitta") or 0))

        is_explicit_not_allotted = (
            "NOT ALLOT" in status_upper
            or "NOT_ALLOT" in status_upper
            or "UNALLOT" in status_upper
            or (received_int == 0 and "SHARED_RESULT" in stage_name)
        )
        is_allotted = (
            (received_int is not None and received_int > 0)
            or ("ALLOT" in status_upper and not is_explicit_not_allotted)
        )
        is_pending = (
            not is_allotted
            and not is_explicit_not_allotted
            and (
                stage_name in ("ALLOTMENT_DUMPED", "APPLIED", "VERIFIED")
                or status_upper in ("VERIFIED", "UNVERIFIED", "BLOCKED_APPROVE", "CREATE_APPROVE", "BLOCKED")
            )
        )

        if is_allotted:
            final_kitta = received_int if (received_int is not None and received_int > 0) else (applied_kitta or 10)
            detail_msg = f"Allotted {final_kitta} Kitta"
            if status_desc:
                detail_msg += f" ({status_desc})"
            return {
                "name": name,
                "boid": boid,
                "allotted": True,
                "kitta": final_kitta,
                "status": "ALLOTTED",
                "message": detail_msg,
            }

        if is_explicit_not_allotted:
            detail_msg = "Not Allotted"
            if remark:
                detail_msg += f" — {remark}"
            elif status_desc:
                detail_msg += f" ({status_desc})"
            return {
                "name": name,
                "boid": boid,
                "allotted": False,
                "kitta": 0,
                "status": "NOT_ALLOTTED",
                "message": detail_msg,
            }

        if is_pending:
            pending_msg = f"{status_name or 'Applied'} — Allotment result not published on Meroshare yet"
            if remark:
                pending_msg += f" ({remark})"
            return {
                "name": name,
                "boid": boid,
                "allotted": False,
                "kitta": 0,
                "status": "PENDING",
                "message": pending_msg,
            }

        return {
            "name": name,
            "boid": boid,
            "allotted": False,
            "kitta": 0,
            "status": status_upper or "UNKNOWN",
            "message": " — ".join(p for p in (status_name, status_desc, remark) if p) or "Checked",
        }
