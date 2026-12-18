"""Bulk IPO allotment results view for Meroshare AutoPilot."""

from __future__ import annotations

import csv
import io
import logging
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd
import streamlit as st

from bot.account_manager import AccountManager
from bot.api_client import MeroshareAPIClient
from bot.cooldown_manager import CooldownManager
from bot.executor import is_ip_cooldown_signal
from bot.ipo_result_checker import IPOResultChecker

logger = logging.getLogger(__name__)


def render_allotment_results(
    acc_mgr: AccountManager,
    result_checker: IPOResultChecker,
    api_client: Optional[MeroshareAPIClient] = None,
) -> None:
    """Render the bulk allotment results check view."""
    st.title("Allotment results")
    st.caption("Bulk verify IPO allotment outcomes across all registered accounts via official CDSC or direct Meroshare sessions.")

    accounts = acc_mgr.load_accounts()
    if not accounts:
        st.warning("No Demat accounts registered. Add accounts in the Accounts registry to check results.", icon=":material/warning:")
        if st.button("Go to accounts registry", type="primary", icon=":material/group:", width="content"):
            st.session_state.nav_target = "Accounts"
            st.rerun()
        return

    # Pre-render state updates to prevent StreamlitWidgetAlreadyInstantiatedError
    if st.session_state.pop("trigger_select_all_res", False):
        for i in range(len(accounts)):
            st.session_state[f"res_toggle_{i}"] = True
    elif st.session_state.pop("trigger_clear_all_res", False):
        for i in range(len(accounts)):
            st.session_state[f"res_toggle_{i}"] = False
    elif "retry_failed_accounts_indices" in st.session_state:
        retry_indices = set(st.session_state.pop("retry_failed_accounts_indices"))
        for i in range(len(accounts)):
            st.session_state[f"res_toggle_{i}"] = (i in retry_indices)

    # Initialize toggles if not yet set
    for i in range(len(accounts)):
        if f"res_toggle_{i}" not in st.session_state:
            st.session_state[f"res_toggle_{i}"] = True

    # Mode Selector: Automated Meroshare Direct (default, no popup browser/CAPTCHA)
    # vs Official CDSC Result Portal Manual BOID Assistant (instant on result day)
    engine_options = [
        "Meroshare Direct Portal (Automated — Zero CAPTCHA, no browser popup)",
        "Official CDSC Result Portal — iporesult.cdsc.com.np (Manual BOID Assistant, instant on result day)",
    ]
    if st.session_state.pop("switch_to_browser", False):
        st.session_state.res_engine_mode = engine_options[1]
    elif st.session_state.pop("switch_to_meroshare", False):
        st.session_state.res_engine_mode = engine_options[0]
    elif "res_engine_mode" not in st.session_state or st.session_state.res_engine_mode not in engine_options:
        st.session_state.res_engine_mode = engine_options[0]

    query_mode = st.radio(
        "Verification engine",
        options=engine_options,
        key="res_engine_mode",
        horizontal=True,
        help=(
            "Meroshare Direct checks your Demat Application Report automatically with zero CAPTCHA. "
            "Official CDSC Result Portal provides one-click access and copy-ready BOIDs for iporesult.cdsc.com.np."
        ),
    )
    is_manual_portal = "Manual BOID Assistant" in query_mode
    is_meroshare_mode = not is_manual_portal

    vault_health = acc_mgr.check_vault_health()
    if is_meroshare_mode and vault_health.get("cross_machine_locked"):
        col_warn, col_switch = st.columns([3, 1], vertical_alignment="center")
        with col_warn:
            st.warning(
                f"**Vault Machine-Lock Detected ({vault_health['failed_count']} accounts):** "
                "These credentials were encrypted with Windows DPAPI on another computer. Meroshare Direct Portal cannot log in without passwords.",
                icon=":material/lock_reset:",
            )
        with col_switch:
            if st.button("Open BOID Assistant", icon=":material/open_in_new:", width="stretch", key="dpapi_switch_browser_solver"):
                st.session_state.switch_to_browser = True
                st.rerun()

    if is_manual_portal:
        if "manual_cdsc_idx" not in st.session_state:
            st.session_state.manual_cdsc_idx = 0
        if "manual_cdsc_outcomes" not in st.session_state:
            st.session_state.manual_cdsc_outcomes = {}

        # Build normalized BOID list
        boid_entries: List[Dict[str, str]] = []
        for idx, acc in enumerate(accounts):
            uname = str(acc.get("username") or acc.get("Username") or "").strip()
            cap_id = str(acc.get("capital_id") or acc.get("capitalid") or acc.get("CapitalID") or "").strip()
            boid = str(acc.get("boid", "")).strip() or (
                f"{cap_id}{uname.zfill(8) if uname.isdigit() else uname}" if cap_id and uname else ""
            )
            boid_entries.append({
                "Applicant": str(acc.get("name", f"Account #{idx + 1}")),
                "BOID": boid,
                "Bank": str(acc.get("bank", "N/A")),
                "Kitta": str(acc.get("kitta", "10")),
            })

        total_boids = len(boid_entries)
        curr_idx = min(max(int(st.session_state.manual_cdsc_idx), 0), max(total_boids - 1, 0))
        st.session_state.manual_cdsc_idx = curr_idx
        outcomes: Dict[str, Dict[str, Any]] = st.session_state.manual_cdsc_outcomes

        with st.container(border=True):
            c_hdr, c_open = st.columns([3, 1.5], vertical_alignment="center")
            with c_hdr:
                st.markdown("### Official CDSC Result Portal (`iporesult.cdsc.com.np`)")
                st.caption(
                    "Use the bundled Chrome Helper inside your normal browser: it auto-fills each 16-digit BOID, "
                    "focuses the CAPTCHA box so you just type the code and press Enter, logs every outcome, and exports a CSV."
                )
            with c_open:
                st.link_button(
                    "Open iporesult.cdsc.com.np",
                    url="https://iporesult.cdsc.com.np/",
                    type="primary",
                    icon=":material/open_in_new:",
                    width="stretch",
                )

            # Locate bundled Chrome Helper folder path
            helper_candidates = [
                Path.cwd() / "cdsc-result-helper",
                Path(__file__).resolve().parent.parent.parent.parent / "cdsc-result-helper",
            ]
            helper_dir = next((p for p in helper_candidates if p.exists()), helper_candidates[0])

            # 1-Click Chrome Helper Export + Setup + Import
            boid_export_df = pd.DataFrame([
                {"Applicant": r["Applicant"], "16-Digit BOID": r["BOID"], "Bank": r["Bank"]}
                for r in boid_entries
            ])
            boid_csv_bytes = boid_export_df.to_csv(index=False).encode("utf-8")

            h_col1, h_col2 = st.columns([2, 2], vertical_alignment="center")
            with h_col1:
                st.download_button(
                    f"Download BOIDs for Chrome Helper ({total_boids} accounts)",
                    data=boid_csv_bytes,
                    file_name="boids_for_cdsc_helper.csv",
                    mime="text/csv",
                    icon=":material/download:",
                    width="stretch",
                    key="dl_boids_for_helper",
                )
            with h_col2:
                uploaded_res = st.file_uploader(
                    "Import Results CSV from Chrome Helper",
                    type=["csv"],
                    key="import_chrome_helper_csv",
                    label_visibility="collapsed",
                    help="Upload the cdsc_ipo_results_*.csv downloaded from the Chrome Helper to load all outcomes into the tally below.",
                )
                if uploaded_res is not None:
                    upload_sig = f"{uploaded_res.name}:{uploaded_res.size}"
                    if st.session_state.get("_last_helper_csv_sig") != upload_sig:
                        try:
                            raw_txt = uploaded_res.getvalue().decode("utf-8-sig")
                            imported_cnt = 0
                            for row_dict in csv.DictReader(io.StringIO(raw_txt)):
                                b_val = str(row_dict.get("BOID") or row_dict.get("16-Digit BOID") or "").strip()
                                st_val = str(row_dict.get("Status") or "").strip()
                                k_raw = str(row_dict.get("Allotted Kitta") or "0").strip()
                                k_val = int(k_raw) if k_raw.isdigit() else 0
                                if b_val and st_val and st_val.lower() not in ("pending", "pending check"):
                                    outcomes[b_val] = {"Status": st_val, "Kitta": k_val}
                                    imported_cnt += 1
                            st.session_state._last_helper_csv_sig = upload_sig
                            if imported_cnt > 0:
                                st.toast(f"Imported {imported_cnt} result(s) from Chrome Helper.", icon=":material/check_circle:")
                                st.rerun()
                        except Exception as exc:
                            st.error(f"Could not parse Chrome Helper CSV: {exc}", icon=":material/error:")

            with st.expander("How to install the Chrome Helper extension (one-time, 30 seconds)", expanded=False):
                st.markdown(
                    "1. Open **`chrome://extensions`** (or **`edge://extensions`**) in your browser.\n"
                    "2. Turn **ON** **Developer mode** (top-right corner).\n"
                    "3. Click **Load unpacked** and select this folder:"
                )
                st.code(str(helper_dir), language=None)
                st.caption(
                    "Then click 'Download BOIDs for Chrome Helper' above, open iporesult.cdsc.com.np, "
                    "load the CSV in the floating top-right panel, pick the IPO company, and click Start Queue."
                )

            # Live tally KPIs
            checked_cnt = len(outcomes)
            allot_cnt = sum(1 for v in outcomes.values() if v.get("Status") == "Allotted")
            not_allot_cnt = sum(1 for v in outcomes.values() if v.get("Status") == "Not Allotted")
            total_allot_kitta = sum(int(v.get("Kitta", 0)) for v in outcomes.values() if v.get("Status") == "Allotted")

            k1, k2, k3, k4 = st.columns(4)
            with k1:
                st.metric("Checked", f"{checked_cnt} / {total_boids}", border=True)
            with k2:
                st.metric("Allotted", allot_cnt, border=True)
            with k3:
                st.metric("Not allotted", not_allot_cnt, border=True)
            with k4:
                st.metric("Total kitta", f"{total_allot_kitta:,}", border=True)

            st.write("")
            curr = boid_entries[curr_idx]
            curr_boid = curr["BOID"]
            curr_kitta = int(curr["Kitta"]) if curr["Kitta"].isdigit() else 10
            curr_saved = outcomes.get(curr_boid, {}).get("Status", "Not checked yet")

            with st.container(border=True):
                q_top1, q_top2 = st.columns([3, 1], vertical_alignment="center")
                with q_top1:
                    st.markdown(f"#### Account {curr_idx + 1} of {total_boids}: {curr['Applicant']}")
                    st.caption(f"Bank: {curr['Bank']} · Current status: **{curr_saved}**")
                with q_top2:
                    allot_kitta_input = st.number_input(
                        "Allotted kitta",
                        min_value=10,
                        max_value=1000,
                        value=curr_kitta,
                        step=10,
                        key=f"manual_kitta_{curr_idx}",
                    )

                st.caption("Click the copy icon on the right to copy this 16-digit BOID:")
                st.code(curr_boid or "Missing BOID", language=None)

                b1, b2, b3, b4 = st.columns(4)
                with b1:
                    if st.button("Allotted", type="primary", icon=":material/check_circle:", width="stretch", key="mq_allotted"):
                        outcomes[curr_boid] = {"Status": "Allotted", "Kitta": int(allot_kitta_input)}
                        st.session_state.manual_cdsc_idx = min(curr_idx + 1, total_boids - 1)
                        st.rerun()
                with b2:
                    if st.button("Not allotted", icon=":material/cancel:", width="stretch", key="mq_not_allotted"):
                        outcomes[curr_boid] = {"Status": "Not Allotted", "Kitta": 0}
                        st.session_state.manual_cdsc_idx = min(curr_idx + 1, total_boids - 1)
                        st.rerun()
                with b3:
                    if st.button("Previous", icon=":material/arrow_back:", disabled=curr_idx == 0, width="stretch", key="mq_prev"):
                        st.session_state.manual_cdsc_idx = max(curr_idx - 1, 0)
                        st.rerun()
                with b4:
                    if st.button("Next", icon=":material/arrow_forward:", disabled=curr_idx >= total_boids - 1, width="stretch", key="mq_next"):
                        st.session_state.manual_cdsc_idx = min(curr_idx + 1, total_boids - 1)
                        st.rerun()

            st.write("")
            tracker_rows: List[Dict[str, Any]] = []
            for row in boid_entries:
                rec = outcomes.get(row["BOID"], {})
                tracker_rows.append({
                    "Applicant": row["Applicant"],
                    "16-Digit BOID": row["BOID"],
                    "Bank": row["Bank"],
                    "Status": rec.get("Status", "Pending check"),
                    "Allotted Kitta": rec.get("Kitta", 0),
                })

            st.dataframe(pd.DataFrame(tracker_rows), width="stretch", hide_index=True)

            csv_boids = pd.DataFrame(tracker_rows).to_csv(index=False).encode("utf-8")
            c_dl, c_rst, _ = st.columns([1.8, 1.4, 2])
            with c_dl:
                st.download_button(
                    "Export results / BOIDs (CSV)",
                    data=csv_boids,
                    file_name="cdsc_allotment_results.csv",
                    mime="text/csv",
                    icon=":material/download:",
                    width="stretch",
                )
            with c_rst:
                if st.button("Reset session tally", icon=":material/restart_alt:", disabled=checked_cnt == 0, width="stretch"):
                    st.session_state.manual_cdsc_outcomes = {}
                    st.session_state.manual_cdsc_idx = 0
                    st.rerun()
        return

    # 1. Company Selection (use real Meroshare companyShareIds when in Meroshare Direct mode)
    direct_client_for_list = api_client or MeroshareAPIClient()
    if is_meroshare_mode:
        if not st.session_state.get("meroshare_result_companies"):
            with st.spinner("Loading your applied companies directly from Meroshare..."):
                ok_m, msg_m, m_comps = result_checker.get_meroshare_companies(direct_client_for_list, accounts)
                if ok_m and m_comps:
                    st.session_state.meroshare_result_companies = m_comps
                    st.session_state.meroshare_result_companies_msg = msg_m
        companies = st.session_state.get("meroshare_result_companies") or []
        comp_msg = st.session_state.get("meroshare_result_companies_msg", "")
        if not companies:
            if not st.session_state.get("result_companies"):
                with st.spinner("Loading allotment companies from CDSC..."):
                    ok, msg, comps = result_checker.get_company_list()
                    if comps:
                        st.session_state.result_companies = comps
                        st.session_state.result_companies_msg = msg
            companies = st.session_state.get("result_companies", [])
            comp_msg = st.session_state.get("result_companies_msg", "")
    else:
        if not st.session_state.get("result_companies"):
            with st.spinner("Loading allotment companies from CDSC..."):
                ok, msg, comps = result_checker.get_company_list()
                if comps:
                    st.session_state.result_companies = comps
                    st.session_state.result_companies_msg = msg
        companies = st.session_state.get("result_companies", [])
        comp_msg = st.session_state.get("result_companies_msg", "")

    with st.container(border=True):
        st.markdown("### Step 1: Select allotment issue")

        is_waf = getattr(result_checker, "is_waf_active", False) or "WAF" in comp_msg
        if is_waf:
            st.caption("Company list loaded from verified allotment database. Meroshare Direct Portal checks your Demat Application Report directly.")

        entry_method = st.radio(
            "Selection method",
            options=["Select from published company list", "Enter manual Company Share ID"],
            horizontal=True,
            label_visibility="collapsed",
        )

        selected_comp_id: Optional[int] = None
        selected_comp_name: str = ""

        if entry_method == "Select from published company list":
            c_sel, c_refresh = st.columns([4, 1], vertical_alignment="bottom")
            with c_sel:
                comp_options = {f"{c.get('name', 'Unknown')} (ID: {c.get('id')})": c.get("id") for c in companies}
                selected_label = st.selectbox(
                    "Company with published allotment",
                    options=list(comp_options.keys()) if comp_options else ["No companies available"],
                    help="Select the company whose IPO allotment was published by CDSC.",
                )
                selected_comp_id = comp_options.get(selected_label)
                # Extract clean company name without the trailing (ID: ...)
                selected_comp_name = selected_label.split(" (ID:")[0] if selected_label else ""
            with c_refresh:
                if st.button("Refresh list", icon=":material/refresh:", width="stretch"):
                    with st.spinner("Refreshing company list..."):
                        if is_meroshare_mode:
                            ok_m, msg_m, m_comps = result_checker.get_meroshare_companies(direct_client_for_list, accounts)
                            if ok_m and m_comps:
                                st.session_state.meroshare_result_companies = m_comps
                                st.session_state.meroshare_result_companies_msg = msg_m
                        else:
                            ok, msg, comps = result_checker.get_company_list(force_refresh=True)
                            if comps:
                                st.session_state.result_companies = comps
                                st.session_state.result_companies_msg = msg
                    st.rerun()
        else:
            c_id, c_name = st.columns([1.5, 3.5], vertical_alignment="bottom")
            with c_id:
                manual_id = st.number_input("Company Share ID", min_value=1, max_value=99999, value=398, step=1)
                selected_comp_id = int(manual_id)
            with c_name:
                manual_name = st.text_input("Company Name (optional)", value="Custom Issue")
                selected_comp_name = manual_name.strip() or f"Company ID {manual_id}"

    # 2. Select Accounts
    with st.container(border=True):
        st.markdown("### Step 2: Select Demat accounts")
        st.caption("Choose which registered accounts to query for allotment outcomes.")

        ctrl_col1, ctrl_col2, ctrl_col3 = st.columns([3, 1, 1], vertical_alignment="center")
        with ctrl_col1:
            st.caption(f"{len(accounts)} accounts registered in Demat vault")
        with ctrl_col2:
            if st.button("Select all", key="btn_sel_all_res", icon=":material/select_all:", width="stretch"):
                st.session_state.trigger_select_all_res = True
                st.rerun()
        with ctrl_col3:
            if st.button("Clear all", key="btn_clr_all_res", icon=":material/deselect:", width="stretch"):
                st.session_state.trigger_clear_all_res = True
                st.rerun()

        selected_accounts: List[Dict[str, Any]] = []
        for idx, acc in enumerate(accounts):
            uname = str(acc.get("username") or acc.get("Username") or "").strip()
            cap_id = str(acc.get("capital_id") or acc.get("capitalid") or acc.get("CapitalID") or "").strip()
            boid = str(acc.get("boid", "")).strip() or (f"{cap_id}{uname.zfill(8) if uname.isdigit() else uname}" if cap_id and uname else "")
            name = acc.get("name", f"Account #{idx+1}")
            bank = acc.get("bank", "N/A")

            c_chk, c_info = st.columns([0.25, 4.75], vertical_alignment="center")
            with c_chk:
                is_checked = st.checkbox(
                    "Include",
                    key=f"res_toggle_{idx}",
                    label_visibility="collapsed",
                )
            with c_info:
                st.markdown(f"**{name}** · BOID: `{boid}` · Bank: {bank}")

            if is_checked and boid:
                entry = dict(acc)
                entry["boid"] = boid
                entry["name"] = name
                selected_accounts.append(entry)

    # 3. Execution & Operational Verification
    st.write("")
    cooldown_mgr = CooldownManager()
    is_cooled, cool_info = cooldown_mgr.is_cooldown_active()

    if is_meroshare_mode and is_cooled:
        rem_str = cooldown_mgr.format_time_remaining()
        st.error(
            f"**CDSC access temporarily limited**\n\n"
            f"CDSC temporarily blocked automated requests from this network. Direct Demat verification is paused to prevent prolonging the restriction.\n\n"
            f"• **Lockout Status**: `{rem_str}`\n"
            f"• **Reason**: {cool_info.get('reason', 'CDSC Firewall temporary IP cooldown')}\n\n"
            f"Wait for the restriction to expire, test one account manually, or switch to **CDSC IPO Result Portal** above for public verification without login.",
            icon=":material/lock_clock:",
        )
        c_ov1, c_ov2 = st.columns([3, 2], vertical_alignment="center")
        with c_ov1:
            st.caption("Do not retry repeatedly; this can extend the cooldown.")
        with c_ov2:
            if st.button("I have verified portal is available (Override)", key="results_cdsc_cooldown_override", width="stretch"):
                cooldown_mgr.clear_cooldown()
                st.rerun()

    can_check = bool(selected_comp_id) and len(selected_accounts) > 0 and (not is_cooled or not is_meroshare_mode)

    col_btn, _ = st.columns([2, 3])
    with col_btn:
        btn_clicked = st.button(
            f"Check allotment ({len(selected_accounts)} accounts)",
            icon=":material/verified:",
            disabled=not can_check,
            type="primary",
            width="stretch",
        )
    trigger_auto = st.session_state.pop("trigger_auto_check", False)
    start_check = btn_clicked or trigger_auto

    if start_check:
        results_list: List[Dict[str, Any]] = []
        prog_bar = st.progress(0, text="Initializing allotment verification...")
        total_accs = len(selected_accounts)
        direct_client = api_client or MeroshareAPIClient()

        session_ctx = direct_client.browser_session()
        if session_ctx is not None:
            session_ctx.__enter__()
        try:
            for idx, acc in enumerate(selected_accounts, start=1):
                name = acc["name"]
                boid = acc["boid"]
                prog_pct = int(((idx - 1) / total_accs) * 100)
                prog_bar.progress(prog_pct, text=f"Querying {name} ({idx}/{total_accs})...")

                if selected_comp_id is None:
                    continue

                res_info = result_checker.check_via_meroshare(
                    direct_client,
                    acc,
                    int(selected_comp_id),
                    company_name=selected_comp_name,
                )

                allotted = bool(res_info.get("allotted", False))
                kitta = int(res_info.get("kitta", 0))
                msg = str(res_info.get("message", ""))
                status_code = str(res_info.get("status", ""))

                is_cooldown_hit = is_ip_cooldown_signal(status_code, msg)

                # Canonical UI status
                if allotted:
                    status_label = "Allotted"
                elif is_cooldown_hit:
                    status_label = "IP Cooldown"
                elif status_code == "WAF_BLOCKED" or "WAF" in msg:
                    status_label = "WAF Blocked"
                elif "INVALID" in status_code or "Invalid BOID" in msg:
                    status_label = "Invalid BOID"
                elif status_code == "ACCOUNT_EXPIRED":
                    status_label = "Account Expired"
                elif status_code == "PASSWORD_EXPIRED":
                    status_label = "Password Expired"
                elif status_code == "NOT_APPLIED":
                    status_label = "Not Applied"
                elif status_code == "PENDING":
                    status_label = "Pending (Bank Sync)"
                elif (
                    "not allotted" in msg.lower()
                    or "not alloted" in msg.lower()
                    or "sorry" in msg.lower()
                    or status_code == "NOT_ALLOTTED"
                ):
                    status_label = "Not Allotted"
                else:
                    status_label = status_code.replace("_", " ").title() or "Checked"

                results_list.append({
                    "Applicant": name,
                    "BOID": boid,
                    "Status": status_label,
                    "Allotted Kitta": kitta if allotted else 0,
                    "Message": msg,
                    "raw_account": acc,
                })

                # Circuit breaker on first IP cooldown response
                if is_cooldown_hit:
                    cooldown_mgr.record_cooldown(reason=msg, duration_minutes=15)
                    for rem_idx in range(idx + 1, total_accs + 1):
                        rem_acc = selected_accounts[rem_idx - 1]
                        rem_name = rem_acc["name"]
                        rem_boid = rem_acc["boid"]
                        results_list.append({
                            "Applicant": rem_name,
                            "BOID": rem_boid,
                            "Status": "Deferred (Cooldown)",
                            "Allotted Kitta": 0,
                            "Message": "CDSC temporarily blocked this IP. Remaining accounts were not attempted.",
                            "raw_account": rem_acc,
                        })
                    break

                if idx < total_accs:
                    time.sleep(1.8)
        finally:
            if session_ctx is not None:
                try:
                    session_ctx.__exit__(None, None, None)
                except Exception:
                    pass

        prog_bar.progress(100, text="Verification complete.")
        st.session_state.last_check_results = results_list
        st.session_state.last_check_company = selected_comp_name
        st.session_state.last_check_comp_id = selected_comp_id

    # Display Results Dashboard if available
    check_results: Optional[List[Dict[str, Any]]] = st.session_state.get("last_check_results")
    if check_results:
        st.write("")
        st.markdown(f"### Results for **{st.session_state.get('last_check_company', 'Selected Issue')}**")

        allotted_count = sum(1 for r in check_results if r["Status"] == "Allotted")
        blocked_count = sum(1 for r in check_results if r["Status"] in ("WAF Blocked", "Invalid BOID", "Failed", "Auth Failed", "IP Cooldown", "Deferred (Cooldown)"))
        total_kitta = sum(int(r.get("Allotted Kitta", 0)) for r in check_results)
        total_checked = len(check_results)
        success_rate = (allotted_count / total_checked * 100) if total_checked > 0 else 0

        # Summary KPI Cards
        k1, k2, k3, k4 = st.columns(4)
        with k1:
            st.metric("Total checked", total_checked, border=True)
        with k2:
            st.metric("Allotted accounts", allotted_count, border=True)
        with k3:
            st.metric("Total shares allotted", f"{total_kitta} Kitta", border=True)
        with k4:
            st.metric("Allotment rate", f"{success_rate:.1f}%", border=True)

        # Clear IP Cooldown or Pending Bank Sync guidance
        pending_count = sum(1 for r in check_results if "pending" in str(r.get("Status", "")).lower())
        if any("cooldown" in str(r.get("Status", "")).lower() for r in check_results):
            st.error(
                "**CDSC access temporarily limited**\n\n"
                "No accounts were retried after the first firewall rejection to prevent extending the restriction. "
                "Wait for the restriction to expire, then test one account manually on the official Meroshare portal.",
                icon=":material/shield:",
            )
        elif pending_count > 0:
            c_pend_info, c_pend_btn = st.columns([3, 1.5], vertical_alignment="center")
            with c_pend_info:
                st.info(
                    f"**{pending_count} account(s) are awaiting Meroshare bank settlement (`Pending (Bank Sync)`).** "
                    "Meroshare updates `Allotted` / `Not Allotted` 1–2 days after CDSC publishes results. "
                    "For instant result-day checking, open the official CDSC Result Portal in your browser.",
                    icon=":material/schedule:",
                )
            with c_pend_btn:
                st.link_button(
                    "Open iporesult.cdsc.com.np",
                    url="https://iporesult.cdsc.com.np/",
                    type="primary",
                    icon=":material/open_in_new:",
                    width="stretch",
                )
        elif blocked_count > 0 and any(r["Status"] == "WAF Blocked" for r in check_results):
            c_warn, c_switch = st.columns([3, 1.5], vertical_alignment="center")
            with c_warn:
                st.warning(
                    f"**CDSC WAF restriction detected for {blocked_count} queries.** "
                    "Switch to the Official CDSC Result Portal in your normal browser for manual lookup.",
                    icon=":material/warning:",
                )
            with c_switch:
                st.link_button(
                    "Open iporesult.cdsc.com.np",
                    url="https://iporesult.cdsc.com.np/",
                    type="primary",
                    icon=":material/open_in_new:",
                    width="stretch",
                )

        st.write("")

        # Filter & Search & Masking Controls
        c_filter, c_search, c_mask = st.columns([2, 2, 1], vertical_alignment="bottom")
        with c_filter:
            filter_status = st.segmented_control(
                "Filter outcome",
                options=["All", "Allotted only", "Not Allotted only", "Issues / Blocked"],
                default="All",
            )
        with c_search:
            search_query = st.text_input("Search applicant or BOID", placeholder="Filter by name or number...")
        with c_mask:
            mask_boid_opt = st.checkbox("Mask BOID", value=True)

        # Filter rows
        rows_to_display: List[Dict[str, Any]] = []
        for r in check_results:
            status = r["Status"]
            if filter_status == "Allotted only" and status != "Allotted":
                continue
            if filter_status == "Not Allotted only" and status != "Not Allotted":
                continue
            if filter_status == "Issues / Blocked" and status in ("Allotted", "Not Allotted"):
                continue

            disp_boid = str(r["BOID"])
            applicant = str(r["Applicant"])

            if search_query:
                sq = search_query.lower()
                if sq not in applicant.lower() and sq not in disp_boid.lower():
                    continue

            if mask_boid_opt and len(disp_boid) >= 16:
                disp_boid = f"{disp_boid[:8]}••••{disp_boid[-4:]}"

            rows_to_display.append({
                "Applicant": applicant,
                "BOID": disp_boid,
                "Status": status,
                "Allotted Kitta": f"{r['Allotted Kitta']} Kitta" if r["Allotted Kitta"] > 0 else "0",
                "Server message": r["Message"],
            })

        df = pd.DataFrame(rows_to_display)
        st.dataframe(df, width="stretch", hide_index=True)

        # Action Buttons: Export & Retry
        c_exp, c_retry = st.columns([1, 1])
        with c_exp:
            export_df = pd.DataFrame([
                {
                    "Applicant": r["Applicant"],
                    "BOID": r["BOID"],
                    "Status": r["Status"],
                    "Allotted Kitta": r["Allotted Kitta"],
                    "Server Message": r["Message"],
                }
                for r in check_results
            ])
            csv_data = export_df.to_csv(index=False).encode("utf-8")
            st.download_button(
                "Export results to CSV",
                data=csv_data,
                file_name=f"allotment_results_{st.session_state.get('last_check_company', 'ipo')}.csv",
                mime="text/csv",
                icon=":material/download:",
                width="stretch",
            )
        with c_retry:
            if blocked_count > 0:
                if st.button("Retry failed / blocked accounts", icon=":material/replay:", width="stretch"):
                    failed_boids = {
                        str(r.get("BOID", "")).strip()
                        for r in check_results
                        if r["Status"] not in ("Allotted", "Not Allotted", "Not Applied", "Pending", "Pending (Bank Sync)")
                    }
                    retry_target_indices: List[int] = []
                    for orig_i, orig_acc in enumerate(accounts):
                        o_cap = str(orig_acc.get("capital_id") or orig_acc.get("capitalid") or orig_acc.get("CapitalID") or "").strip()
                        o_usr = str(orig_acc.get("username") or orig_acc.get("Username") or "").strip()
                        o_boid = str(orig_acc.get("boid", "")).strip() or (f"{o_cap}{o_usr.zfill(8) if o_usr.isdigit() else o_usr}" if o_cap and o_usr else "")
                        if o_boid in failed_boids:
                            retry_target_indices.append(orig_i)
                    st.session_state.retry_failed_accounts_indices = retry_target_indices
                    st.session_state.trigger_auto_check = True
                    st.rerun()
