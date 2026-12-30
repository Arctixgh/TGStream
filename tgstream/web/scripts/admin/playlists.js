    function setPlaylistChannelPickerOpen(open, focusSelected = false) {
      const picker = document.getElementById("pl-channel-picker");
      const trigger = document.getElementById("pl-channel-trigger");
      const menu = document.getElementById("pl-channel-menu");
      if (!picker || !trigger || !menu) return;
      picker.classList.toggle("is-open", open);
      trigger.setAttribute("aria-expanded", String(open));
      menu.hidden = !open;
      if (open && focusSelected) {
        const selected = Array.from(menu.children).find(option => option.getAttribute("aria-selected") === "true");
        (selected || menu.firstElementChild || trigger).focus();
      }
    }

    function togglePlaylistChannelPicker() {
      const menu = document.getElementById("pl-channel-menu");
      setPlaylistChannelPickerOpen(Boolean(menu && menu.hidden), true);
    }

    function focusPlaylistPickerOption(step, current) {
      const menu = document.getElementById("pl-channel-menu");
      const options = menu ? Array.from(menu.children) : [];
      if (!options.length) return;
      const currentIndex = options.indexOf(current);
      const nextIndex = currentIndex < 0
        ? (step < 0 ? options.length - 1 : 0)
        : (currentIndex + step + options.length) % options.length;
      options[nextIndex].focus();
    }

    function handlePlaylistPickerTriggerKeydown(event) {
      if (event.key === "Escape") {
        event.preventDefault();
        setPlaylistChannelPickerOpen(false);
        return;
      }
      if (!["ArrowDown", "ArrowUp", "Enter", " "].includes(event.key)) return;
      event.preventDefault();
      const menu = document.getElementById("pl-channel-menu");
      if (menu && menu.hidden) {
        setPlaylistChannelPickerOpen(true);
        const step = event.key === "ArrowUp" ? -1 : 1;
        focusPlaylistPickerOption(step);
      } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        focusPlaylistPickerOption(event.key === "ArrowUp" ? -1 : 1, event.target);
      }
    }

    function handlePlaylistPickerMenuKeydown(event) {
      const option = event.target.closest("[role='option']");
      if (!option) return;
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        focusPlaylistPickerOption(event.key === "ArrowUp" ? -1 : 1, option);
      } else if (event.key === "Home" || event.key === "End") {
        event.preventDefault();
        const menu = document.getElementById("pl-channel-menu");
        const options = menu ? Array.from(menu.children) : [];
        (event.key === "Home" ? options[0] : options[options.length - 1])?.focus();
      } else if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        option.click();
      } else if (event.key === "Escape") {
        event.preventDefault();
        setPlaylistChannelPickerOpen(false);
        document.getElementById("pl-channel-trigger")?.focus();
      } else if (event.key === "Tab") {
        setPlaylistChannelPickerOpen(false);
      }
    }

    function selectPlaylistChannel(cid) {
      const sel = document.getElementById("pl-cid");
      const nextCid = String(cid);
      const changed = sel.value !== nextCid;
      sel.value = nextCid;
      plRangesOpen = false;
      setPlaylistChannelPickerOpen(false);
      document.getElementById("pl-channel-trigger")?.focus();
      if (changed) {
        if (overviewData && Array.isArray(overviewData.channels)) {
          renderPlaylistSelector(overviewData.channels);
        }
        const itemsBox = document.getElementById("pl-items");
        if (itemsBox) {
          itemsBox.innerHTML = `<div class="pl-empty-state">${TgUI.icon("spinner")} Loading playlist…</div>`;
        }
        sel.dispatchEvent(new Event("change", { bubbles: true }));
      }
    }

    function renderPlaylistChannelPicker(channels, selectedCid) {
      const trigger = document.getElementById("pl-channel-trigger");
      const menu = document.getElementById("pl-channel-menu");
      const avatar = document.getElementById("pl-channel-selected-avatar");
      const name = document.getElementById("pl-channel-selected-name");
      const id = document.getElementById("pl-channel-selected-id");
      if (!trigger || !menu || !avatar || !name || !id) return;

      const selected = channels.find(ch => String(ch.cid) === String(selectedCid));
      trigger.disabled = !channels.length;
      if (selected) {
        name.textContent = selected.channel_name || `Channel ${selected.cid}`;
        id.textContent = selected.cid;
        syncChannelAvatar(avatar, selected.cid, selected.channel_name, selected.logo_url);
      } else {
        name.textContent = channels.length ? "Select a channel" : "No channels";
        id.textContent = "";
        avatar.dataset.avatarState = "";
        avatar.innerHTML = TgUI.icon("tv");
        setPlaylistChannelPickerOpen(false);
      }

      const signature = JSON.stringify(channels.map(ch => [
        String(ch.cid), String(ch.channel_name || ""), String(ch.logo_url || "")
      ]));
      if (menu.dataset.signature !== signature) {
        const focusedCid = menu.contains(document.activeElement)
          ? document.activeElement.dataset.channelId
          : null;
        menu.innerHTML = channels.map(ch => `
          <div class="channel-picker-option" role="option" tabindex="-1" data-channel-id="${esc(ch.cid)}"
            onclick="selectPlaylistChannel(this.dataset.channelId)">
            <span class="channel-picker-avatar" data-channel-avatar aria-hidden="true"></span>
            <span class="channel-picker-text">
              <span class="channel-picker-name">${esc(ch.channel_name || `Channel ${ch.cid}`)}</span>
              <span class="channel-picker-id">${esc(ch.cid)}</span>
            </span>
          </div>
        `).join("");
        menu.dataset.signature = signature;
        channels.forEach((ch, index) => {
          const optionAvatar = menu.children[index]?.querySelector("[data-channel-avatar]");
          syncChannelAvatar(optionAvatar, ch.cid, ch.channel_name, ch.logo_url);
        });
        if (focusedCid && !menu.hidden) {
          Array.from(menu.children).find(option => option.dataset.channelId === focusedCid)?.focus();
        }
      }

      Array.from(menu.children).forEach(option => {
        option.setAttribute("aria-selected", String(option.dataset.channelId === String(selectedCid)));
      });
    }

    document.addEventListener("click", event => {
      const picker = document.getElementById("pl-channel-picker");
      if (picker && !picker.contains(event.target)) setPlaylistChannelPickerOpen(false);
      const plRangeWrap = event.target.closest(".pl-pager-wrap");
      if (!plRangeWrap && typeof plRangesOpen !== "undefined" && plRangesOpen) {
        plRangesOpen = false;
        document.getElementById("pl-ranges-panel")?.classList.remove("open");
        document.getElementById("pl-page-btn")?.setAttribute("aria-expanded", "false");
      }
      const jmRangeWrap = event.target.closest(".jm-range-wrap");
      if (!jmRangeWrap && typeof jmRangesOpen !== "undefined" && jmRangesOpen) {
        jmRangesOpen = false;
        const menu = document.getElementById("jm-ranges-menu");
        if (menu) menu.hidden = true;
        document.getElementById("jm-page-btn")?.setAttribute("aria-expanded", "false");
      }
    });

    const playlistQueue = document.querySelector(".pl-track-queue");
    const playlistQueueToggleLabel = document.getElementById("pl-track-toggle-label");
    if (playlistQueue) {
      playlistQueue.open = false;
    }
    if (playlistQueue && playlistQueueToggleLabel) {
      playlistQueue.addEventListener("toggle", () => {
        playlistQueueToggleLabel.textContent = playlistQueue.open ? "Hide tracks" : "Browse tracks";
      });
    }

    function renderPlaylistSelector(channels) {
      const sel = document.getElementById("pl-cid");
      const prev = sel.value;
      const hasChannels = channels.length > 0;
      document.getElementById("pl-no-channels").hidden = hasChannels;
      document.getElementById("pl-shell").hidden = !hasChannels;
      sel.innerHTML = channels.map(ch => `<option value="${ch.cid}">${esc(ch.channel_name)} (${ch.cid})</option>`).join("");
      if (prev && channels.some(c => String(c.cid) === String(prev))) sel.value = prev;
      renderPlaylistChannelPicker(channels, sel.value);

      const cid = sel.value;
      const ch = channels.find(c => String(c.cid) === String(cid));
      const box = document.getElementById("pl-actions");
      const pageBtn = document.getElementById("pl-page-btn");
      const plAvatar = document.getElementById("pl-avatar");
      const badge = document.getElementById("pl-state-badge");
      if (ch) {
        syncChannelAvatar(plAvatar, ch.cid, ch.channel_name, ch.logo_url);
      } else if (plAvatar) {
        plAvatar.dataset.avatarState = "";
        plAvatar.innerHTML = TgUI.icon("list");
      }
      if (!ch) {
        box.innerHTML = "";
        document.getElementById("pl-items").innerHTML = "";
        const ranges = document.getElementById("pl-ranges-panel");
        ranges.innerHTML = "";
        ranges.classList.remove("open");
        plLastRanges = [];
        plRangesOpen = false;
        if (pageBtn) {
          pageBtn.disabled = true;
          pageBtn.setAttribute("aria-expanded", "false");
        }
        document.getElementById("pl-title").textContent = "Playlist Studio";
        document.getElementById("pl-meta").textContent = "Add a channel to manage its playlist";
        document.getElementById("pl-search").value = "";
        if (badge) {
          badge.className = "badge idle";
          badge.textContent = "IDLE";
        }
        document.getElementById("pl-stat-total").textContent = "—";
        document.getElementById("pl-stat-playing").textContent = "—";
        document.getElementById("pl-stat-scan").textContent = "—";
        document.getElementById("pl-stat-latest").textContent = "—";
        return;
      }

      const plist = ch.playlist || {};
      const pState = String(plist.state || "stopped").toLowerCase();
      const scheduledOff = Boolean(plist.scheduled_off);
      const displayState = scheduledOff ? "scheduled off" : pState;
      const isRunning = Boolean(plist.running);
      const isPaused = Boolean(plist.paused) || pState === "paused";
      const scheduledDisabled = scheduledOff ? 'disabled title="Unavailable during scheduled off-hours"' : "";
      if (badge) {
        badge.className = `badge ${scheduledOff || isPaused ? "paused" : (isRunning ? "live" : "idle")}`;
        badge.textContent = displayState.toUpperCase();
      }
      const statTotal = document.getElementById("pl-stat-total");
      if (statTotal) statTotal.textContent = String((ch.player && ch.player.playlist_size) ?? plist.total ?? "0");
      const statPlay = document.getElementById("pl-stat-playing");
      if (statPlay) {
        const curIdx = (ch.player && ch.player.current_index) || 0;
        const curMid = (ch.player && ch.player.current_id) || (ch.stream && ch.stream.msg_id) || "—";
        statPlay.textContent = curMid !== "—" ? `#${curIdx} · Msg ${curMid}` : "—";
      }
      const statScan = document.getElementById("pl-stat-scan");
      if (statScan) {
        const scanIn = plist.next_scan_in;
        statScan.textContent = scheduledOff
          ? "Scheduled off"
          : (scanIn != null ? `${pState} (${scanIn}s)` : pState);
      }
      const statLatest = document.getElementById("pl-stat-latest");
      if (statLatest) statLatest.textContent = plist.latest_id ? `Msg ${plist.latest_id}` : "—";

      box.innerHTML = `
        ${isRunning || isPaused
          ? `<button type="button" class="btn-danger" onclick="playlistAction(${ch.cid}, 'stop', true)">${TgUI.icon("stop")} Stop Scanner</button>`
          : `<button type="button" class="btn-success" ${scheduledDisabled} onclick="playlistAction(${ch.cid}, 'start')">${TgUI.icon("play")} Start Scanner</button>`
        }
        ${isPaused
          ? `<button type="button" class="btn-success" ${scheduledDisabled} onclick="playlistAction(${ch.cid}, 'resume')">${TgUI.icon("play")} Resume</button>`
          : (isRunning
            ? `<button type="button" onclick="playlistAction(${ch.cid}, 'pause')">${TgUI.icon("pause")} Pause</button>`
            : `<button type="button" disabled title="Scanner is stopped">${TgUI.icon("pause")} Pause</button>`)
        }
        <button type="button" class="btn-primary" ${scheduledDisabled} onclick="playlistAction(${ch.cid}, 'scan')">${TgUI.icon("magnifying-glass")} Scan Now</button>
        <button type="button" ${scheduledDisabled} onclick="playlistAction(${ch.cid}, 'restart', true)">${TgUI.icon("rotate")} Restart</button>
        <button type="button" class="btn-danger" onclick="playlistAction(${ch.cid}, 'clear', true)">${TgUI.icon("broom")} Clear All</button>
        <button type="button" onclick="openJumpBrowser(${ch.cid})">${TgUI.icon("folder-open")} Full Browser</button>
      `;

      const failedCard = document.getElementById("pl-failed-card");
      const failedBadge = document.getElementById("pl-failed-badge");
      const failedList = document.getElementById("pl-failed-list");
      const failedTracks = Array.isArray(ch.failed_tracks) ? ch.failed_tracks : [];
      if (failedCard && failedBadge && failedList) {
        failedCard.hidden = failedTracks.length === 0;
        failedBadge.textContent = String(failedTracks.length);
        failedList.innerHTML = failedTracks.map(ft => `
          <div class="pl-item">
            <div class="pl-failed-copy">
              <div class="pl-failed-name"><strong>Msg #${esc(ft.msg_id)}</strong><span class="badge paused">${esc(ft.count || 1)}×</span></div>
              ${ft.file_name ? `<div class="pl-failed-file">${esc(ft.file_name).replace(/([_.-])/g, "$1<wbr>")}</div>` : ""}
              <div class="ch-sub" style="white-space:normal">${esc(ft.reason || "Playback error")}</div>
            </div>
            <div class="pl-failed-actions">
              <button type="button" class="btn-sm" onclick="dismissFailedTrack(${ch.cid}, ${ft.msg_id}, false)">${TgUI.icon("xmark")} Dismiss</button>
              <button type="button" class="btn-sm btn-danger" onclick="dismissFailedTrack(${ch.cid}, ${ft.msg_id}, true)">${TgUI.icon("trash")} Remove from Playlist</button>
            </div>
          </div>
        `).join("");
      }
    }

    async function dismissFailedTrack(cid, msgId, removePlaylist) {
      if (removePlaylist && !confirm(`Remove Msg #${msgId} from the local playlist? (Your Telegram channel will NOT be modified.)`)) {
        return;
      }
      try {
        const q = removePlaylist ? "?remove_playlist=true" : "";
        const data = await api(`/api/v1/admin/channel/${cid}/failed/${msgId}${q}`, { method: "DELETE" });
        if (data.overview) applyOverview(data.overview);
        if (removePlaylist) loadPlaylistItems(plOffset, true);
        showToast(removePlaylist ? `🗑 Removed Msg #${msgId} from playlist` : `✅ Dismissed Msg #${msgId}`);
      } catch (e) { showToast("❌ " + e.message); }
    }

    async function clearAllFailedTracks() {
      const cid = document.getElementById("pl-cid")?.value;
      if (!cid) return;
      try {
        const data = await api(`/api/v1/admin/channel/${cid}/failed`, { method: "DELETE" });
        if (data.overview) applyOverview(data.overview);
        showToast("✅ Cleared quarantine list");
      } catch (e) { showToast("❌ " + e.message); }
    }

    async function playlistAction(cid, action, needConfirm = false) {
      if (needConfirm && !confirm(`Confirm playlist ${action.toUpperCase()} for ${cid}?`)) return;
      try {
        const res = await api(`/api/v1/admin/channel/${cid}/playlist/${action}`, { method: "POST" });
        overviewData = res.overview;
        renderOverview();
        loadPlaylistItems(0);
        showToast(`✅ Playlist ${action} executed`);
      } catch (e) { showToast("❌ " + e.message); }
    }

    function togglePlaylistAuto() {
      plAuto = !plAuto;
      const btn = document.getElementById("pl-auto-btn");
      if (btn) {
        btn.innerHTML = `${TgUI.icon("stopwatch")} Auto ${plAuto ? "ON (3s)" : "OFF"}`;
        btn.className = plAuto ? "btn-success" : "";
      }
      if (plAuto) loadPlaylistItems(plOffset, true);
    }

    function togglePlaylistRanges() {
      if (!plLastRanges.length) return;
      plRangesOpen = !plRangesOpen;
      const box = document.getElementById("pl-ranges-panel");
      if (box) box.classList.toggle("open", plRangesOpen);
      document.getElementById("pl-page-btn")?.setAttribute("aria-expanded", String(plRangesOpen));
      if (plRangesOpen) {
        positionPlaylistRangeMenu(box, document.getElementById("pl-page-btn"));
        box?.querySelector("button")?.focus();
      }
    }

    function jumpToCurrentPlaylistPage() {
      const cid = document.getElementById("pl-cid").value;
      const chObj = overviewData && (overviewData.channels || []).find(c => String(c.cid) === String(cid));
      const idx = Math.max(0, Number((chObj && chObj.player && chObj.player.current_index) || 1) - 1);
      const pageOffset = Math.floor(idx / 60) * 60;
      const searchInp = document.getElementById("pl-search");
      if (searchInp && searchInp.value) searchInp.value = "";
      plRangesOpen = false;
      loadPlaylistItems(pageOffset);
    }

    async function loadPlaylistItems(offset = 0, silent = false) {
      const cid = document.getElementById("pl-cid").value;
      const q = document.getElementById("pl-search").value || "";
      if (!cid) return;
      const rangesPanel = document.getElementById("pl-ranges-panel");
      if (rangesPanel) rangesPanel.classList.toggle("open", plRangesOpen);
      document.getElementById("pl-page-btn")?.setAttribute("aria-expanded", String(plRangesOpen));
      const chObj = overviewData && (overviewData.channels || []).find(c => String(c.cid) === String(cid));
      if (chObj) {
        syncChannelAvatar(document.getElementById("pl-avatar"), chObj.cid, chObj.channel_name, chObj.logo_url);
      }
      plOffset = Math.max(0, offset);
      try {
        const data = await api(`/api/v1/admin/channel/${cid}/playlist/items?offset=${plOffset}&limit=60&q=${encodeURIComponent(q)}`);
        plOffset = Number(data.offset || 0);
        const total = Number(data.total || 0);
        const totalPages = Math.max(1, Math.ceil(total / 60));
        const curPage = Math.min(totalPages, Math.floor(plOffset / 60) + 1);
        const rangeStart = total ? plOffset + 1 : 0;
        const rangeEnd = plOffset + data.items.length;

        document.getElementById("pl-title").textContent = data.channel_name || `Playlist (${cid})`;
        document.getElementById("pl-meta").textContent = `Channel ${cid} • Showing ${rangeStart}–${rangeEnd} of ${total}${q ? ` (filtered from ${data.full_total})` : ""}`;
        const rangeSub = document.getElementById("pl-range-sub");
        if (rangeSub) {
          rangeSub.textContent = data.items.length
            ? `Page ${curPage} of ${totalPages} • ${total.toLocaleString()} ${total === 1 ? "track" : "tracks"}`
            : "No tracks found • Clear filter to retry";
        }
        const statTotal = document.getElementById("pl-stat-total");
        if (statTotal && data.full_total !== undefined) statTotal.textContent = String(data.full_total);

        const prevBtn = document.getElementById("pl-prev-btn");
        const nextBtn = document.getElementById("pl-next-btn");
        const pageBtn = document.getElementById("pl-page-btn");
        const pageCurrent = document.getElementById("pl-page-current");
        if (prevBtn) prevBtn.disabled = plOffset <= 0;
        if (nextBtn) nextBtn.disabled = plOffset + 60 >= total;
        if (pageCurrent) pageCurrent.textContent = `${curPage}/${totalPages}`;

        plLastRanges = q ? [] : (data.ranges || []);
        const rangesBox = document.getElementById("pl-ranges-panel");
        if (rangesBox) {
          if (!plLastRanges.length) {
            plRangesOpen = false;
            rangesBox.classList.remove("open");
            rangesBox.innerHTML = "";
          } else {
            rangesBox.classList.toggle("open", plRangesOpen);
            rangesBox.innerHTML = plLastRanges.map(r => {
              const isActiveRange = plOffset >= r.offset && plOffset < r.end;
              return `<button type="button" class="${isActiveRange ? "btn-primary" : ""}" onclick="plRangesOpen=false;loadPlaylistItems(${r.offset})">${esc(r.label)}</button>`;
            }).join("");
            if (plRangesOpen) {
              positionPlaylistRangeMenu(rangesBox, pageBtn);
            }
          }
        }
        if (pageBtn) {
          pageBtn.disabled = plLastRanges.length <= 1;
          pageBtn.setAttribute("aria-expanded", String(plRangesOpen));
        }

        const box = document.getElementById("pl-items");
        box.innerHTML = data.items.length
          ? data.items.map(it => {
              const stateCls = it.is_current ? " is-current" : (it.is_next ? " is-next" : "");
              const isQueued = Boolean(it.is_queued);
              const badgeHtml = it.is_current
                ? `<span class="badge live">${TgUI.icon("play")} NOW</span>`
                : (it.is_next ? `<span class="badge buffering">${TgUI.icon("forward-step")} NEXT</span>` : "");
              const queueButtonHtml = isQueued
                ? `<button type="button" class="btn-sm btn-warn" onclick="unqueuePlaylistItemNext(${cid}, ${it.msg_id})" title="Remove from play-next queue">${TgUI.icon("reply")} Unqueue</button>`
                : `<button type="button" class="btn-sm" onclick="queuePlaylistItemNext(${cid}, ${it.msg_id})" title="Add to play-next queue">${TgUI.icon("forward-step")} Queue</button>`;
              return `
                <div class="pl-track-card${stateCls}">
                  <div class="pl-track-top">
                    <span class="pl-idx-pill">#${it.index}</span>
                    <span style="display:flex;align-items:center;gap:6px">
                      ${badgeHtml}
                      <button type="button" class="btn-danger" style="padding:3px 7px;min-height:24px;font-size:0.72rem" onclick="removePlaylistItem(${cid}, ${it.msg_id})" title="Remove track" aria-label="Remove track">${TgUI.icon("trash")}</button>
                    </span>
                  </div>
                  <div class="pl-track-mid">
                    <span class="pl-track-mid-id">Msg ${it.msg_id}</span>
                    <span class="ch-sub">Track ${it.index}</span>
                  </div>
                  <div class="pl-track-btns">
                    <button type="button" onclick="previewJumpTrack(${cid}, ${it.msg_id})" title="Preview Cover & Details">${TgUI.icon("eye")} Details</button>
                    <button type="button" class="btn-primary" onclick="jumpTo(${cid}, ${it.msg_id}, true)">${TgUI.icon("play")} Play</button>
                    ${queueButtonHtml}
                    <button type="button" onclick="copyText('${it.msg_id}', 'Msg ID')" title="Copy Msg ID" aria-label="Copy message ID">${TgUI.icon("copy", "regular")}</button>
                  </div>
                </div>
              `;
            }).join("")
          : `<div class="pl-empty-state">${TgUI.icon("box-open")} No matching tracks found in this playlist.</div>`;
      } catch (e) { if (!silent) showToast("❌ " + e.message); }
    }

    async function queuePlaylistItemNext(cid, msgId) {
      try {
        const data = await api(`/api/v1/admin/channel/${cid}/queue-next`, {
          method: "POST",
          body: JSON.stringify({ msg_id: msgId }),
        });
        if (data.overview) {
          overviewData = data.overview;
          renderOverview();
        }
        await loadPlaylistItems(plOffset, true);
        showToast(`⏭ Queued Msg ${msgId} next`);
      } catch (e) { showToast("❌ " + e.message); }
    }

    async function unqueuePlaylistItemNext(cid, msgId) {
      try {
        const data = await api(`/api/v1/admin/channel/${cid}/queue-next/${msgId}`, {
          method: "DELETE",
        });
        if (data.overview) {
          overviewData = data.overview;
          renderOverview();
        }
        await loadPlaylistItems(plOffset, true);
        showToast(data.removed ? `↩ Removed Msg ${msgId} from queue` : `ℹ Msg ${msgId} was no longer queued`);
      } catch (e) { showToast("❌ " + e.message); }
    }

    async function removePlaylistItem(cid, msgId) {
      if (!confirm(`Remove message ${msgId} from playlist?`)) return;
      try {
        const res = await api(`/api/v1/admin/channel/${cid}/playlist/${msgId}`, { method: "DELETE" });
        overviewData = res.overview;
        renderOverview();
        loadPlaylistItems(plOffset);
        showToast("🗑 Removed " + msgId);
      } catch (e) { showToast("❌ " + e.message); }
    }

