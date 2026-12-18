/**
 * Meroshare AutoPilot — CDSC Result Helper (Human-in-the-Loop)
 *
 * Assists checking multiple BOIDs on https://iporesult.cdsc.com.np/:
 *  1. User loads exported BOID CSV from Meroshare AutoPilot.
 *  2. User selects the company on CDSC's page once and clicks Start / Fill BOID.
 *  3. Helper fills #boid and focuses #userCaptcha so the user types the CAPTCHA and presses Enter.
 *  4. Helper passively records CDSC's /result/check JSON response (Allotted + kitta / Not Allotted)
 *     and automatically fills the next BOID. Invalid CAPTCHAs stay on the same BOID.
 *  5. User downloads the complete results CSV to import back into Meroshare AutoPilot.
 */
(function () {
  "use strict";

  if (document.getElementById("ap-cdsc-dock")) {
    return;
  }

  const STORAGE_KEY = "ap_cdsc_helper_state_v1";

  const state = {
    accounts: [], // { name, boid, bank, status, kitta, message }
    index: 0,
    running: false,
    collapsed: false,
    banner: {
      tone: "info",
      text: "Load your BOID CSV exported from Meroshare AutoPilot, select the company on CDSC, then click Start Queue.",
    },
  };

  function saveState() {
    try {
      localStorage.setItem(
        STORAGE_KEY,
        JSON.stringify({
          accounts: state.accounts,
          index: state.index,
          collapsed: state.collapsed,
        })
      );
    } catch (_e) {}
  }

  function loadState() {
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      if (!raw) return;
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed.accounts)) {
        state.accounts = parsed.accounts;
        state.index = Math.min(
          Math.max(Number(parsed.index) || 0, 0),
          Math.max(state.accounts.length - 1, 0)
        );
        state.collapsed = Boolean(parsed.collapsed);
        if (state.accounts.length > 0) {
          state.banner = {
            tone: "info",
            text: `Restored ${state.accounts.length} account(s). Select company on CDSC and click Fill / Resume.`,
          };
        }
      }
    } catch (_e) {}
  }

  function parseCsvLine(line) {
    const out = [];
    let cur = "";
    let inQuotes = false;
    for (let i = 0; i < line.length; i++) {
      const ch = line[i];
      if (ch === '"') {
        if (inQuotes && line[i + 1] === '"') {
          cur += '"';
          i++;
        } else {
          inQuotes = !inQuotes;
        }
      } else if (ch === "," && !inQuotes) {
        out.push(cur.trim());
        cur = "";
      } else {
        cur += ch;
      }
    }
    out.push(cur.trim());
    return out;
  }

  function parseCsvAccounts(text) {
    const lines = text
      .replace(/^\uFEFF/, "")
      .split(/\r?\n/)
      .map((l) => l.trim())
      .filter(Boolean);
    if (lines.length === 0) return [];

    const firstCols = parseCsvLine(lines[0]).map((c) => c.toLowerCase().replace(/\s+/g, "_"));
    let nameIdx = -1;
    let boidIdx = -1;
    let capIdx = -1;
    let userIdx = -1;
    let bankIdx = -1;
    let startRow = 0;

    const looksLikeHeader = firstCols.some((c) =>
      ["applicant", "name", "16-digit_boid", "boid", "capital_id", "username"].includes(c)
    );

    if (looksLikeHeader) {
      startRow = 1;
      firstCols.forEach((col, i) => {
        if (nameIdx < 0 && (col === "applicant" || col === "name" || col === "applicant_name")) nameIdx = i;
        if (boidIdx < 0 && col.includes("boid")) boidIdx = i;
        if (capIdx < 0 && (col === "capital_id" || col === "capitalid" || col === "dp_id")) capIdx = i;
        if (userIdx < 0 && (col === "username" || col === "demat")) userIdx = i;
        if (bankIdx < 0 && col.includes("bank")) bankIdx = i;
      });
    }

    const parsed = [];
    const seen = new Set();

    for (let r = startRow; r < lines.length; r++) {
      const cols = parseCsvLine(lines[r]);
      let boid = "";
      if (boidIdx >= 0 && cols[boidIdx]) {
        boid = cols[boidIdx].replace(/\D/g, "");
      } else if (capIdx >= 0 && userIdx >= 0 && cols[capIdx] && cols[userIdx]) {
        const cap = cols[capIdx].replace(/\D/g, "");
        const usr = cols[userIdx].replace(/\D/g, "").padStart(8, "0");
        boid = cap + usr;
      } else {
        // Fallback: find any 16-digit token in the row
        for (const cell of cols) {
          const digits = cell.replace(/\D/g, "");
          if (digits.length === 16) {
            boid = digits;
            break;
          }
        }
      }

      if (boid.length !== 16 || seen.has(boid)) continue;
      seen.add(boid);

      const name =
        (nameIdx >= 0 && cols[nameIdx]) ||
        (cols[0] && cols[0].replace(/\D/g, "") !== boid ? cols[0] : `Account #${parsed.length + 1}`);
      const bank = (bankIdx >= 0 && cols[bankIdx]) || "";

      parsed.push({
        name,
        boid,
        bank,
        status: "Pending",
        kitta: 0,
        message: "",
      });
    }
    return parsed;
  }

  function findBoidInput() {
    return (
      document.querySelector("#boid") ||
      document.querySelector("input[name='boid']") ||
      document.querySelector("input[formcontrolname='boid']") ||
      document.querySelector("input[placeholder*='BOID' i]")
    );
  }

  function findCaptchaInput() {
    return (
      document.querySelector("#userCaptcha") ||
      document.querySelector("input[name='userCaptcha']") ||
      document.querySelector("input[formcontrolname='userCaptcha']") ||
      document.querySelector("input[placeholder*='captcha' i]")
    );
  }

  function setAngularInputValue(el, value) {
    if (!el) return;
    const proto = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value");
    if (proto && proto.set) {
      proto.set.call(el, value);
    } else {
      el.value = value;
    }
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
    el.dispatchEvent(new Event("blur", { bubbles: true }));
  }

  function fillCurrentBoidAndFocusCaptcha() {
    if (state.accounts.length === 0) return;
    const acc = state.accounts[state.index];
    if (!acc) return;

    const boidEl = findBoidInput();
    if (!boidEl) {
      state.banner = {
        tone: "warn",
        text: "Could not find the BOID input box on this page. Make sure iporesult.cdsc.com.np has finished loading.",
      };
      render();
      return;
    }

    setAngularInputValue(boidEl, acc.boid);

    const capEl = findCaptchaInput();
    if (capEl) {
      setAngularInputValue(capEl, "");
      setTimeout(() => {
        capEl.focus();
        capEl.select();
      }, 60);
    }

    state.running = true;
    state.banner = {
      tone: "info",
      text: `Filled BOID for ${acc.name} (${state.index + 1}/${state.accounts.length}). Type the CAPTCHA and press Enter.`,
    };
    render();
  }

  function parseCdscPayload(payload) {
    const msg = String((payload && payload.message) || "").trim();
    const lower = msg.toLowerCase();
    const success = Boolean(payload && payload.success);

    if (lower.includes("captcha")) {
      return { kind: "CAPTCHA_ERROR", status: "Pending", kitta: 0, message: msg || "Invalid CAPTCHA" };
    }
    if (lower.includes("invalid boid") || lower.includes("invalid demat")) {
      return { kind: "FINAL", status: "Invalid BOID", kitta: 0, message: msg };
    }
    if (lower.includes("not allot") || lower.includes("not alloted") || lower.includes("sorry")) {
      return { kind: "FINAL", status: "Not Allotted", kitta: 0, message: msg || "Not Allotted" };
    }
    if (success || lower.includes("congrat") || lower.includes("allot")) {
      const m =
        msg.match(/(?:quantity|kitta|units?)\s*[:\-]?\s*(\d+)/i) ||
        msg.match(/(\d+)\s*(?:kitta|units?|shares?)/i);
      const kitta = m ? parseInt(m[1], 10) : 10;
      return { kind: "FINAL", status: "Allotted", kitta, message: msg || `Allotted ${kitta} Kitta` };
    }
    return { kind: "FINAL", status: "Checked", kitta: 0, message: msg || "Checked" };
  }

  function findNextPendingIndex(fromIdx) {
    for (let i = fromIdx + 1; i < state.accounts.length; i++) {
      if (state.accounts[i].status === "Pending") return i;
    }
    for (let i = 0; i < fromIdx; i++) {
      if (state.accounts[i].status === "Pending") return i;
    }
    return -1;
  }

  function handleCdscResponse(detail) {
    if (!detail || !detail.payload || state.accounts.length === 0) return;

    const parsed = parseCdscPayload(detail.payload);
    const boidEl = findBoidInput();
    const activeBoid = boidEl ? boidEl.value.replace(/\D/g, "") : "";

    let targetIdx = state.accounts.findIndex((a) => a.boid === activeBoid);
    if (targetIdx < 0) targetIdx = state.index;
    const acc = state.accounts[targetIdx];
    if (!acc) return;

    if (parsed.kind === "CAPTCHA_ERROR") {
      state.banner = {
        tone: "warn",
        text: `CAPTCHA did not match for ${acc.name}. Please re-enter the CAPTCHA and press Enter.`,
      };
      const capEl = findCaptchaInput();
      if (capEl) {
        setAngularInputValue(capEl, "");
        setTimeout(() => capEl.focus(), 80);
      }
      render();
      return;
    }

    acc.status = parsed.status;
    acc.kitta = parsed.kitta;
    acc.message = parsed.message;
    saveState();

    const nextIdx = findNextPendingIndex(targetIdx);
    if (nextIdx >= 0) {
      state.index = nextIdx;
      saveState();
      state.banner = {
        tone: parsed.status === "Allotted" ? "ok" : "info",
        text: `${acc.name}: ${parsed.status}${parsed.kitta ? ` (${parsed.kitta} Kitta)` : ""}. Loading next BOID...`,
      };
      render();
      setTimeout(() => {
        fillCurrentBoidAndFocusCaptcha();
      }, 450);
    } else {
      state.running = false;
      state.banner = {
        tone: "ok",
        text: `All ${state.accounts.length} account(s) checked! Click Download Results CSV below to save or import into Meroshare AutoPilot.`,
      };
      render();
    }
  }

  function csvEscape(val) {
    const s = String(val == null ? "" : val);
    return /[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  }

  function downloadResultsCsv() {
    if (state.accounts.length === 0) return;
    const header = ["Applicant", "BOID", "Status", "Allotted Kitta", "Server Message"];
    const lines = [header.join(",")];
    for (const a of state.accounts) {
      lines.push(
        [a.name, a.boid, a.status, a.kitta || 0, a.message || ""].map(csvEscape).join(",")
      );
    }
    const blob = new Blob([lines.join("\n")], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `cdsc_ipo_results_${new Date().toISOString().slice(0, 10)}.csv`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  }

  function escapeHtml(s) {
    return String(s || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  // Build Floating Dock
  const dock = document.createElement("div");
  dock.id = "ap-cdsc-dock";
  document.body.appendChild(dock);

  function render() {
    dock.className = state.collapsed ? "ap-collapsed" : "";

    const total = state.accounts.length;
    const checked = state.accounts.filter((a) => a.status !== "Pending").length;
    const allotted = state.accounts.filter((a) => a.status === "Allotted").length;
    const totalKitta = state.accounts.reduce((sum, a) => sum + (Number(a.kitta) || 0), 0);
    const cur = state.accounts[state.index];

    const rowsHtml = state.accounts
      .map((a, i) => {
        const pillClass =
          a.status === "Allotted"
            ? "ap-pill-allotted"
            : a.status === "Pending"
            ? "ap-pill-pending"
            : "ap-pill-not";
        const activeClass = i === state.index ? "ap-active-row" : "";
        return `
          <tr class="${activeClass}" data-ap-row="${i}" style="cursor:pointer;">
            <td>${i + 1}. ${escapeHtml(a.name)}</td>
            <td><span class="ap-pill ${pillClass}">${escapeHtml(a.status)}${a.kitta ? ` (${a.kitta})` : ""}</span></td>
          </tr>`;
      })
      .join("");

    dock.innerHTML = `
      <div class="ap-header">
        <div class="ap-brand">
          <span class="ap-dot"></span>
          <span>AutoPilot Result Helper</span>
        </div>
        <button type="button" class="ap-toggle-btn" id="ap-btn-collapse">${state.collapsed ? "Open" : "Minimize"}</button>
      </div>
      <div class="ap-body">
        <div class="ap-status-banner ap-${escapeHtml(state.banner.tone)}">${escapeHtml(state.banner.text)}</div>

        <div class="ap-card">
          <label class="ap-label" for="ap-csv-file">1. Load BOID CSV (from Meroshare AutoPilot)</label>
          <input type="file" id="ap-csv-file" class="ap-file-input" accept=".csv,.txt" />
        </div>

        ${
          total > 0
            ? `
          <div class="ap-kpis">
            <div class="ap-kpi"><div class="ap-kpi-label">Checked</div><div class="ap-kpi-val">${checked}/${total}</div></div>
            <div class="ap-kpi"><div class="ap-kpi-label">Allotted</div><div class="ap-kpi-val ap-green">${allotted}</div></div>
            <div class="ap-kpi"><div class="ap-kpi-label">Not Allot</div><div class="ap-kpi-val">${Math.max(checked - allotted, 0)}</div></div>
            <div class="ap-kpi"><div class="ap-kpi-label">Kitta</div><div class="ap-kpi-val ap-green">${totalKitta}</div></div>
          </div>

          <div class="ap-card">
            <span class="ap-label">Current Account (${state.index + 1} of ${total})</span>
            <div class="ap-current-name">${escapeHtml(cur ? cur.name : "")}</div>
            <div class="ap-current-boid">${escapeHtml(cur ? cur.boid : "")}</div>
            <div class="ap-row" style="margin-top:8px;">
              <button type="button" class="ap-btn ap-btn-primary" id="ap-btn-fill">${state.running ? "Re-fill BOID" : "Start Queue"}</button>
              <button type="button" class="ap-btn" id="ap-btn-prev" ${state.index <= 0 ? "disabled" : ""}>Prev</button>
              <button type="button" class="ap-btn" id="ap-btn-next" ${state.index >= total - 1 ? "disabled" : ""}>Next</button>
            </div>
          </div>

          <div class="ap-table-wrap">
            <table class="ap-table">
              <thead><tr><th>Applicant</th><th>Status</th></tr></thead>
              <tbody>${rowsHtml}</tbody>
            </table>
          </div>

          <div class="ap-row">
            <button type="button" class="ap-btn ap-btn-primary" id="ap-btn-download">Download Results CSV</button>
            <button type="button" class="ap-btn ap-btn-danger" id="ap-btn-clear">Clear</button>
          </div>
        `
            : ""
        }
      </div>
    `;

    // Bind events
    const btnCollapse = document.getElementById("ap-btn-collapse");
    if (btnCollapse) {
      btnCollapse.addEventListener("click", () => {
        state.collapsed = !state.collapsed;
        saveState();
        render();
      });
    }

    const fileInput = document.getElementById("ap-csv-file");
    if (fileInput) {
      fileInput.addEventListener("change", (ev) => {
        const file = ev.target.files && ev.target.files[0];
        if (!file) return;
        const reader = new FileReader();
        reader.onload = () => {
          const loaded = parseCsvAccounts(String(reader.result || ""));
          if (loaded.length === 0) {
            state.banner = {
              tone: "warn",
              text: "No valid 16-digit BOIDs found in that file. Export the BOID CSV from Meroshare AutoPilot.",
            };
          } else {
            state.accounts = loaded;
            state.index = 0;
            state.running = false;
            saveState();
            state.banner = {
              tone: "ok",
              text: `Loaded ${loaded.length} account(s). Select the company on CDSC's dropdown, then click Start Queue.`,
            };
          }
          render();
        };
        reader.readAsText(file);
      });
    }

    const btnFill = document.getElementById("ap-btn-fill");
    if (btnFill) {
      btnFill.addEventListener("click", () => fillCurrentBoidAndFocusCaptcha());
    }

    const btnPrev = document.getElementById("ap-btn-prev");
    if (btnPrev) {
      btnPrev.addEventListener("click", () => {
        state.index = Math.max(state.index - 1, 0);
        saveState();
        fillCurrentBoidAndFocusCaptcha();
      });
    }

    const btnNext = document.getElementById("ap-btn-next");
    if (btnNext) {
      btnNext.addEventListener("click", () => {
        state.index = Math.min(state.index + 1, state.accounts.length - 1);
        saveState();
        fillCurrentBoidAndFocusCaptcha();
      });
    }

    const btnDownload = document.getElementById("ap-btn-download");
    if (btnDownload) {
      btnDownload.addEventListener("click", () => downloadResultsCsv());
    }

    const btnClear = document.getElementById("ap-btn-clear");
    if (btnClear) {
      btnClear.addEventListener("click", () => {
        state.accounts = [];
        state.index = 0;
        state.running = false;
        localStorage.removeItem(STORAGE_KEY);
        state.banner = {
          tone: "info",
          text: "Cleared queue. Load a BOID CSV to start a new check.",
        };
        render();
      });
    }

    dock.querySelectorAll("tr[data-ap-row]").forEach((row) => {
      row.addEventListener("click", () => {
        const idx = Number(row.getAttribute("data-ap-row"));
        if (!Number.isNaN(idx) && idx >= 0 && idx < state.accounts.length) {
          state.index = idx;
          saveState();
          fillCurrentBoidAndFocusCaptcha();
        }
      });
    });
  }

  window.addEventListener("autopilot-cdsc-result", (ev) => {
    handleCdscResponse(ev.detail);
  });

  loadState();
  render();
})();
