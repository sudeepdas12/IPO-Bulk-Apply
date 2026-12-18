"""Master dashboard coordinator for Meroshare AutoPilot using modern Streamlit pages navigation."""

from __future__ import annotations

import asyncio
import base64
import sys
from pathlib import Path

# Keep Windows ProactorEventLoopPolicy (required by Playwright subprocess_exec) while
# safely ignoring benign socket shutdown resets in _ProactorBasePipeTransport.
if sys.platform == "win32":
    try:
        if not isinstance(asyncio.get_event_loop_policy(), asyncio.WindowsProactorEventLoopPolicy):
            asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
        import asyncio.proactor_events as _proactor_events

        _transport_cls = getattr(_proactor_events, "_ProactorBasePipeTransport", None)
        _orig_call_connection_lost = getattr(_transport_cls, "_call_connection_lost", None) if _transport_cls else None
        if _transport_cls is not None and _orig_call_connection_lost is not None and not getattr(_orig_call_connection_lost, "_patched_safe", False):
            def _safe_call_connection_lost(self, exc):  # type: ignore[no-untyped-def]
                try:
                    _orig_call_connection_lost(self, exc)
                except (ConnectionResetError, BrokenPipeError, OSError):
                    sock = getattr(self, "_sock", None)
                    if sock is not None:
                        try:
                            sock.close()
                        except Exception:
                            pass
                        self._sock = None
                    server = getattr(self, "_server", None)
                    if server is not None:
                        try:
                            server._detach()
                        except Exception:
                            pass
                        self._server = None
                    self._called_connection_lost = True

            setattr(_safe_call_connection_lost, "_patched_safe", True)
            setattr(_transport_cls, "_call_connection_lost", _safe_call_connection_lost)
    except Exception:
        pass

# Add project root and meroshare-bot-master to sys.path
root_dir = Path(__file__).resolve().parent.parent
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))

import streamlit as st

from app.views.accounts import render_accounts_registry
from app.views.apply import render_apply_workflow
from app.views.history import render_history_audit
from app.views.overview import render_overview
from app.views.portfolio import render_portfolio
from app.views.results import render_allotment_results
from app.views.settings import render_settings_view
from bot.account_manager import AccountManager
from bot.cdsc_issue_scraper import CDSCIssueScraper
from bot.executor import IPOExecutor
from bot.history_manager import HistoryManager
from bot.ipo_result_checker import IPOResultChecker

# -------------------------------------------------------------
# Global Page Configuration & Modern SaaS Styling
# -------------------------------------------------------------
_brand_icon_path = root_dir / "assets" / "meroshare_autopilot.png"
_page_icon: str = str(_brand_icon_path) if _brand_icon_path.exists() else ":material/trending_up:"

st.set_page_config(
    page_title="Meroshare AutoPilot",
    page_icon=_page_icon,
    layout="wide",
    initial_sidebar_state="expanded",
)

