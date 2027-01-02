    const { esc, fmtBytes, fmtEndsText, fmtDuration, showToast } = window.TgUI;
    let overviewData = null;
    let activeTab = "channels";
    let plOffset = 0;
    let plAuto = false;
    let plRangesOpen = false;
    let plLastRanges = [];
    let logMode = "all";
    let logPage = 0;
    let logAuto = false;
    const SEEK_COOLDOWN_MS = 15000;
    const chSeekCooldownUntil = new Map();
    const chSeekOptimistic = new Map();
    let activeSeekDrag = null;
    let seekConfirmEnabled = localStorage.getItem("tgstream.seekConfirm") !== "0";

    function syncSeekConfirmBtn() {
      const btn = document.getElementById("seek-confirm-btn");
      if (!btn) return;
      const state = btn.querySelector(".seek-confirm-state");
      btn.classList.toggle("is-enabled", seekConfirmEnabled);
      btn.classList.toggle("is-disabled", !seekConfirmEnabled);
      btn.setAttribute("aria-pressed", String(seekConfirmEnabled));
      btn.setAttribute("aria-label", `Seek confirmation ${seekConfirmEnabled ? "on" : "off"}`);
      btn.title = seekConfirmEnabled ? "Ask before seeking" : "Seek immediately without confirmation";
      if (state) state.textContent = seekConfirmEnabled ? "ON" : "OFF";
    }

    function toggleSeekConfirm() {
      seekConfirmEnabled = !seekConfirmEnabled;
      try { localStorage.setItem("tgstream.seekConfirm", seekConfirmEnabled ? "1" : "0"); } catch (_) {}
      syncSeekConfirmBtn();
      showToast(seekConfirmEnabled
        ? "Seek confirmation enabled (asks before seeking)"
        : "Seek confirmation disabled (seeks immediately)");
    }

    syncSeekConfirmBtn();

    TgUI.initTheme("theme-btn");

    function syncTopbarHeight() {
      const tb = document.querySelector(".topbar");
      if (!tb) return;
      const h = Math.ceil(tb.getBoundingClientRect().height);
      if (h > 0) {
        document.documentElement.style.setProperty("--topbar-h", `${h}px`);
      }
    }
    syncTopbarHeight();
    const topbarEl = document.querySelector(".topbar");
    if (topbarEl && typeof ResizeObserver !== "undefined") {
      new ResizeObserver(syncTopbarHeight).observe(topbarEl);
    }
    window.addEventListener("resize", syncTopbarHeight, { passive: true });

    let restartChallengeId = "";
    let restartExpiresAt = 0;
    let restartCountdownTimer = null;

    function openRestartModal() {
      const modal = document.getElementById("restart-modal");
      if (!modal) return;
      restartChallengeId = "";
      restartExpiresAt = 0;
      if (restartCountdownTimer) { clearInterval(restartCountdownTimer); restartCountdownTimer = null; }
      document.getElementById("restart-step-1").style.display = "flex";
      document.getElementById("restart-step-2").style.display = "none";
      document.getElementById("restart-step-3").style.display = "none";
      const codeInput = document.getElementById("restart-code-input");
      if (codeInput) codeInput.value = "";
      const statusEl = document.getElementById("restart-status-msg");
      if (statusEl) { statusEl.textContent = ""; statusEl.style.color = ""; }
      modal.classList.add("open");
    }

    function closeRestartModal() {
      const modal = document.getElementById("restart-modal");
      if (modal) modal.classList.remove("open");
      if (restartCountdownTimer) { clearInterval(restartCountdownTimer); restartCountdownTimer = null; }
    }

    function _updateRestartCountdown() {
      const statusEl = document.getElementById("restart-status-msg");
      if (!statusEl || !restartExpiresAt) return;
      const rem = Math.max(0, Math.ceil((restartExpiresAt - Date.now()) / 1000));
      if (rem <= 0) {
        statusEl.innerHTML = `${TgUI.icon("hourglass-half")} Verification code expired. Click Resend.`;
        statusEl.style.color = "var(--amber)";
        if (restartCountdownTimer) { clearInterval(restartCountdownTimer); restartCountdownTimer = null; }
        return;
      }
      const m = Math.floor(rem / 60);
      const s = String(rem % 60).padStart(2, "0");
      if (!statusEl.dataset.hasError) {
        statusEl.innerHTML = `${TgUI.icon("hourglass-half")} Codes sent to Owner on Telegram (${m}:${s} remaining)`;
        statusEl.style.color = "";
      }
    }

    async function requestRestartCodes(btn) {
      const statusEl = document.getElementById("restart-status-msg");
      const run = async () => {
        const res = await api("/api/v1/admin/restart/request", { method: "POST" });
        restartChallengeId = res.challenge_id || "";
        restartExpiresAt = Date.now() + (Number(res.expires_in || 180) * 1000);
        document.getElementById("restart-step-1").style.display = "none";
        document.getElementById("restart-step-2").style.display = "flex";
        document.getElementById("restart-step-3").style.display = "none";
        if (statusEl) { delete statusEl.dataset.hasError; }
        _updateRestartCountdown();
        if (restartCountdownTimer) clearInterval(restartCountdownTimer);
        restartCountdownTimer = setInterval(_updateRestartCountdown, 1000);
        const inp = document.getElementById("restart-code-input");
        if (inp) { inp.value = ""; inp.focus(); }
        showToast("4+4 verification codes sent to Owner on Telegram", "info");
      };
      try {
        if (btn && typeof withBtnLoading === "function") await withBtnLoading(btn, run);
        else await run();
      } catch (e) {
        showToast(e.message, "error");
      }
    }

    async function confirmRestartCodes(btn) {
      const inp = document.getElementById("restart-code-input");
      const statusEl = document.getElementById("restart-status-msg");
      const code = (inp ? inp.value : "").replace(/[\s-]+/g, "");
      if (!/^\d{8}$/.test(code)) {
        if (statusEl) {
          statusEl.dataset.hasError = "1";
          statusEl.textContent = "Enter all 8 digits (Main Bot 4 digits + Helper Bot 4 digits).";
          statusEl.style.color = "var(--danger)";
        }
        if (inp) inp.focus();
        return;
      }
      const run = async () => {
        await api("/api/v1/admin/restart/confirm", {
          method: "POST",
          body: JSON.stringify({ challenge_id: restartChallengeId, code }),
        });
        if (restartCountdownTimer) { clearInterval(restartCountdownTimer); restartCountdownTimer = null; }
        document.getElementById("restart-step-1").style.display = "none";
        document.getElementById("restart-step-2").style.display = "none";
        document.getElementById("restart-step-3").style.display = "flex";
        showToast("Application restarting", "warning");
        setTimeout(pollRestartReconnect, 2500);
      };
      try {
        if (btn && typeof withBtnLoading === "function") await withBtnLoading(btn, run);
        else await run();
      } catch (e) {
        if (statusEl) {
          statusEl.dataset.hasError = "1";
          statusEl.textContent = e.message;
          statusEl.style.color = "var(--danger)";
        }
        showToast(e.message, "error");
      }
    }

    async function pollRestartReconnect(attempt = 0) {
      const msgEl = document.getElementById("restart-reconnect-msg");
      if (attempt > 30) {
        if (msgEl) msgEl.textContent = "Restart is taking longer than expected. Reload the page manually.";
        return;
      }
      try {
        const res = await fetch("/api/v1/admin/overview", { credentials: "same-origin" });
        if (res.ok) {
          closeRestartModal();
          showToast("Application restarted", "success");
          await refreshAll(false);
          return;
        }
      } catch (_) {}
      setTimeout(() => pollRestartReconnect(attempt + 1), 2000);
    }

    // Keyboard shortcuts
    document.addEventListener("keydown", (e) => {
      if (e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA" || e.target.isContentEditable) return;
      const key = e.key.toLowerCase();
      if (key === "r") { e.preventDefault(); refreshAll(true); }
      else if (key === "s") { e.preventDefault(); switchTab("playlists", document.querySelector('[data-tab="playlists"]')); }
      else if (key === "w") { e.preventDefault(); switchTab("workers", document.querySelector('[data-tab="workers"]')); }
      else if (key === "l") { e.preventDefault(); switchTab("logs", document.querySelector('[data-tab="logs"]')); }
      else if (key === "c") { e.preventDefault(); switchTab("channels", document.querySelector('[data-tab="channels"]')); }
      else if (key === "escape") { const modal = document.querySelector(".modal-backdrop.open, #jump-modal, .theme-menu.open"); if (modal) modal.classList.remove("open"); }
    });

    function copyText(text, label = "URL") {
      TgUI.copyText(text, { label });
    }

    async function api(url, opts = {}) {
      const res = await fetch(url, {
        credentials: "same-origin",
        headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
        ...opts
      });
      if (res.status === 401) {
        location.replace("/admin");
        throw new Error("Session expired");
      }
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || "Request failed");
      return data;
    }

    async function logout() {
      await fetch("/api/v1/admin/logout", { method: "POST", credentials: "same-origin" });
      location.replace("/admin");
    }

    const VALID_TABS = new Set(["channels", "playlists", "workers", "logs", "setup"]);

    function switchTab(tab, btn) {
      if (!VALID_TABS.has(tab)) tab = "channels";
      activeTab = tab;
      document.querySelectorAll(".tab-btn").forEach(b => b.classList.remove("active"));
      document.querySelectorAll(".panel-section").forEach(s => s.classList.remove("active"));
      const targetBtn = btn || document.querySelector(`.tab-btn[data-tab="${tab}"]`);
      if (targetBtn) targetBtn.classList.add("active");
      document.getElementById("tab-" + tab)?.classList.add("active");
      try { sessionStorage.setItem("tgstream.adminTab", tab); } catch (_) {}
      if (location.hash !== "#" + tab) {
        try { history.replaceState(null, "", "#" + tab); } catch (_) {}
      }
      if (tab === "playlists") loadPlaylistItems(0);
      if (tab === "logs") loadLogs();
      if (tab === "setup") loadSetupState();
    }

    function openAddChannelForm() {
      switchTab("channels", document.querySelector('.tab-btn[data-tab="channels"]'));
      document.getElementById("add-cid").focus();
    }

    async function refreshAll(showErr = false) {
      try {
        overviewData = await api("/api/v1/admin/overview");
        renderOverview();
      } catch (e) {
        if (showErr) showToast(e.message, "error");
      }
    }

    function applyOverview(ov) {
      if (!ov) return;
      overviewData = ov;
      renderOverview();
    }

    function renderOverview() {
      if (!overviewData) return;
      const sys = overviewData.system;
      const chList = overviewData.channels || [];
      document.getElementById("st-main").textContent = "@" + sys.main_bot;
      document.getElementById("st-helper").textContent = "@" + sys.helper_bot;
      document.getElementById("st-workers").textContent = `${sys.worker_count} workers / ${sys.total_load} active`;
      document.getElementById("st-channels").textContent = chList.length === 0
        ? "No channels"
        : `${chList.length} ${chList.length === 1 ? "channel" : "channels"}`;
      document.getElementById("st-net").textContent = (sys.network_base || sys.local_base) + "/";
      document.getElementById("st-uptime").textContent = fmtDuration(sys.uptime_sec);

      const liveChCount = chList.filter(c => c.controller && c.controller.running).length;
      const cntCh = document.getElementById("nav-cnt-channels");
      if (cntCh) {
        cntCh.textContent = liveChCount > 0 ? String(liveChCount) : "";
        cntCh.hidden = liveChCount === 0;
        cntCh.title = liveChCount > 0 ? `${liveChCount} live ${liveChCount === 1 ? "channel" : "channels"}` : "";
      }
      const bulkActions = document.getElementById("channel-bulk-actions");
      if (bulkActions) bulkActions.hidden = chList.length === 0;
      const seekConfirmBtn = document.getElementById("seek-confirm-btn");
      if (seekConfirmBtn) seekConfirmBtn.hidden = chList.length === 0;
      const chSearchWrap = document.getElementById("ch-search-wrap");
      if (chSearchWrap) chSearchWrap.hidden = chList.length === 0;
      const cntWk = document.getElementById("nav-cnt-workers");
      if (cntWk) cntWk.textContent = String(sys.worker_count ?? 0);
      const railLoad = document.getElementById("rail-load");
      if (railLoad) railLoad.textContent = String(sys.total_load ?? 0);

      renderChannels(chList);
      if (typeof syncPresetSelector === "function") syncPresetSelector(overviewData.presets || {});
      renderConfiguredChannels(overviewData);
      renderPlaylistSelector(chList);
      renderWorkers(overviewData.workers || []);
      if (typeof renderWorkerMetrics === "function") {
        renderWorkerMetrics(overviewData.metrics_history || [], sys);
      }
      renderAccessMatrix(chList);
    }

    window.addEventListener("DOMContentLoaded", () => {
      document.querySelectorAll('.top-actions a[href^="https://t.me/"]').forEach((el) => {
        const m = (el.textContent || "").match(/^Admin\s*\((.+)\)\s*$/);
        if (m) el.innerHTML = `${TgUI.icon("user-shield")} Admin (${TgUI.esc(m[1])})`;
      });
      (() => {
        let initialTab = (location.hash || "").replace(/^#/, "").toLowerCase();
        if (!VALID_TABS.has(initialTab)) {
          try { initialTab = (sessionStorage.getItem("tgstream.adminTab") || "").toLowerCase(); } catch (_) {}
        }
        if (VALID_TABS.has(initialTab) && initialTab !== "channels") {
          switchTab(initialTab);
        }
        document.documentElement.removeAttribute("data-boot-tab");
      })();

      refreshAll(true).then(() => {
        if (activeTab === "playlists") loadPlaylistItems(0);
      });
      setInterval(() => {
        if (typeof updateSeekCooldownUI === "function") updateSeekCooldownUI();
      }, 1000);
      setInterval(() => {
        refreshAll(false);
        if (activeTab === "playlists" && plAuto) loadPlaylistItems(plOffset, true);
        if (activeTab === "logs" && logAuto) loadLogs();
      }, 3000);
    });
