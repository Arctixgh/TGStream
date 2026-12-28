    let setupState = {
      connected: false, user: null, has_env_session: false, channels: [],
      configured_bots: [], privilege_defs: [], has_more_channels: false,
      channel_scan_pages: 0, channel_scan_max_pages: 50
    };
    let selectedSetupCid = null;
    let showAltSession = false;
    let setupChannelMode = "select";
    let isConnectingSession = false;
    let isScanningChannels = false;

    function toggleAltSessionBox() {
      showAltSession = !showAltSession;
      renderSessionControls();
    }

    function setChannelMode(mode) {
      setupChannelMode = mode === "create" ? "create" : "select";
      document.getElementById("ch-mode-select").classList.toggle("active", setupChannelMode === "select");
      document.getElementById("ch-mode-create").classList.toggle("active", setupChannelMode === "create");
      renderChannelPaneVisibility();
    }

    function renderChannelPaneVisibility() {
      const offEl = document.getElementById("setup-ch-offline");
      const selEl = document.getElementById("setup-ch-select-pane");
      const creEl = document.getElementById("setup-ch-create-pane");
      if (!setupState.connected) {
        offEl.style.display = "block";
        selEl.style.display = "none";
        creEl.style.display = "none";
      } else {
        offEl.style.display = "none";
        selEl.style.display = setupChannelMode === "select" ? "flex" : "none";
        creEl.style.display = setupChannelMode === "create" ? "flex" : "none";
      }
    }

    function updateSetupStepper() {
      const p1 = document.getElementById("step-pill-1");
      const p2 = document.getElementById("step-pill-2");
      const p3 = document.getElementById("step-pill-3");
      const h1 = document.getElementById("step-hint-1");
      const h2 = document.getElementById("step-hint-2");
      const h3 = document.getElementById("step-hint-3");

      const hasSess = Boolean(setupState.connected && setupState.user);
      const selCh = hasSess ? (setupState.channels || []).find(c => String(c.id) === String(selectedSetupCid)) : null;

      p1.className = "step-pill " + (hasSess ? "done" : "active");
      h1.textContent = hasSess ? (setupState.user.username ? "@" + setupState.user.username : `ID ${setupState.user.id}`) : "Click to connect";

      p2.className = "step-pill " + (selCh ? "done" : (hasSess ? "active" : ""));
      h2.textContent = selCh ? selCh.title : (hasSess ? `${(setupState.channels || []).length} channel(s)` : "Waiting for Step 1");

      p3.className = "step-pill " + (selCh ? "active" : "");
      h3.textContent = selCh ? `Ready: ${selCh.id}` : "Pick target channel";
    }

    async function loadSetupState() {
      try {
        setupState = await api("/api/v1/admin/channel_setup/state");
        if (selectedSetupCid && !(setupState.channels || []).some(c => String(c.id) === String(selectedSetupCid))) {
          selectedSetupCid = null;
        }
        renderSetupState();
      } catch (e) { showToast("❌ " + e.message); }
    }

    function renderSessionControls() {
      const envBtn = document.getElementById("setup-env-btn");
      const qrBtn = document.getElementById("setup-qr-btn");
      const refBtn = document.getElementById("setup-refresh-ch-btn");
      const discBtn = document.getElementById("setup-disconnect-btn");
      const altToggle = document.getElementById("setup-alt-toggle");
      const altForm = document.getElementById("setup-alt-form");
      const connBtn = document.getElementById("setup-connect-btn");

      envBtn.style.display = (setupState.has_env_session && !setupState.connected) ? "inline-flex" : "none";
      if (qrBtn) qrBtn.style.display = setupState.connected ? "none" : "inline-flex";
      refBtn.style.display = setupState.connected ? "inline-flex" : "none";
      const hasMoreChannels = setupState.has_more_channels !== false;
      refBtn.disabled = isConnectingSession || isScanningChannels || !hasMoreChannels;
      refBtn.innerHTML = isScanningChannels
        ? '<span class="spinner"></span> Scanning...'
        : hasMoreChannels
          ? `${TgUI.icon("rotate")} Scan More (${setupState.channel_scan_pages || 0}/${setupState.channel_scan_max_pages || 50})`
          : `${TgUI.icon("circle-check")} Scan Complete`;
      discBtn.style.display = setupState.connected ? "inline-flex" : "none";

      const shouldShowForm = showAltSession && !setupState.connected;
      altForm.style.display = shouldShowForm ? "flex" : "none";
      altToggle.style.display = setupState.connected ? "none" : "inline-flex";
      altToggle.innerHTML = shouldShowForm ? `${TgUI.icon("xmark")} Hide Input` : `${TgUI.icon("key")} Custom String`;

      envBtn.disabled = isConnectingSession;
      if (qrBtn) qrBtn.disabled = isConnectingSession;
      altToggle.disabled = isConnectingSession;
      if (connBtn) connBtn.disabled = isConnectingSession;
      if (!isConnectingSession) {
        envBtn.innerHTML = `${TgUI.icon("bolt")} Connect .env Session`;
        if (connBtn) connBtn.innerHTML = `${TgUI.icon("link")} Connect Session`;
      }
    }

    function renderSetupState() {
      const badge = document.getElementById("setup-user-badge");
      const hero = document.getElementById("setup-session-hero");
      const avatar = document.getElementById("setup-user-avatar");
      const nameEl = document.getElementById("setup-user-name");
      const sub = document.getElementById("setup-user-sub");
      const countEl = document.getElementById("setup-ch-count");

      countEl.textContent = String((setupState.channels || []).length);

      if (isConnectingSession) {
        badge.className = "badge buffering";
        badge.textContent = "CONNECTING...";
        hero.classList.remove("is-online");
        hero.classList.add("is-loading");
        avatar.innerHTML = '<span class="spinner"></span>';
        nameEl.textContent = "Connecting to Telegram...";
        sub.textContent = "Starting shared user session & loading your admin channels...";
      } else if (setupState.connected && setupState.user) {
        const u = setupState.user;
        const display = u.first_name || (u.username ? `@${u.username}` : `User ${u.id}`);
        badge.className = "badge live";
        badge.textContent = "SHARED LIVE";
        hero.classList.remove("is-loading");
        hero.classList.add("is-online");
        avatar.textContent = (display[0] || "U").toUpperCase();
        nameEl.textContent = `${display}${u.username ? " • @" + u.username : ""}`;
        sub.textContent = `Telegram ID ${u.id}${u.phone ? " • " + u.phone : ""} — active across all open admin tabs`;
      } else {
        badge.className = "badge idle";
        badge.textContent = "OFFLINE";
        hero.classList.remove("is-online", "is-loading");
        avatar.innerHTML = TgUI.icon("user");
        nameEl.textContent = "Not connected";
        sub.textContent = setupState.has_env_session
          ? ".env USER_SESSION is ready — click Connect .env Session when needed"
          : "No .env USER_SESSION found — click Custom String to paste a Pyrogram session";
      }

      renderSessionControls();
      renderChannelPaneVisibility();
      renderSetupChannels();
      renderSetupBots();
      renderSetupPrivs();
      updateSetupStepper();
    }

    function renderSetupChannels() {
      const box = document.getElementById("setup-channels-list");
      const q = (document.getElementById("setup-ch-filter").value || "").trim().toLowerCase();
      document.getElementById("setup-ch-count").textContent = String((setupState.channels || []).length);
      if (!setupState.connected) {
        box.innerHTML = "";
        return;
      }
      const list = (setupState.channels || []).filter(ch => {
        if (!q) return true;
        return String(ch.title || "").toLowerCase().includes(q) || String(ch.id).includes(q) || String(ch.username || "").toLowerCase().includes(q);
      });
      if (!list.length) {
        box.innerHTML = '<div class="setup-empty">No matching admin channels. Switch to <b>Create New</b> above to create one.</div>';
        return;
      }
      box.innerHTML = list.map(ch => {
        const isSel = String(ch.id) === String(selectedSetupCid);
        const roleTag = ch.is_creator ? "Creator" : "Admin";
        const subMeta = `${ch.id}${ch.username ? " • @" + ch.username : ""} • ${roleTag}`;
        const initial = String(ch.title || "C").trim().charAt(0).toUpperCase() || "C";
        const logoImg = ch.already_registered
          ? `<img src="/api/v1/channel/${encodeURIComponent(ch.id)}/logo" alt="" onerror="this.remove()" />`
          : "";
        const streamPill = ch.already_registered
          ? `<span class="ch-stream-pill"><span class="ch-stream-dot"></span>Streaming</span>`
          : "";
        return `
          <button type="button" class="ch-pick-item ${ch.already_registered ? "is-streaming" : ""} ${isSel ? "selected" : ""}" title="${esc(ch.title)} (${esc(subMeta)})" onclick="selectSetupChannel(${ch.id})">
            <span class="ch-pick-avatar" aria-hidden="true">${esc(initial)}${logoImg}</span>
            <div class="ch-pick-info">
              <div class="ch-pick-title-row">
                <span class="ch-pick-title-text">${esc(ch.title)}</span>
              </div>
              <div class="ch-pick-sub">${esc(subMeta)}</div>
              ${streamPill}
            </div>
            <span class="badge ch-pick-badge ${isSel ? "live" : "idle"}">${isSel ? `${TgUI.icon("check")} SELECTED` : "SELECT"}</span>
          </button>
        `;
      }).join("");
    }

    function clearSelectedSetupChannel() {
      selectedSetupCid = null;
      const badge = document.getElementById("setup-selected-badge");
      const sub = document.getElementById("setup-target-sub");
      if (badge) {
        badge.className = "badge buffering";
        badge.textContent = "NONE SELECTED";
      }
      if (sub) {
        sub.textContent = "Select a target channel in Step 2, then pick bots & admin rights";
      }
    }

    function selectSetupChannel(cid, forceSelect = false) {
      if (!forceSelect && selectedSetupCid !== null && String(selectedSetupCid) === String(cid)) {
        clearSelectedSetupChannel();
        renderSetupChannels();
        updateSetupStepper();
        return;
      }
      selectedSetupCid = cid;
      const ch = (setupState.channels || []).find(c => String(c.id) === String(cid));
      const badge = document.getElementById("setup-selected-badge");
      const sub = document.getElementById("setup-target-sub");
      if (ch) {
        badge.className = "badge live";
        badge.textContent = String(ch.id);
        sub.textContent = `Target: ${ch.title} (${ch.id})`;
      } else {
        clearSelectedSetupChannel();
      }
      renderSetupChannels();
      updateSetupStepper();
    }

    function renderSetupBots() {
      const box = document.getElementById("setup-bots-list");
      const bots = setupState.configured_bots || [];
      if (!bots.length) {
        box.innerHTML = '<div class="ch-sub">No bots configured in .env</div>';
        return;
      }
      const prevChecked = new Set(Array.from(box.querySelectorAll('input[type="checkbox"]:checked')).map(el => el.value));
      const hasPrev = box.querySelectorAll('input[type="checkbox"]').length > 0;
      box.innerHTML = bots.map(b => {
        const checked = hasPrev ? prevChecked.has(b.key) : (b.role === "worker" || b.role === "main" || b.role === "helper");
        const uname = b.username ? `@${b.username}` : b.env_var;
        return `
          <label class="check-item" title="${esc(b.label)} (${esc(uname)})">
            <input type="checkbox" class="setup-bot-cb" data-role="${esc(b.role)}" value="${esc(b.key)}" ${checked ? "checked" : ""} />
            <span class="check-item-meta"><b>${esc(b.label)}</b> <span style="color:var(--muted)">${esc(uname)}</span></span>
          </label>
        `;
      }).join("");
    }

    let addedCustomBots = [];

    function parseRawCustomTokens() {
      return (document.getElementById("setup-custom-tokens").value || "")
        .split(/\r?\n/)
        .map(s => s.trim())
        .filter(Boolean);
    }

    function updateCustomTokenHint() {
      const hint = document.getElementById("custom-tok-hint");
      const badge = document.getElementById("custom-tokens-badge");
      const pending = parseRawCustomTokens();
      if (hint) {
        hint.textContent = pending.length
          ? `${pending.length} token(s) typed — click Verify & Add Bot (or Promote directly)`
          : "Paste token(s) then verify or click Add & Promote below";
      }
      if (badge) {
        const total = addedCustomBots.length + pending.length;
        badge.className = "badge " + (total ? "live" : "idle");
        badge.textContent = addedCustomBots.length ? `${addedCustomBots.length} ready` : (pending.length ? `${pending.length} typed` : "0 added");
      }
    }

    function renderCustomBotsList() {
      const box = document.getElementById("setup-custom-bots-list");
      if (!addedCustomBots.length) {
        box.style.display = "none";
        box.innerHTML = "";
        updateCustomTokenHint();
        return;
      }
      box.style.display = "grid";
      box.innerHTML = addedCustomBots.map((b, idx) => {
        const uname = b.username ? `@${b.username}` : `ID ${b.bot_id}`;
        const label = b.first_name || "Custom Bot";
        return `
          <div class="check-item" style="justify-content:space-between" title="${esc(label)} (${esc(uname)})">
            <label style="display:flex;align-items:center;gap:8px;min-width:0;flex:1 1 0%;cursor:pointer">
              <input type="checkbox" class="setup-custom-cb" data-idx="${idx}" ${b.checked ? "checked" : ""} onchange="addedCustomBots[${idx}].checked = this.checked" />
              <span class="check-item-meta"><b>${esc(label)}</b> <span style="color:var(--cyan)">${esc(uname)}</span></span>
            </label>
            <button type="button" class="mini-copy" style="min-height:24px;padding:2px 6px" title="Remove" aria-label="Remove bot" onclick="removeCustomBot(${idx})">${TgUI.icon("xmark")}</button>
          </div>
        `;
      }).join("");
      updateCustomTokenHint();
    }

    function removeCustomBot(idx) {
      addedCustomBots.splice(idx, 1);
      renderCustomBotsList();
    }

    async function addCustomBotTokens() {
      const tokens = parseRawCustomTokens();
      if (!tokens.length) return showToast("⚠️ Paste at least one bot token first");
      const btn = document.getElementById("add-custom-bot-btn");
      btn.disabled = true;
      btn.innerHTML = '<span class="spinner"></span> Verifying...';
      try {
        const res = await api("/api/v1/admin/user_session/resolve_bots", {
          method: "POST",
          body: JSON.stringify({ tokens })
        });
        let addedCount = 0;
        const failedTokens = [];
        const errPreviews = new Set((res.errors || []).map(e => e.token_preview));
        for (const item of (res.resolved || [])) {
          if (addedCustomBots.some(x => x.token === item.token)) continue;
          addedCustomBots.push({
            token: item.token,
            bot_id: item.bot_id,
            username: item.username,
            first_name: item.first_name,
            checked: true,
          });
          addedCount += 1;
        }
        // Keep only tokens that failed validation in the textarea
        for (const tok of tokens) {
          const prev = tok.split(":")[0] + ":...";
          if (errPreviews.has(prev) || !(res.resolved || []).some(r => r.token === tok)) {
            if (!(res.resolved || []).some(r => r.token === tok)) failedTokens.push(tok);
          }
        }
        document.getElementById("setup-custom-tokens").value = failedTokens.join("\n");
        renderCustomBotsList();
        if (addedCount > 0) {
          showToast(`✅ Verified & added ${addedCount} bot(s)`);
        } else if ((res.resolved || []).length > 0) {
          showToast("ℹ️ Bot token already in list");
        }
        if ((res.errors || []).length) {
          showToast(`⚠️ ${res.errors[0].error}`);
        }
      } catch (err) {
        showToast("❌ " + err.message);
      } finally {
        btn.disabled = false;
        btn.innerHTML = `${TgUI.icon("circle-check")} Verify &amp; Add Bot`;
      }
    }

    function selectSetupBots(mode) {
      document.querySelectorAll(".setup-bot-cb").forEach(cb => {
        const role = cb.dataset.role;
        if (mode === "all") cb.checked = true;
        else if (mode === "none") cb.checked = false;
        else if (mode === "workers") cb.checked = role === "worker";
        else if (mode === "core") cb.checked = role === "main" || role === "helper";
      });
      if (mode === "none") {
        addedCustomBots.forEach(b => { b.checked = false; });
        renderCustomBotsList();
      } else if (mode === "all") {
        addedCustomBots.forEach(b => { b.checked = true; });
        renderCustomBotsList();
      }
    }

    function renderSetupPrivs() {
      const box = document.getElementById("setup-privs-list");
      if (box.querySelectorAll('input[type="checkbox"]').length > 0) return;
      const defs = setupState.privilege_defs || [];
      const privilegeIcons = {
        can_manage_chat: "sliders",
        can_post_messages: "paper-plane",
        can_edit_messages: "pen-to-square",
        can_delete_messages: "trash",
        can_invite_users: "user-plus",
        can_change_info: "circle-info",
        can_promote_members: "user-shield",
        can_restrict_members: "user-slash",
        can_manage_video_chats: "video",
        can_pin_messages: "thumbtack",
        can_post_stories: "images",
        can_edit_stories: "pen-to-square",
        can_delete_stories: "trash",
        is_anonymous: "user-secret"
      };
      box.innerHTML = defs.map(p => {
        const icon = Object.hasOwn(privilegeIcons, p.key) ? privilegeIcons[p.key] : "key";
        return `
          <label class="check-item">
            <input type="checkbox" class="setup-priv-cb" value="${esc(p.key)}" ${p.default ? "checked" : ""} />
            <span class="setup-priv-icon" aria-hidden="true">${TgUI.icon(icon)}</span>
            <span class="check-item-meta">${esc(p.label)}</span>
          </label>
        `;
      }).join("");
    }

    function applyPrivPreset(preset) {
      const fullKeys = new Set(["can_manage_chat", "can_post_messages", "can_edit_messages", "can_delete_messages", "can_invite_users", "can_change_info", "can_promote_members", "can_restrict_members", "can_manage_video_chats", "can_pin_messages"]);
      const streamKeys = new Set(["can_manage_chat", "can_post_messages"]);
      const postKeys = new Set(["can_post_messages"]);
      document.querySelectorAll(".setup-priv-cb").forEach(cb => {
        if (preset === "all") cb.checked = fullKeys.has(cb.value);
        else if (preset === "stream") cb.checked = streamKeys.has(cb.value);
        else if (preset === "post") cb.checked = postKeys.has(cb.value);
      });
    }

    let activeQrId = null;
    let qrPollTimer = null;
    let qrPollInFlight = false;

    function stopQrPoll(hidePanel = false) {
      if (qrPollTimer) {
        clearInterval(qrPollTimer);
        qrPollTimer = null;
      }
      qrPollInFlight = false;
      if (hidePanel) {
        activeQrId = null;
        const panel = document.getElementById("setup-qr-panel");
        const pwdForm = document.getElementById("setup-qr-2fa-form");
        const scanView = document.getElementById("setup-qr-scan-view");
        if (panel) panel.style.display = "none";
        if (pwdForm) pwdForm.style.display = "none";
        if (scanView) scanView.style.display = "grid";
      }
    }

    function applyQrAuthorized(res) {
      stopQrPoll(true);
      showAltSession = false;
      setupState.connected = true;
      setupState.user = res.user;
      setupState.channels = res.channels || [];
      setupState.has_more_channels = res.has_more_channels;
      setupState.channel_scan_pages = res.channel_scan_pages || 0;
      setupState.channel_scan_max_pages = res.channel_scan_max_pages || 50;
      renderSetupState();
      const who = res.user && res.user.username ? `@${res.user.username}` : (res.user ? res.user.id : "account");
      const savedTxt = res.saved_notified ? " • Session sent to Saved Messages" : "";
      showToast(`✅ QR connected as ${who}${savedTxt}`);
    }

    function renderQrResponse(res) {
      const panel = document.getElementById("setup-qr-panel");
      const scanView = document.getElementById("setup-qr-scan-view");
      const pwdForm = document.getElementById("setup-qr-2fa-form");
      const svgBox = document.getElementById("setup-qr-svg");
      const timerBadge = document.getElementById("setup-qr-timer");

      if (res.status === "authorized") {
        applyQrAuthorized(res);
        return;
      }

      panel.style.display = "flex";
      if (res.status === "password_required") {
        stopQrPoll(false);
        scanView.style.display = "none";
        pwdForm.style.display = "flex";
        document.getElementById("setup-qr-2fa-hint").innerHTML = res.hint
          ? `${TgUI.icon("lock")} Two-Step Verification password required (Hint: ${esc(res.hint)})`
          : `${TgUI.icon("lock")} Two-Step Verification password required`;
        document.getElementById("setup-qr-2fa-input").focus();
        return;
      }

      scanView.style.display = "grid";
      pwdForm.style.display = "none";
      if (res.qr_svg) svgBox.innerHTML = res.qr_svg;
      timerBadge.textContent = res.expires_in ? `${res.expires_in}s` : "SCAN QR";
    }

    async function startQrLogin() {
      if (isConnectingSession) return;
      stopQrPoll(false);
      showAltSession = false;
      renderSessionControls();

      const qrBtn = document.getElementById("setup-qr-btn");
      const panel = document.getElementById("setup-qr-panel");
      const svgBox = document.getElementById("setup-qr-svg");
      const scanView = document.getElementById("setup-qr-scan-view");
      const pwdForm = document.getElementById("setup-qr-2fa-form");
      if (qrBtn) {
        qrBtn.disabled = true;
        qrBtn.innerHTML = '<span class="spinner"></span> Generating QR...';
      }
      panel.style.display = "flex";
      scanView.style.display = "grid";
      pwdForm.style.display = "none";
      svgBox.innerHTML = '<span class="spinner" style="color:var(--on-accent-dark);width:28px;height:28px;border-width:3px"></span>';
      document.getElementById("setup-qr-timer").textContent = "LOADING...";

      try {
        const res = await api("/api/v1/admin/user_session/qr/start", { method: "POST" });
        activeQrId = res.qr_id;
        renderQrResponse(res);
        if (res.status === "pending") {
          qrPollTimer = setInterval(pollQrLogin, 2000);
        }
      } catch (err) {
        stopQrPoll(true);
        showToast("❌ " + err.message);
      } finally {
        if (qrBtn) {
          qrBtn.disabled = false;
          qrBtn.innerHTML = `${TgUI.icon("qrcode")} Login via QR`;
        }
      }
    }

    async function pollQrLogin() {
      if (!activeQrId || qrPollInFlight) return;
      qrPollInFlight = true;
      try {
        const res = await api(`/api/v1/admin/user_session/qr/poll?qr_id=${encodeURIComponent(activeQrId)}`);
        if (!activeQrId || res.qr_id !== activeQrId) return;
        renderQrResponse(res);
      } catch (err) {
        stopQrPoll(true);
        showToast("⚠️ " + err.message);
      } finally {
        qrPollInFlight = false;
      }
    }

    async function submitQrPassword(e) {
      e.preventDefault();
      if (!activeQrId) return;
      const inp = document.getElementById("setup-qr-2fa-input");
      const btn = document.getElementById("setup-qr-2fa-btn");
      const pw = (inp.value || "");
      if (!pw) return showToast("⚠️ Enter your 2FA password");
      btn.disabled = true;
      btn.innerHTML = '<span class="spinner"></span> Verifying...';
      try {
        const res = await api("/api/v1/admin/user_session/qr/password", {
          method: "POST",
          body: JSON.stringify({ qr_id: activeQrId, password: pw })
        });
        inp.value = "";
        renderQrResponse(res);
      } catch (err) {
        showToast("❌ " + err.message);
      } finally {
        btn.disabled = false;
        btn.innerHTML = `${TgUI.icon("unlock")} Verify Password`;
      }
    }

    async function cancelQrLogin() {
      stopQrPoll(true);
      try {
        await api("/api/v1/admin/user_session/qr/cancel", { method: "POST" });
      } catch (_) {}
    }

    async function connectUserSession(e, useEnv) {
      if (e) e.preventDefault();
      if (isConnectingSession) return;
      stopQrPoll(true);
      const inp = document.getElementById("setup-session-input");
      const envBtn = document.getElementById("setup-env-btn");
      const connBtn = document.getElementById("setup-connect-btn");
      const sessionStr = useEnv ? "" : (inp.value || "").trim();
      if (!useEnv && !sessionStr) return showToast("⚠️ Paste a USER_SESSION string first");

      isConnectingSession = true;
      renderSetupState();
      if (useEnv && envBtn) envBtn.innerHTML = '<span class="spinner"></span> Connecting...';
      if (!useEnv && connBtn) connBtn.innerHTML = '<span class="spinner"></span> Connecting...';

      try {
        const res = await api("/api/v1/admin/user_session/connect", {
          method: "POST",
          body: JSON.stringify({ session_string: sessionStr, use_env: Boolean(useEnv) })
        });
        inp.value = "";
        showAltSession = false;
        setupState.connected = true;
        setupState.user = res.user;
        setupState.channels = res.channels || [];
        setupState.has_more_channels = res.has_more_channels;
        setupState.channel_scan_pages = res.channel_scan_pages || 0;
        setupState.channel_scan_max_pages = res.channel_scan_max_pages || 50;
        showToast(`✅ Connected as ${res.user.username ? "@" + res.user.username : res.user.id}`);
      } catch (err) {
        showToast("❌ " + err.message);
      } finally {
        isConnectingSession = false;
        renderSetupState();
      }
    }

    async function disconnectUserSession() {
      const btn = document.getElementById("setup-disconnect-btn");
      if (btn) {
        btn.disabled = true;
        btn.innerHTML = '<span class="spinner"></span> Disconnecting...';
      }
      try {
        await api("/api/v1/admin/user_session/disconnect", { method: "POST" });
        setupState.connected = false;
        setupState.user = null;
        setupState.channels = [];
        setupState.has_more_channels = false;
        setupState.channel_scan_pages = 0;
        selectedSetupCid = null;
        document.getElementById("setup-selected-badge").className = "badge buffering";
        document.getElementById("setup-selected-badge").textContent = "NONE SELECTED";
        document.getElementById("setup-target-sub").textContent = "Select a target channel in Step 2, then pick bots & admin rights";
        renderSetupState();
        showToast("🔌 Disconnected shared user session");
      } catch (err) {
        showToast("❌ " + err.message);
      } finally {
        if (btn) {
          btn.disabled = false;
          btn.innerHTML = `${TgUI.icon("plug")} Disconnect`;
        }
      }
    }

    async function refreshSetupChannels() {
      if (isScanningChannels) return;
      isScanningChannels = true;
      renderSessionControls();
      try {
        const res = await api("/api/v1/admin/user_session/channels");
        setupState.channels = res.channels || [];
        setupState.has_more_channels = res.has_more_channels;
        setupState.channel_scan_pages = res.channel_scan_pages || 0;
        setupState.channel_scan_max_pages = res.channel_scan_max_pages || 50;
        renderSetupState();
        showToast(res.has_more_channels
          ? `🔄 Found ${res.added_count || 0} more channels • scanned ${res.channel_scan_pages}/${res.channel_scan_max_pages} pages`
          : `✅ Scan complete • found ${res.added_count || 0} more channels`);
      } catch (err) {
        showToast("❌ " + err.message);
      } finally {
        isScanningChannels = false;
        renderSessionControls();
      }
    }

    let newChType = "channel";
    let newChVis = "private";

    function updateCreateChannelHint() {
      const hint = document.getElementById("create-ch-hint");
      if (!hint) return;
      const typeWord = newChType === "supergroup" ? "supergroup" : "broadcast channel";
      const visWord = newChVis === "public" ? "public" : "private";
      hint.textContent = `Creates a ${visWord} ${typeWord} using your connected account and auto-selects it for Step 3.`;
    }

    function setCreateChannelType(ctype) {
      newChType = ctype === "supergroup" ? "supergroup" : "channel";
      document.getElementById("new-type-channel").classList.toggle("active", newChType === "channel");
      document.getElementById("new-type-supergroup").classList.toggle("active", newChType === "supergroup");
      updateCreateChannelHint();
    }

    function setCreateChannelVis(vis) {
      newChVis = vis === "public" ? "public" : "private";
      document.getElementById("new-vis-private").classList.toggle("active", newChVis === "private");
      document.getElementById("new-vis-public").classList.toggle("active", newChVis === "public");
      document.getElementById("new-ch-uname-wrap").style.display = newChVis === "public" ? "flex" : "none";
      updateCreateChannelHint();
    }

    async function createSetupChannel(e) {
      e.preventDefault();
      if (!setupState.connected) return showToast("⚠️ Connect user session first");
      const titleInp = document.getElementById("new-ch-title");
      const descInp = document.getElementById("new-ch-desc");
      const unameInp = document.getElementById("new-ch-username");
      const title = (titleInp.value || "").trim();
      const username = (unameInp.value || "").trim().replace(/^@+/, "");
      if (!title) return showToast("⚠️ Enter a channel title");
      if (newChVis === "public" && !/^[a-zA-Z][a-zA-Z0-9_]{4,31}$/.test(username)) {
        return showToast("⚠️ Public username must be 5-32 letters/numbers/underscores starting with a letter");
      }
      const btn = document.getElementById("create-ch-btn");
      btn.disabled = true;
      btn.innerHTML = '<span class="spinner"></span> Creating...';
      try {
        const res = await api("/api/v1/admin/user_session/create_channel", {
          method: "POST",
          body: JSON.stringify({
            title,
            description: (descInp.value || "").trim(),
            channel_type: newChType,
            visibility: newChVis,
            username: newChVis === "public" ? username : "",
          })
        });
        titleInp.value = "";
        descInp.value = "";
        unameInp.value = "";
        setupState.channels = res.channels || [];
        setupState.has_more_channels = res.has_more_channels;
        setupState.channel_scan_pages = res.channel_scan_pages || 0;
        setupState.channel_scan_max_pages = res.channel_scan_max_pages || 50;
        setChannelMode("select");
        selectSetupChannel(res.channel.id, true);
        showToast(`✅ Created ${newChType}: ${res.channel.title}`);
      } catch (err) {
        showToast("❌ " + err.message);
      } finally {
        btn.disabled = false;
        btn.innerHTML = `${TgUI.icon("plus")} Create &amp; Select Channel`;
      }
    }

    async function submitAddWorkers() {
      if (!setupState.connected) return showToast("⚠️ Connect user session first");
      if (!selectedSetupCid) return showToast("⚠️ Select or create a target channel first");

      const selectedBots = Array.from(document.querySelectorAll(".setup-bot-cb:checked")).map(cb => cb.value);
      const checkedCustom = addedCustomBots.filter(b => b.checked).map(b => b.token);
      const rawCustom = parseRawCustomTokens();
      const customTokens = Array.from(new Set([...checkedCustom, ...rawCustom]));
      const privileges = {};
      document.querySelectorAll(".setup-priv-cb").forEach(cb => { privileges[cb.value] = cb.checked; });

      if (!selectedBots.length && !customTokens.length) {
        return showToast("⚠️ Select at least one bot or paste a custom token");
      }

      const btn = document.getElementById("setup-submit-btn");
      btn.disabled = true;
      btn.innerHTML = '<span class="spinner"></span> Promoting...';
      try {
        const res = await api("/api/v1/admin/user_session/add_workers", {
          method: "POST",
          body: JSON.stringify({
            chat_id: selectedSetupCid,
            selected_bots: selectedBots,
            custom_tokens: customTokens,
            privileges,
            register_in_stream: document.getElementById("setup-register-stream").checked,
            notify_user: document.getElementById("setup-notify-user").checked,
          })
        });
        if (res.overview) {
          overviewData = res.overview;
          renderOverview();
        }
        setupState.channels = res.channels || setupState.channels;
        renderSetupChannels();
        renderSetupResults(res);

        // Move any newly-promoted raw tokens into addedCustomBots and keep verified bots in the list
        const customResults = (res.results || []).filter(r => String(r.key || "").startsWith("custom:"));
        const remainingRaw = [];
        for (const tok of rawCustom) {
          const tokId = tok.split(":")[0];
          const match = customResults.find(r => String(r.bot_id || "") === tokId);
          if (match && match.ok) {
            if (!addedCustomBots.some(b => b.token === tok)) {
              addedCustomBots.push({
                token: tok,
                bot_id: match.bot_id,
                username: match.username || "",
                first_name: match.label || "Custom Bot",
                checked: true,
              });
            }
          } else if (match && !match.ok) {
            remainingRaw.push(tok);
          }
        }
        document.getElementById("setup-custom-tokens").value = remainingRaw.join("\n");
        renderCustomBotsList();

        if (res.promoted_count > 0) {
          showToast(`✅ Promoted ${res.promoted_count} bot(s) to ${res.chat_title}`);
        } else {
          showToast("⚠️ 0 bot(s) promoted — see details below");
        }
      } catch (err) {
        showToast("❌ " + err.message);
      } finally {
        btn.disabled = false;
        btn.innerHTML = `${TgUI.icon("rocket")} Add &amp; Promote to Channel`;
      }
    }

    function renderSetupResults(res) {
      const box = document.getElementById("setup-result");
      box.style.display = "flex";
      const rowsHtml = (res.results || []).map(r => `
        <div class="kv">
          <span class="kv-key">${esc(r.label)} ${r.username ? "(@" + esc(r.username) + ")" : ""}</span>
          <span class="kv-val">${r.ok ? `${TgUI.icon("circle-check")} Promoted` : `${TgUI.icon("circle-xmark")} ${esc(r.error || "Failed")}`}</span>
        </div>
      `).join("");
      const savedMsgNote = res.notified_saved_messages
        ? `<div class="ch-sub" style="color:var(--emerald)">${TgUI.icon("paper-plane")} Sent summary &amp; .env snippet to your Telegram Saved Messages.</div>`
        : "";
      const envHtml = res.env_snippet
        ? `
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap">
            <span class="kv-key">${TgUI.icon("key")} Add these new tokens to your .env file:</span>
            <button type="button" class="mini-copy" id="copy-env-btn">${TgUI.icon("copy", "regular")} Copy .env</button>
          </div>
          <pre class="env-box">${esc(res.env_snippet)}</pre>
        `
        : "";
      box.innerHTML = `<div class="kv-list">${rowsHtml}</div>${savedMsgNote}${envHtml}`;
      const copyBtn = document.getElementById("copy-env-btn");
      if (copyBtn && res.env_snippet) {
        copyBtn.onclick = () => copyText(res.env_snippet, ".env tokens");
      }
      box.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