st.html("""
<style>
/* Modern Financial SaaS Typography & Surface Elevation */
@import url('https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;500;600;700;800&family=JetBrains+Mono:wght@400;500;600&display=swap');

/* Main View Page Surface & Typography */
.stApp {
    background-color: #F8FAFC !important;
    color: #0F172A !important;
}

html, body, [class*="css"] {
    font-family: 'Plus Jakarta Sans', -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    letter-spacing: -0.01em;
}

/* Neutralize noisy inline code colors (BOIDs, usernames, tickers) */
.stApp code:not(pre code) {
    background-color: #F1F5F9 !important;
    color: #1E293B !important;
    border: 1px solid #E2E8F0 !important;
    border-radius: 6px !important;
    padding: 0.1em 0.42em !important;
    font-size: 0.86em !important;
    font-weight: 500 !important;
}

/* Crisp White Elevated Cards for Main View Page */
div[data-testid="stVerticalBlock"] > div[data-testid="stContainer"][border="true"],
div[data-testid="stContainer"][data-border="true"] {
    background: #FFFFFF !important;
    border: 1px solid #E2E8F0 !important;
    border-radius: 12px !important;
    box-shadow: 0 1px 3px 0 rgba(15, 23, 42, 0.04), 0 1px 2px -1px rgba(15, 23, 42, 0.03) !important;
    transition: border-color 0.2s ease, box-shadow 0.2s ease !important;
}

div[data-testid="stContainer"][data-border="true"]:hover {
    border-color: #CBD5E1 !important;
    box-shadow: 0 4px 12px -2px rgba(15, 23, 42, 0.06), 0 2px 4px -2px rgba(15, 23, 42, 0.04) !important;
}

/* Stat KPI Cards with Equal Height & Accent Top Bar */
div[data-testid="stMetric"] {
    background: #FFFFFF !important;
    border: 1px solid #E2E8F0 !important;
    border-top: 3px solid #2563EB !important;
    border-radius: 10px !important;
    padding: 0.95rem 1.2rem !important;
    box-shadow: 0 1px 3px rgba(15, 23, 42, 0.04) !important;
    height: 100% !important;
}

div[data-testid="stMetricValue"] {
    font-weight: 700 !important;
    color: #0F172A !important;
}

div[data-testid="stMetricLabel"] {
    font-weight: 600 !important;
    color: #64748B !important;
}

/* Primary Action Buttons (Enabled Only) */
button[kind="primary"]:not(:disabled),
button[data-testid="stBaseButton-primary"]:not(:disabled),
button[data-testid="stBaseButton-primaryFormSubmit"]:not(:disabled) {
    background: linear-gradient(135deg, #2563EB 0%, #1D4ED8 100%) !important;
    border: 1px solid #1D4ED8 !important;
    border-radius: 8px !important;
    font-weight: 600 !important;
    color: #FFFFFF !important;
    box-shadow: 0 2px 8px 0 rgba(37, 99, 235, 0.25) !important;
    transition: all 0.2s ease !important;
}

button[kind="primary"]:not(:disabled):hover,
button[data-testid="stBaseButton-primary"]:not(:disabled):hover,
button[data-testid="stBaseButton-primaryFormSubmit"]:not(:disabled):hover {
    background: linear-gradient(135deg, #1D4ED8 0%, #1E40AF 100%) !important;
    box-shadow: 0 4px 14px 0 rgba(37, 99, 235, 0.38) !important;
    transform: translateY(-1px) !important;
}

/* Secondary Action Buttons (Enabled Only) */
button[kind="secondary"]:not(:disabled),
button[data-testid="stBaseButton-secondary"]:not(:disabled),
button[data-testid="stBaseButton-secondaryFormSubmit"]:not(:disabled) {
    background: #FFFFFF !important;
    border: 1px solid #CBD5E1 !important;
    border-radius: 8px !important;
    font-weight: 500 !important;
    color: #1E293B !important;
    transition: all 0.2s ease !important;
}

button[kind="secondary"]:not(:disabled):hover,
button[data-testid="stBaseButton-secondary"]:not(:disabled):hover,
button[data-testid="stBaseButton-secondaryFormSubmit"]:not(:disabled):hover {
    background: #F8FAFC !important;
    border-color: #94A3B8 !important;
    color: #0F172A !important;
}

/* Clear Visual Distinction for Disabled Buttons */
button:disabled,
button[disabled],
button[kind="primary"]:disabled,
button[kind="secondary"]:disabled,
button[data-testid="stBaseButton-primary"]:disabled,
button[data-testid="stBaseButton-secondary"]:disabled {
    background: #F1F5F9 !important;
    border: 1px solid #E2E8F0 !important;
    color: #94A3B8 !important;
    box-shadow: none !important;
    transform: none !important;
    cursor: not-allowed !important;
    opacity: 0.78 !important;
}

/* Destructive Action Button (Factory Reset when enabled) */
.st-key-wipe_all_btn button:not(:disabled) {
    background: #FEF2F2 !important;
    border: 1px solid #FCA5A5 !important;
    color: #B91C1C !important;
    font-weight: 600 !important;
}

.st-key-wipe_all_btn button:not(:disabled):hover {
    background: #DC2626 !important;
    border-color: #DC2626 !important;
    color: #FFFFFF !important;
}

/* Clean Checkboxes & Radio Controls (Brand Blue, Crisp Unchecked Borders) */
div[data-testid="stCheckbox"] label,
div[data-testid="stRadio"] label {
    color: #0F172A !important;
    font-weight: 500 !important;
}

div[data-testid="stCheckbox"] label > span:first-child {
    border-color: #94A3B8 !important;
}

div[data-testid="stRadio"] label > div:first-child {
    border-color: #94A3B8 !important;
}

div[data-testid="stCheckbox"] input:checked + div,
div[data-testid="stCheckbox"] [aria-checked="true"] {
    accent-color: #2563EB !important;
}

/* Distinct Dark Midnight Navy Sidebar */
section[data-testid="stSidebar"] {
    border-right: 1px solid #1E293B !important;
    background: #0F172A !important;
}

section[data-testid="stSidebar"] p,
section[data-testid="stSidebar"] span,
section[data-testid="stSidebar"] label,
section[data-testid="stSidebar"] li {
    color: #E2E8F0;
}

section[data-testid="stSidebar"] hr {
    border-color: #1E293B !important;
}

section[data-testid="stSidebar"] a {
    color: #CBD5E1 !important;
    border-radius: 8px !important;
    transition: background-color 0.15s ease, color 0.15s ease !important;
}

section[data-testid="stSidebar"] a:hover {
    background-color: rgba(56, 189, 248, 0.10) !important;
    color: #FFFFFF !important;
}

section[data-testid="stSidebar"] a[aria-current="page"] {
    background-color: rgba(37, 99, 235, 0.24) !important;
    color: #FFFFFF !important;
    font-weight: 600 !important;
}

/* Slim Professional Scrollbars */
::-webkit-scrollbar {
    width: 6px;
    height: 6px;
}
::-webkit-scrollbar-track {
    background: #F8FAFC;
}
::-webkit-scrollbar-thumb {
    background: #CBD5E1;
    border-radius: 3px;
}
::-webkit-scrollbar-thumb:hover {
    background: #94A3B8;
}

/* Eliminate Streamlit's overlapping "Press Enter to submit form" helper text inside inputs */
div[data-testid="InputInstructions"],
div[data-testid="InputInstructions"] * {
    display: none !important;
    visibility: hidden !important;
    height: 0 !important;
    max-height: 0 !important;
    overflow: hidden !important;
    padding: 0 !important;
    margin: 0 !important;
}

/* Modal Dialog Backdrop & Clean Centered Elevation */
div[data-testid="stModal"] {
    background-color: rgba(15, 23, 42, 0.55) !important;
    backdrop-filter: blur(5px) !important;
    -webkit-backdrop-filter: blur(5px) !important;
    z-index: 1000010 !important;
}

div[data-testid="stModal"] > div[role="dialog"],
div[data-testid="stDialog"] > div[role="dialog"] {
    background-color: #FFFFFF !important;
    border: 1px solid #CBD5E1 !important;
    border-radius: 14px !important;
    box-shadow: 0 25px 50px -12px rgba(15, 23, 42, 0.25), 0 0 0 1px rgba(15, 23, 42, 0.05) !important;
    padding: 1.5rem !important;
}

/* Input Fields, Expanders, Dropdowns & File Uploaders — Bulletproof Light Surfaces */
div[data-testid="stWidgetLabel"] p,
div[data-testid="stWidgetLabel"] label,
.stApp label[data-testid="stWidgetLabel"] {
    color: #0F172A !important;
    font-weight: 500 !important;
}

div[data-testid="stExpander"] {
    background-color: #FFFFFF !important;
    border: 1px solid #E2E8F0 !important;
    border-radius: 10px !important;
    overflow: hidden !important;
}

div[data-testid="stExpander"] details {
    background-color: #FFFFFF !important;
    border: none !important;
}

div[data-testid="stExpander"] summary,
div[data-testid="stExpander"] summary:hover,
div[data-testid="stExpander"] summary:focus {
    background-color: #F8FAFC !important;
    color: #0F172A !important;
    border-bottom: 1px solid #E2E8F0 !important;
}

div[data-testid="stExpander"] summary p,
div[data-testid="stExpander"] summary span,
div[data-testid="stExpander"] summary svg {
    color: #0F172A !important;
    fill: #475569 !important;
}

div[data-testid="stExpanderDetails"] {
    background-color: #FFFFFF !important;
    color: #0F172A !important;
}

div[data-baseweb="input"],
div[data-baseweb="base-input"],
div[data-baseweb="select"] > div,
div[data-baseweb="textarea"] {
    background-color: #FFFFFF !important;
    border: 1px solid #CBD5E1 !important;
    border-radius: 8px !important;
    color: #0F172A !important;
}

div[data-baseweb="input"]:focus-within,
div[data-baseweb="base-input"]:focus-within,
div[data-baseweb="select"] > div:focus-within {
    border-color: #2563EB !important;
    box-shadow: 0 0 0 2px rgba(37, 99, 235, 0.14) !important;
}

div[data-baseweb="input"] input,
div[data-baseweb="base-input"] input,
div[data-baseweb="textarea"] textarea {
    color: #0F172A !important;
    background-color: #FFFFFF !important;
    -webkit-text-fill-color: #0F172A !important;
    font-size: 14px !important;
}

div[data-baseweb="input"] input::placeholder,
div[data-baseweb="base-input"] input::placeholder {
    color: #94A3B8 !important;
    -webkit-text-fill-color: #94A3B8 !important;
}

div[data-testid="stNumberInput"] button {
    background-color: #F8FAFC !important;
    color: #0F172A !important;
    border-left: 1px solid #E2E8F0 !important;
}

div[data-testid="stNumberInput"] button:hover {
    background-color: #EFF6FF !important;
    color: #1D4ED8 !important;
}

div[data-baseweb="select"] span,
div[data-baseweb="select"] div,
div[data-baseweb="select"] svg {
    color: #0F172A !important;
}

div[data-baseweb="popover"] ul[role="listbox"] {
    background-color: #FFFFFF !important;
    border: 1px solid #E2E8F0 !important;
    border-radius: 10px !important;
    box-shadow: 0 10px 25px -5px rgba(15, 23, 42, 0.12) !important;
}

div[data-baseweb="popover"] li[role="option"] {
    background-color: #FFFFFF !important;
    color: #0F172A !important;
}

div[data-baseweb="popover"] li[role="option"]:hover,
div[data-baseweb="popover"] li[aria-selected="true"] {
    background-color: #EFF6FF !important;
    color: #1D4ED8 !important;
}

section[data-testid="stFileUploaderDropzone"] {
    background-color: #F8FAFC !important;
    border: 1.5px dashed #CBD5E1 !important;
    border-radius: 10px !important;
    color: #0F172A !important;
}

section[data-testid="stFileUploaderDropzone"] small,
section[data-testid="stFileUploaderDropzone"] span {
    color: #475569 !important;
}

/* Form Container in Dialogs */
div[data-testid="stForm"] {
    border: none !important;
    padding: 0 !important;
    background: transparent !important;
}
</style>
""")


