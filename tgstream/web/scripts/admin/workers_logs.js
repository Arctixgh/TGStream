    function renderWorkerMetrics(history, sys) {
      const viewersEl = document.getElementById("metric-viewers");
      const egressEl = document.getElementById("metric-egress");
      const failoversEl = document.getElementById("metric-failovers");
      const speedEl = document.getElementById("metric-speed");
      const floodEl = document.getElementById("metric-flood");
      const ffEl = document.getElementById("metric-ffmpeg");
      const chartBox = document.getElementById("worker-metrics-chart");
      const pts = Array.isArray(history) ? history : [];
      const latest = pts.length ? pts[pts.length - 1] : null;

      if (viewersEl) {
        const av = Number((sys && sys.active_viewers) ?? 0);
        const pv = Number((sys && sys.peak_viewers) ?? 0);
        viewersEl.textContent = pv > av ? `${av} (peak ${pv})` : String(av);
      }
      if (egressEl) egressEl.textContent = fmtBytes(Number((sys && sys.total_egress_bytes) ?? 0));
      if (failoversEl) failoversEl.textContent = String((sys && sys.worker_failovers) ?? 0);
      if (speedEl) speedEl.textContent = latest && latest.speed_bps ? `${fmtBytes(latest.speed_bps)}/s` : "0 B/s";
      if (floodEl) floodEl.textContent = String((sys && sys.flood_waits) ?? (latest && latest.flood_waits) ?? 0);
      if (ffEl) ffEl.textContent = String((sys && sys.ffmpeg_restarts) ?? (latest && latest.ffmpeg_restarts) ?? 0);
      if (!chartBox) return;

      if (pts.length < 2) {
        chartBox.innerHTML = '<div class="ch-sub" style="padding:14px 0">Collecting live telemetry samples…</div>';
        return;
      }

      const W = 640, H = 110, pad = 10;
      const maxSpeed = Math.max(1024, ...pts.map(p => Number(p.speed_bps) || 0));
      const maxLoad = Math.max(1, ...pts.map(p => Number(p.total_load) || 0));
      const xStep = (W - pad * 2) / Math.max(1, pts.length - 1);

      const speedCoords = pts.map((p, i) => {
        const x = (pad + i * xStep).toFixed(1);
        const y = (H - pad - ((Number(p.speed_bps) || 0) / maxSpeed) * (H - pad * 2)).toFixed(1);
        return `${x},${y}`;
      });
      const loadCoords = pts.map((p, i) => {
        const x = (pad + i * xStep).toFixed(1);
        const y = (H - pad - ((Number(p.total_load) || 0) / maxLoad) * (H - pad * 2)).toFixed(1);
        return `${x},${y}`;
      });
      const areaPath = `M ${pad},${H - pad} L ${speedCoords.join(" L ")} L ${(pad + (pts.length - 1) * xStep).toFixed(1)},${H - pad} Z`;

      chartBox.innerHTML = `
        <svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" class="worker-spark-svg" role="img" aria-label="Download speed and active jobs chart">
          <path d="${areaPath}" fill="var(--accent-soft)" />
          <polyline fill="none" stroke="var(--emerald)" stroke-width="2.2" stroke-linejoin="round" points="${speedCoords.join(" ")}" />
          <polyline fill="none" stroke="var(--cyan)" stroke-width="1.8" stroke-dasharray="4 3" stroke-linejoin="round" points="${loadCoords.join(" ")}" />
        </svg>
        <div class="worker-metrics-legend">
          <span><i style="background:var(--emerald)"></i> Speed (peak ${fmtBytes(maxSpeed)}/s)</span>
          <span><i style="background:var(--cyan)"></i> Active Load (peak ${maxLoad})</span>
        </div>
      `;
    }

    function renderWorkers(workers) {
      const grid = document.getElementById("workers-grid");
      const busyCount = workers.filter(worker => worker.status === "busy").length;
      const totalLoad = workers.reduce((sum, worker) => sum + Math.max(0, Number(worker.load) || 0), 0);

      document.getElementById("worker-connected-count").textContent = String(workers.length);
      document.getElementById("worker-busy-count").textContent = String(busyCount);
      document.getElementById("worker-load-total").textContent = String(totalLoad);

      const assetVerMatch = (document.querySelector('link[href*="admin.css"]')?.getAttribute("href") || "").match(/[?&]v=([^&]+)/);
      const assetVer = assetVerMatch ? `?v=${encodeURIComponent(assetVerMatch[1])}` : "";

      grid.innerHTML = workers.length
        ? workers.map(worker => {
            const cd = Number(worker.cooldown_sec || 0);
            const state = cd > 0 ? "busy" : (worker.status === "busy" ? "busy" : "idle");
            const badgeText = cd > 0 ? `cooldown ${cd.toFixed(0)}s` : (worker.status === "busy" ? "busy" : "idle");
            const load = Math.max(0, Number(worker.load) || 0);
            return `
              <article class="worker-card" data-state="${state}">
                <div class="worker-card-head">
                  <img class="worker-card-pfp" src="/assets/workers/worker_${encodeURIComponent(worker.id)}.jpg${assetVer}" onerror="this.onerror=null;this.src='/assets/worker_bot.jpg${assetVer}'" alt="" width="48" height="48" decoding="sync" />
                  <div class="worker-card-ident">
                    <span class="worker-card-number">Worker #${esc(worker.id)}</span>
                    <span class="worker-card-username">@${esc(worker.username)}</span>
                  </div>
                  <span class="worker-status" data-state="${state}">${esc(badgeText)}</span>
                </div>
                <div class="worker-card-details">
                  <div class="worker-detail">
                    <span class="worker-detail-label">Data center</span>
                    <span class="worker-detail-value">DC ${esc(worker.dc_id)}</span>
                  </div>
                  <div class="worker-detail">
                    <span class="worker-detail-label">Current load</span>
                    <span class="worker-detail-value">${load}</span>
                  </div>
                </div>
              </article>
            `;
          }).join("")
        : `
          <div class="workers-empty">
            <img src="/assets/worker_bot.jpg?v=__ASSET_VER__" alt="" width="48" height="48" loading="lazy" decoding="async" />
            <div>
              <strong>No workers connected</strong>
              <p>Worker accounts will appear here when they are online.</p>
            </div>
          </div>
        `;
    }

    const accessDetailsOpen = new Map();

    function setAccessDetailsState(cid, isOpen) {
      accessDetailsOpen.set(String(cid), Boolean(isOpen));
    }

    function renderAccessMatrix(channels) {
      const box = document.getElementById("access-grid");
      if (!box) return;
      const assetVerMatch = (document.querySelector('link[href*="admin.css"]')?.getAttribute("href") || "").match(/[?&]v=([^&]+)/);
      const assetVer = assetVerMatch ? `?v=${encodeURIComponent(assetVerMatch[1])}` : "";
      box.innerHTML = channels.length
        ? channels.map(ch => {
            const mem = ch.membership;
            if (!mem) {
              return `
                <article class="access-unchecked">
                  <span class="access-channel-mark" data-access-avatar="${esc(ch.cid)}" aria-hidden="true"></span>
                  <div>
                    <strong>${esc(ch.channel_name)}</strong>
                    <p>Access has not been checked yet. Use Re-check Channel Access to verify this channel.</p>
                  </div>
                </article>
              `;
            }
            const readyWorkers = Array.isArray(mem.ready_workers) ? mem.ready_workers.length : 0;
            const totalWorkers = Math.max(0, Number(mem.total_workers) || 0);
            const missingCount = Array.isArray(mem.missing) ? mem.missing.length : 0;
            const state = missingCount ? "missing" : "ready";
            const coverage = totalWorkers ? Math.min(100, Math.round(readyWorkers / totalWorkers * 100)) : 0;
            const isOpen = accessDetailsOpen.get(String(ch.cid)) === true;
            const rows = [
              { name: "Main Bot", avatar: "main_bot.jpg", ...mem.main },
              { name: "Helper Bot", avatar: "helper_bot.jpg", ...mem.helper },
              ...Object.keys(mem.workers || {}).sort((a, b) => Number(a) - Number(b)).map(wid => ({ name: `Worker #${wid}`, avatar: `workers/worker_${encodeURIComponent(wid)}.jpg`, fallbackAvatar: "worker_bot.jpg", ...mem.workers[wid] }))
            ];
            return `
              <article class="access-card" data-state="${state}">
                <div class="access-card-head">
                  <span class="access-channel-mark" data-access-avatar="${esc(ch.cid)}" aria-hidden="true"></span>
                  <div class="access-channel-copy">
                    <div class="access-channel-title" title="${esc(mem.title || ch.channel_name)}">${esc(mem.title || ch.channel_name)}</div>
                    <div class="access-channel-id">${esc(ch.cid)}</div>
                  </div>
                  <span class="access-summary" data-state="${state}">${missingCount ? `${missingCount} missing` : "All accessible"}</span>
                </div>
                <div class="access-coverage">
                  <div class="access-coverage-copy">
                    <span>Worker coverage</span>
                    <span class="access-coverage-count">${totalWorkers ? `${readyWorkers} / ${totalWorkers} ready` : "No workers configured"}</span>
                  </div>
                  ${totalWorkers ? `<div class="access-coverage-track" role="progressbar" aria-label="Worker access coverage" aria-valuemin="0" aria-valuemax="${totalWorkers}" aria-valuenow="${Math.min(readyWorkers, totalWorkers)}"><div class="access-coverage-fill" style="width:${coverage}%"></div></div>` : ""}
                </div>
                <details class="access-details" ${isOpen ? "open" : ""} ontoggle="setAccessDetailsState(${ch.cid}, this.open)">
                  <summary class="access-details-sum">
                    <span class="access-details-sum-left"><span class="access-details-arrow">${TgUI.icon("chevron-down")}</span><span>${TgUI.icon("robot")} Bot &amp; Worker Access</span></span>
                    <span class="access-coverage-count">${rows.filter(r => r.present).length}/${rows.length} OK</span>
                  </summary>
                  <div class="access-members">
                    ${rows.map(r => `
                      <div class="access-member" data-state="${r.present ? "ready" : "missing"}">
                        <img class="access-member-pfp" src="/assets/${r.avatar}${assetVer}" ${r.fallbackAvatar ? `onerror="this.onerror=null;this.src='/assets/${r.fallbackAvatar}${assetVer}'"` : ""} alt="" width="36" height="36" decoding="sync" />
                        <span class="access-member-copy">
                          <span class="access-member-name">${esc(r.name)}</span>
                          <span class="access-member-username">${r.username ? `@${esc(r.username)}` : "Bot account"}</span>
                          ${!r.present && r.status ? `<span class="access-member-reason">${esc(r.status)}</span>` : ""}
                        </span>
                        <span class="access-member-status" data-state="${r.present ? "ready" : "missing"}">${r.present ? (r.status === "administrator" ? "Admin" : r.status === "owner" ? "Owner" : "Member") : "Missing"}</span>
                      </div>
                    `).join("")}
                  </div>
                </details>
              </article>
            `;
          }).join("")
        : `
          <div class="access-empty" role="status">
            <span class="access-empty-icon" aria-hidden="true">${TgUI.icon("circle-nodes")}</span>
            <div>
              <strong>No channels configured</strong>
              <p>Add a channel in Setup to check which bots and workers can access it.</p>
            </div>
          </div>
        `;
      for (const ch of channels) {
        const markEl = box.querySelector(`[data-access-avatar="${ch.cid}"]`);
        const chTitle = (ch.membership && ch.membership.title) || ch.channel_name;
        syncChannelAvatar(markEl, ch.cid, chTitle, ch.logo_url);
      }
    }

    let lastLogLines = [];
    let logScrollPaused = false;

    function renderLogLines() {
      const box = document.getElementById("log-box");
      if (!box) return;
      const q = (document.getElementById("log-search")?.value || "").trim().toLowerCase();
      const visible = q ? lastLogLines.filter(l => l.toLowerCase().includes(q)) : lastLogLines;
      const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
      if (!visible.length) {
        box.innerHTML = '<div class="log-line log-line--muted">No matching log lines.</div>';
      } else {
        box.innerHTML = visible.map(line => {
          let cls = "log-line";
          if (/\[(?:ERROR|CRITICAL)\]/i.test(line)) cls += " log-line--err";
          else if (/\[WARNING\]/i.test(line)) cls += " log-line--warn";
          else if (/\[DEBUG\]/i.test(line)) cls += " log-line--debug";
          return `<div class="${cls}">${esc(line)}</div>`;
        }).join("");
      }
      if (!logScrollPaused && nearBottom) {
        box.scrollTop = box.scrollHeight;
      }
    }

    function jumpToLatestLog() {
      const box = document.getElementById("log-box");
      const btn = document.getElementById("log-scroll-btn");
      logScrollPaused = false;
      if (box) box.scrollTop = box.scrollHeight;
      if (btn) btn.hidden = true;
    }

    function copyVisibleLogs(btn = null) {
      const box = document.getElementById("log-box");
      if (!box || !box.textContent) return;
      TgUI.copyText(box.textContent, { btn, label: "Visible logs" });
    }

    (function bindLogScrollWatcher() {
      const box = document.getElementById("log-box");
      const btn = document.getElementById("log-scroll-btn");
      if (!box || box.dataset.scrollBound) return;
      box.dataset.scrollBound = "1";
      box.addEventListener("scroll", () => {
        const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
        logScrollPaused = !atBottom;
        if (btn) btn.hidden = atBottom;
      });
    })();

    async function loadLogs(btn = null) {
      try {
        await withBtnLoading(btn, async () => {
          const data = await api(`/api/v1/admin/logs?mode=${logMode}&page=${logPage}&per_page=50`);
          const suffix = data.truncated ? " (latest 1 MB)" : "";
          document.getElementById("log-stats").textContent =
            `${fmtBytes(data.size_bytes)}${suffix} • ${data.total_lines} lines • ${data.errors} err / ${data.warnings} warn • Page ${data.page + 1}/${data.total_pages}`;
          lastLogLines = Array.isArray(data.lines) ? data.lines : [];
          renderLogLines();
        });
      } catch (e) { showToast(e.message, "error"); }
    }

    function toggleLogMode() {
      logMode = logMode === "all" ? "err" : "all";
      logPage = 0;
      document.getElementById("log-mode-btn").innerHTML = logMode === "err"
        ? `${TgUI.icon("list")} Show All`
        : `${TgUI.icon("triangle-exclamation")} Errors Only`;
      loadLogs();
    }

    function toggleLogAuto() {
      logAuto = !logAuto;
      const btn = document.getElementById("log-auto-btn");
      btn.innerHTML = `${TgUI.icon("stopwatch")} Auto ${logAuto ? "ON (3s)" : "OFF"}`;
      btn.className = logAuto ? "btn-success" : "";
    }

    function changeLogPage(p) {
      logPage = Math.max(0, p);
      loadLogs();
    }

    async function sendAnalyticsDigest(btn = null) {
      try {
        await withBtnLoading(btn, async () => {
          const res = await api("/api/v1/admin/analytics/digest", { method: "POST" });
          showToast(res.sent ? "Analytics digest sent to LOG_CHANNEL" : "LOG_CHANNEL not configured", res.sent ? "success" : "warning");
        });
      } catch (e) {
        showToast(e.message, "error");
      }
    }

