    function renderWorkers(workers) {
      const grid = document.getElementById("workers-grid");
      const busyCount = workers.filter(worker => worker.status === "busy").length;
      const totalLoad = workers.reduce((sum, worker) => sum + Math.max(0, Number(worker.load) || 0), 0);

      document.getElementById("worker-connected-count").textContent = String(workers.length);
      document.getElementById("worker-busy-count").textContent = String(busyCount);
      document.getElementById("worker-load-total").textContent = String(totalLoad);

      grid.innerHTML = workers.length
        ? workers.map(worker => {
            const state = worker.status === "busy" ? "busy" : "idle";
            const load = Math.max(0, Number(worker.load) || 0);
            return `
              <article class="worker-card" data-state="${state}">
                <div class="worker-card-head">
                  <img class="worker-card-pfp" src="/assets/worker_bot.jpg?v=__ASSET_VER__" alt="" width="48" height="48" loading="lazy" decoding="async" />
                  <div class="worker-card-ident">
                    <span class="worker-card-number">Worker #${esc(worker.id)}</span>
                    <span class="worker-card-username">@${esc(worker.username)}</span>
                  </div>
                  <span class="worker-status" data-state="${state}">${state}</span>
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
              ...Object.keys(mem.workers || {}).sort((a, b) => Number(a) - Number(b)).map(wid => ({ name: `Worker #${wid}`, avatar: "worker_bot.jpg", ...mem.workers[wid] }))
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
                    <span class="access-details-sum-left"><span class="access-details-arrow">▸</span><span>🤖 Bot &amp; Worker Access</span></span>
                    <span class="access-coverage-count">${rows.filter(r => r.present).length}/${rows.length} OK</span>
                  </summary>
                  <div class="access-members">
                    ${rows.map(r => `
                      <div class="access-member" data-state="${r.present ? "ready" : "missing"}">
                        <img class="access-member-pfp" src="/assets/${r.avatar}?v=__ASSET_VER__" alt="" width="36" height="36" loading="lazy" decoding="async" />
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
            <span class="access-empty-icon" aria-hidden="true">◉</span>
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
      box.textContent = visible.length ? visible.join("\n") : "No matching log lines.";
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
      } catch (e) { showToast("❌ " + e.message); }
    }

    function toggleLogMode() {
      logMode = logMode === "all" ? "err" : "all";
      logPage = 0;
      document.getElementById("log-mode-btn").textContent = logMode === "err" ? "📋 Show All" : "⚠️ Errors Only";
      loadLogs();
    }

    function toggleLogAuto() {
      logAuto = !logAuto;
      const btn = document.getElementById("log-auto-btn");
      btn.textContent = logAuto ? "⏱ Auto ON (3s)" : "⏱ Auto OFF";
      btn.className = logAuto ? "btn-success" : "";
    }

    function changeLogPage(p) {
      logPage = Math.max(0, p);
      loadLogs();
    }