# -------------------------------------------------------------
# Cached Singletons
# -------------------------------------------------------------
@st.cache_resource
def get_account_manager() -> AccountManager:
    return AccountManager()


@st.cache_resource
def get_history_manager() -> HistoryManager:
    return HistoryManager()


@st.cache_resource
def get_cdsc_scraper() -> CDSCIssueScraper:
    return CDSCIssueScraper()


@st.cache_resource
def get_result_checker() -> IPOResultChecker:
    return IPOResultChecker()


@st.cache_resource
def get_executor() -> IPOExecutor:
    return IPOExecutor(mode="api", delay=0.2)


acc_mgr = get_account_manager()
history_mgr = get_history_manager()
cdsc_scraper = get_cdsc_scraper()
result_checker = get_result_checker()
executor = get_executor()


# -------------------------------------------------------------
# Page Wrapper Functions for st.navigation
# -------------------------------------------------------------
def view_overview() -> None:
    render_overview(acc_mgr, history_mgr, cdsc_scraper)


def view_apply() -> None:
    render_apply_workflow(acc_mgr, history_mgr, cdsc_scraper, executor)


def view_results() -> None:
    render_allotment_results(acc_mgr, result_checker, api_client=executor.api_client)


def view_portfolio() -> None:
    render_portfolio(acc_mgr, api_client=executor.api_client)


def view_accounts() -> None:
    render_accounts_registry(acc_mgr)


def view_history() -> None:
    render_history_audit(history_mgr)


def view_settings() -> None:
    render_settings_view()


# -------------------------------------------------------------
# Navigation Hierarchy (6 Clean Dedicated Pages)
# -------------------------------------------------------------
page_overview = st.Page(
    view_overview,
    title="Overview",
    icon=":material/space_dashboard:",
    default=True,
)
page_apply = st.Page(
    view_apply,
    title="Apply IPO",
    icon=":material/send:",
)
page_results = st.Page(
    view_results,
    title="Allotment results",
    icon=":material/verified:",
)
page_portfolio = st.Page(
    view_portfolio,
    title="My portfolio",
    icon=":material/account_balance_wallet:",
)
page_accounts = st.Page(
    view_accounts,
    title="Accounts",
    icon=":material/badge:",
)
page_history = st.Page(
    view_history,
    title="Run history",
    icon=":material/receipt_long:",
)
page_settings = st.Page(
    view_settings,
    title="Settings",
    icon=":material/settings:",
)

pg = st.navigation(
    {
        "Operations": [page_overview, page_apply, page_results, page_portfolio],
        "Management": [page_accounts, page_history, page_settings],
    }
)


# -------------------------------------------------------------
# Sidebar Header & Branding
# -------------------------------------------------------------
_brand_logo_html = (
    '<div style="background: linear-gradient(135deg, #2563EB, #38BDF8); width:38px; height:38px; '
    'border-radius:10px; display:flex; align-items:center; justify-content:center; '
    'box-shadow: 0 2px 12px rgba(56, 189, 248, 0.35); font-weight:800; color:#FFFFFF; font-size:15px;">MA</div>'
)
if _brand_icon_path.exists():
    try:
        _b64_logo = base64.b64encode(_brand_icon_path.read_bytes()).decode("ascii")
        _brand_logo_html = (
            f'<img src="data:image/png;base64,{_b64_logo}" alt="Meroshare AutoPilot" '
            'style="width:38px; height:38px; border-radius:10px; '
            'box-shadow: 0 2px 12px rgba(56, 189, 248, 0.35); display:block;" />'
        )
    except Exception:
        pass

with st.sidebar:
    st.html(f"""
    <div style="padding: 4px 0 8px 0;">
        <div style="display:flex; align-items:center; gap:10px;">
            {_brand_logo_html}
            <div>
                <div style="font-weight:700; font-size:15px; color:#F8FAFC; line-height:1.2;">Meroshare AutoPilot</div>
                <div style="display:flex; align-items:center; gap:5px; margin-top:3px;">
                    <span style="height:7px; width:7px; background-color:#10B981; border-radius:50%; display:inline-block; box-shadow:0 0 6px #10B981;"></span>
                    <span style="font-size:11px; font-weight:600; color:#94A3B8; text-transform:uppercase; letter-spacing:0.04em;">Gateway Ready</span>
                </div>
            </div>
        </div>
    </div>
    """)
    st.divider()


# Handle programmatic page switching if requested
if "nav_target" in st.session_state and st.session_state.nav_target:
    target = st.session_state.nav_target
    st.session_state.nav_target = None
    if target in ("Apply IPO", "Apply"):
        st.switch_page(page_apply)
    elif target in ("Accounts", "Registry"):
        st.switch_page(page_accounts)
    elif target in ("Overview", "Dashboard"):
        st.switch_page(page_overview)
    elif target in ("Allotment results", "Results"):
        st.switch_page(page_results)
    elif target in ("My Portfolio", "Portfolio"):
        st.switch_page(page_portfolio)
    elif target in ("Run history", "History"):
        st.switch_page(page_history)
    elif target in ("Settings", "Preferences"):
        st.switch_page(page_settings)


# Run active page
pg.run()


# -------------------------------------------------------------
# Single Professional Footer
# -------------------------------------------------------------
st.write("")
st.divider()
st.caption("Meroshare AutoPilot • Developed by Er. Sudeep Das • 2026")
