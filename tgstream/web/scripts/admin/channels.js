    const chBreakdownOpen = new Map();
    const chSchedOpen = new Map();
    const chQueueOpen = new Map();
    const chCoverCache = new Map();
    const chLogoCache = new Map();
    const channelFilenameMeasureContext = document.createElement("canvas").getContext("2d");

    function fitChannelFilenames() {
      if (!channelFilenameMeasureContext) return;

      for (const filename of document.querySelectorAll("#channels-grid .filename-value")) {
        const fullName = filename.dataset.fullFilename || "";
        const availableWidth = filename.clientWidth;
        if (!availableWidth) continue;

        const style = getComputedStyle(filename);
        channelFilenameMeasureContext.font = `${style.fontStyle} ${style.fontVariant} ${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
        const characters = Array.from(fullName);
        if (channelFilenameMeasureContext.measureText(fullName).width <= availableWidth) {
          filename.textContent = fullName;
          continue;
        }

        let minKept = 0;
        let maxKept = Math.max(0, characters.length - 1);
        while (minKept < maxKept) {
          const kept = Math.ceil((minKept + maxKept) / 2);
          const prefixLength = Math.ceil(kept / 2);
          const suffixLength = Math.floor(kept / 2);
          const candidate = characters.slice(0, prefixLength).join("")
            + "…"
            + (suffixLength ? characters.slice(-suffixLength).join("") : "");
          if (channelFilenameMeasureContext.measureText(candidate).width <= availableWidth) {
            minKept = kept;
          } else {
            maxKept = kept - 1;
          }
        }

        const prefixLength = Math.ceil(minKept / 2);
        const suffixLength = Math.floor(minKept / 2);
        filename.textContent = characters.slice(0, prefixLength).join("")
          + "…"
          + (suffixLength ? characters.slice(-suffixLength).join("") : "");
      }
    }

    window.addEventListener("resize", fitChannelFilenames);
    if ("ResizeObserver" in window) {
      new ResizeObserver(fitChannelFilenames).observe(document.getElementById("channels-grid"));
    }

    function syncChannelAvatar(avatarEl, cid, name, logoUrl) {
      if (!avatarEl) return;
      const cidKey = cid != null ? String(cid) : "";
      const initial = String(name || "C").trim().charAt(0).toUpperCase() || "C";
      const known = cidKey ? (chLogoCache.get(cidKey) || "pending") : "none";
      const wantState = `${cidKey}:${known === "missing" ? "missing" : (logoUrl ? "img" : "none")}:${initial}`;
      if (avatarEl.dataset.avatarState === wantState) return;
      avatarEl.dataset.avatarState = wantState;
      avatarEl.innerHTML = "";
      const span = document.createElement("span");
      span.textContent = initial;
      avatarEl.appendChild(span);
      const fallbackSrc = "/assets/channel_fallback.png";
      const img = document.createElement("img");
      img.alt = "";
      if (logoUrl && known !== "missing") {
        img.src = logoUrl;
        img.onload = () => {
          if (cidKey) chLogoCache.set(cidKey, "ok");
        };
        img.onerror = () => {
          if (cidKey) chLogoCache.set(cidKey, "missing");
          img.onerror = () => img.remove();
          img.src = fallbackSrc;
        };
      } else {
        img.src = fallbackSrc;
        img.onerror = () => img.remove();
      }
      avatarEl.appendChild(img);
    }

    function setBreakdownState(cid, isOpen) {
      chBreakdownOpen.set(String(cid), Boolean(isOpen));
    }

    function setSchedOpenState(cid, isOpen, details = null) {
      chSchedOpen.set(String(cid), Boolean(isOpen));
      const panel = details || document.querySelector(`.ch-sched-details[data-cid="${String(cid)}"]`);
      const arrow = panel && panel.querySelector(".ch-breakdown-arrow");
      if (arrow) {
        arrow.classList.toggle("is-open", Boolean(isOpen));
        arrow.style.transform = isOpen ? "rotate(180deg)" : "rotate(0deg)";
      }
    }

    function setQueueOpenState(cid, isOpen) {
      chQueueOpen.set(String(cid), Boolean(isOpen));
    }

    function openCurrentPreview(cid) {
      const ch = overviewData && (overviewData.channels || []).find(c => String(c.cid) === String(cid));
      const msgId = ch && ch.stream && ch.stream.msg_id ? Number(ch.stream.msg_id) : 0;
      if (msgId > 0) previewJumpTrack(cid, msgId);
      else openJumpBrowser(cid);
    }

    function syncChannelCover(coverBox, ch, trackStr, durStr) {
      if (!coverBox) return;
      const cidKey = String(ch.cid);
      const rawId = ch.stream && ch.stream.msg_id ? Number(ch.stream.msg_id) : 0;
      const msgId = Number.isFinite(rawId) && rawId > 0 ? rawId : 0;
      const msgKey = msgId > 0 ? String(msgId) : "";
      const thumbUrl = msgId > 0 ? (ch.stream.thumb_url || `/api/v1/admin/channel/${ch.cid}/message/${msgId}/thumb`) : "";

      if (coverBox.dataset.msgId === msgKey) {
        const trackPill = coverBox.querySelector('[data-pill="track"]');
        if (trackPill) trackPill.textContent = trackStr;
        const durPill = coverBox.querySelector('[data-pill="dur"]');
        if (durPill) {
          durPill.style.display = durStr !== "—" ? "" : "none";
          durPill.innerHTML = durStr !== "—" ? `${TgUI.icon("stopwatch")} ${esc(durStr)}` : "";
        }
        return;
      }

      coverBox.dataset.msgId = msgKey;
      coverBox.classList.toggle("clickable", msgId > 0);
      coverBox.title = msgId > 0 ? `Click for full preview of Msg #${msgId}` : "";

      if (!msgId) {
        coverBox.innerHTML = `<div class="ch-cover-empty">${TgUI.icon("film")} No active track</div>`;
        return;
      }

      const durHtml = `<span class="cover-pill br" data-pill="dur" style="${durStr !== "—" ? "" : "display:none"}">${durStr !== "—" ? `${TgUI.icon("stopwatch")} ${esc(durStr)}` : ""}</span>`;
      const pillsHtml = `
        <span class="cover-pill tl">#${esc(msgId)}</span>
        <span class="cover-pill tr" data-pill="track">${esc(trackStr)}</span>
        <span class="cover-pill bl">${TgUI.icon("magnifying-glass")} Details</span>
        ${durHtml}
      `;

      const cached = chCoverCache.get(cidKey);
      if (cached && cached.msgId === msgKey && cached.state === "missing") {
        coverBox.innerHTML = `<div class="ch-cover-empty">${TgUI.icon("film")} No cover / thumbnail available</div>${pillsHtml}`;
        return;
      }

      coverBox.innerHTML = `<span class="spinner" data-cover-spin="1" style="width:22px;height:22px;border-width:2.5px"></span>${pillsHtml}`;
      const img = document.createElement("img");
      img.alt = `Cover for Msg ${msgId}`;
      img.src = thumbUrl;
      img.onload = () => {
        if (coverBox.dataset.msgId !== msgKey) return;
        chCoverCache.set(cidKey, { msgId: msgKey, state: "ok" });
        const sp = coverBox.querySelector('[data-cover-spin="1"]');
        if (sp) sp.remove();
      };
      img.onerror = () => {
        if (coverBox.dataset.msgId !== msgKey) return;
        chCoverCache.set(cidKey, { msgId: msgKey, state: "missing" });
        img.remove();
        const sp = coverBox.querySelector('[data-cover-spin="1"]');
        if (sp) sp.remove();
        const emp = document.createElement("div");
        emp.className = "ch-cover-empty";
        emp.innerHTML = `${TgUI.icon("film")} No cover / thumbnail available`;
        coverBox.insertBefore(emp, coverBox.firstChild);
      };
      coverBox.insertBefore(img, coverBox.firstChild);
    }

    function renderChannels(channels) {
      const grid = document.getElementById("channels-grid");
      const active = document.activeElement;
      if (active && grid.contains(active) && active.tagName === "INPUT") return;

      if (!channels.length) {
        grid.innerHTML = '<div class="card empty-state">No channels registered yet. Add a Channel ID above.</div>';
        return;
      }

      const wantKey = channels.map(c => String(c.cid)).join(",");
      const curCards = Array.from(grid.children).filter(el => el.dataset && el.dataset.cid);
      const curKey = curCards.map(el => el.dataset.cid).join(",");

      if (curKey !== wantKey) {
        grid.innerHTML = channels.map(ch => {
          const isOpen = chBreakdownOpen.get(String(ch.cid)) === true;
          const isScheduled = ch.stream_state === "scheduled" || Boolean(ch.schedule_active);
          const isSchedulePaused = Boolean(ch.schedule_paused);
          const isRunning = Boolean(ch.controller && ch.controller.running);
          const isPaused = Boolean(ch.controller && ch.controller.paused);
          const isSleeping = Boolean(ch.controller && ch.controller.paused_idle && !isPaused);
          const cardState = isSchedulePaused ? "scheduled-paused" :
                            ch.schedule_active && isSleeping ? "schedule-sleeping" :
                            isScheduled && isSleeping ? "scheduled-sleeping" :
                            ch.schedule_active ? "schedule" :
                            isScheduled ? "scheduled" :
                            (isRunning && !isPaused && !isSleeping) ? "live" :
                            isSleeping ? "sleeping" :
                            isPaused ? "paused" :
                            (ch.stream && ch.stream.running) ? "buffering" : "idle";
          return `
            <article class="card" data-cid="${ch.cid}" data-state="${cardState}">
              <div class="card-head">
                <div class="ch-ident">
                  <div class="ch-avatar" data-slot="avatar"></div>
                  <div style="min-width:0;flex:1 1 0%">
                    <div class="ch-title" data-slot="title"></div>
                    <div class="ch-sub" data-slot="sub"></div>
                  </div>
                </div>
                <span class="badge" data-slot="badge"></span>
              </div>

              <details class="ch-breakdown" ${isOpen ? "open" : ""} ontoggle="setBreakdownState(${ch.cid}, this.open)">
                <summary class="ch-breakdown-sum">
                  <span class="ch-breakdown-sum-left"><span class="ch-breakdown-arrow">${TgUI.icon("chevron-down")}</span><span>${TgUI.icon("film")}Now Playing &amp; Breakdown</span></span>
                  <span class="ch-breakdown-tag" data-slot="sum-tag"></span>
                </summary>
                <div class="ch-breakdown-body">
                  <div class="ch-cover-box" data-slot="cover" data-msg-id="__init__" onclick="openCurrentPreview(${ch.cid})"></div>
                  <div class="kv-list" data-slot="kv"></div>
                  <div class="seek-meta">
                    <span data-slot="time-elapsed">0:00</span>
                    <span class="seek-cd-pill" data-slot="seek-cd"></span>
                    <span data-slot="time-dur">—</span>
                  </div>
                  <div class="progress-track" data-slot="progress-track" onpointerdown="startSeekDrag(event, ${ch.cid})" onpointermove="previewSeekHover(event, ${ch.cid})" onpointerleave="hideSeekPreview(this)" title="Drag or click to seek">
                    <div class="progress-fill" data-slot="progress" style="width:0%"></div>
                    <div class="seek-thumb" data-slot="seek-thumb" style="left:0%"></div>
                    <div class="seek-bubble" data-slot="seek-bubble" style="left:0%">0:00</div>
                    <div class="seek-preview" data-slot="seek-preview">
                      <div class="seek-preview-loading" data-slot="seek-preview-loading">Loading preview…</div>
                      <img data-slot="seek-preview-img" alt="Seek preview" />
                    </div>
                  </div>
                </div>
              </details>

              <div class="btn-grid-3" data-slot="actions"></div>

              <div class="seek-row">
                <div class="seek-quick-group">
                  <button type="button" onclick="seekDelta(${ch.cid}, -30)" title="Rewind 30 seconds">${TgUI.icon("backward-step")} -30s</button>
                  <button type="button" onclick="seekDelta(${ch.cid}, 30)" title="Forward 30 seconds">${TgUI.icon("forward-step")} +30s</button>
                  <button type="button" onclick="seekDelta(${ch.cid}, 120)" title="Forward 2 minutes">${TgUI.icon("forward-fast")} +2m</button>
                </div>
                <div class="seek-input-group">
                  <input id="seek-${ch.cid}" class="seek-input" type="text" placeholder="Seek 05:30, 90s, or 50%" onkeydown="if(event.key==='Enter')seekTo(${ch.cid})" />
                  <button type="button" class="btn-primary" onclick="seekTo(${ch.cid})">${TgUI.icon("stopwatch")} Seek</button>
                </div>
              </div>

              <div class="jump-row">
                <div class="jump-input-group">
                  <input id="jump-${ch.cid}" class="jump-input" type="number" placeholder="Jump to Msg ID" />
                  <button type="button" class="btn-primary" onclick="jumpTo(${ch.cid})">${TgUI.icon("bullseye")} Jump</button>
                </div>
                <div class="jump-actions-group">
                  <button type="button" onclick="openJumpBrowser(${ch.cid})" title="Browse Message IDs & Cover Preview">${TgUI.icon("film")} Browse</button>
                  <a class="btn" href="/hls?play=${ch.cid}" target="_blank" title="Open Live Player">${TgUI.icon("tv")} Watch</a>
                  <button type="button" class="btn-danger" onclick="streamAction(${ch.cid}, 'reset', true, this)">${TgUI.icon("bolt")} Reset</button>
                  <button type="button" class="btn-danger" onclick="removeChannel(${ch.cid})">${TgUI.icon("trash")} Remove</button>
                </div>
              </div>
            </article>
          `;
        }).join("");
      }

      for (const ch of channels) {
        const card = grid.querySelector(`article.card[data-cid="${ch.cid}"]`);
        if (!card) continue;

        const pct = Math.max(0, Math.min(100, Number(ch.stream.progress || 0)));
        const speedStr = ch.stream.speed ? fmtBytes(ch.stream.speed) + "/s" : "—";
        const sizeStr = ch.stream.file_size ? `${fmtBytes(ch.stream.bytes_sent)} / ${fmtBytes(ch.stream.file_size)}` : "—";
        const hlsUrl = ch.network_hls_url || ch.local_hls_url;
        const mem = ch.membership;
        const memMarkup = mem
          ? `Main ${TgUI.icon(mem.main.present ? "circle-check" : "circle-xmark")} · Helper ${TgUI.icon(mem.helper.present ? "circle-check" : "circle-xmark")} · Workers ${mem.ready_workers.length}/${mem.total_workers}`
          : "Not checked";
        const ms = ch.media_streams || {};
        const vInfo = ms.video || {};
        const aList = Array.isArray(ms.audio) ? ms.audio : [];
        const probeSummary = vInfo.codec
          ? `${vInfo.codec}${vInfo.width && vInfo.height ? ` ${vInfo.width}×${vInfo.height}` : ""} · ${aList.length} audio`
          : "—";
        const curMode = ch.playback_mode || (ch.player && ch.player.mode) || "loop-all";
        const curAudio = ch.audio_lang || "";
        const curQual = ch.video_quality || "auto";
        const qList = Array.isArray(ch.play_next_queue) ? ch.play_next_queue : [];
        const sched = ch.schedule || { enabled: false, start_at: "", pause_at: "" };
        const trackOpts = aList.map(a => {
          const hasLang = Boolean(a.language && a.language !== "und");
          const val = hasLang ? a.language : `track:${a.audio_idx}`;
          const isSel = curAudio === val || curAudio === `track:${a.audio_idx}`;
          const labelTag = hasLang ? a.language.toUpperCase() : "Unlabeled";
          const titlePart = a.title ? ` · ${a.title}` : "";
          return `<option value="${esc(val)}" ${isSel ? "selected" : ""}>Track #${a.audio_idx + 1} (${esc(labelTag)}, ${esc(a.codec || "?")}, ${a.channels || "?"}ch${esc(titlePart)})</option>`;
        }).join("");
        const hasMatchedTrack = aList.some(a => curAudio === a.language || curAudio === `track:${a.audio_idx}`);
        const customAudioOpt = curAudio && !hasMatchedTrack
          ? `<option value="${esc(curAudio)}" selected>Saved: ${esc(curAudio)}</option>`
          : "";
        const noTracksHint = !aList.length
          ? `<option value="" disabled>— No live tracks probed yet —</option>`
          : "";
        const isScheduled = ch.stream_state === "scheduled" || Boolean(ch.schedule_active);
        const isSchedulePaused = Boolean(ch.schedule_paused);
        const isRunning = Boolean(ch.controller && ch.controller.running);
        const isPaused = Boolean(ch.controller && ch.controller.paused);
        const isSleeping = Boolean(ch.controller && ch.controller.paused_idle && !isPaused);
        const nextSchedStart = (ch.controller && ch.controller.next_start_at) || getNextScheduleStart(sched);
        const endInfo = ch.stream_state === "scheduled"
          ? {
              full: isRunning && isPaused
                ? (nextSchedStart ? `Scheduled pause (resumes ${nextSchedStart})` : "Scheduled pause (off-hours)")
                : (nextSchedStart ? `Scheduled off-hours (starts ${nextSchedStart})` : "Scheduled off-hours")
            }
          : fmtEndsText(ch.playback, isPaused, isRunning, isSleeping);
        const trackStr = `${ch.player.current_index}/${ch.player.playlist_size}`;
        const curMsg = ch.stream.msg_id ?? "—";
        const durStr = fmtDurSec((ch.stream && ch.stream.duration) || (ch.playback && ch.playback.duration_sec));

        const chTitle = (ch.channel_name && String(ch.channel_name).trim()) ? String(ch.channel_name) : `Channel ${ch.cid}`;
        const fileName = (ch.stream && ch.stream.file_name && String(ch.stream.file_name).trim()) ? String(ch.stream.file_name) : "—";
        const hlsDisplay = hlsUrl || "—";
        const titleEl = card.querySelector('[data-slot="title"]');
        if (titleEl) {
          titleEl.textContent = chTitle;
          titleEl.title = chTitle;
        }
        syncChannelAvatar(card.querySelector('[data-slot="avatar"]'), ch.cid, chTitle, ch.logo_url);
        const subEl = card.querySelector('[data-slot="sub"]');
        if (subEl) subEl.textContent = `${ch.cid} • Worker #${ch.controller.client_index ?? "—"}`;
        const badgeEl = card.querySelector('[data-slot="badge"]');
        if (badgeEl) {
          const dispState = isScheduled
            ? (ch.schedule_active ? "schedule" : "scheduled")
            : (isSleeping ? "sleeping" : (ch.stream_state || "idle"));
          const combinedState = isSchedulePaused
            ? "schedule paused"
            : (ch.schedule_active && isSleeping
              ? "schedule • sleeping"
              : (isScheduled && isSleeping ? "scheduled • sleeping" : dispState));
          const baseClass = isSchedulePaused
            ? "scheduled-paused"
            : (ch.schedule_active && isSleeping
              ? "schedule-sleeping"
              : (isScheduled && isSleeping
                ? "scheduled-sleeping"
                : (ch.schedule_active
                  ? "schedule"
                  : (isScheduled ? "scheduled" : dispState))));
          badgeEl.className = `badge ${baseClass}`;
          const icon = isSchedulePaused ? "circle-pause" : isScheduled ? "clock" : isSleeping ? "moon" : ch.stream_state === "live" ? "circle-play" : ch.stream_state === "paused" ? "circle-pause" : "circle";
          badgeEl.innerHTML = `${TgUI.icon(icon)} ${esc(combinedState)}`;
          badgeEl.title = !isSchedulePaused && isScheduled && isSleeping
            ? "Scheduled off-hours; channel is sleeping until a viewer connects"
            : combinedState;
        }

        // Update status border color
        const cardState = isSchedulePaused ? "scheduled-paused" :
                          ch.schedule_active && isSleeping ? "schedule-sleeping" :
                          isScheduled && isSleeping ? "scheduled-sleeping" :
                          ch.schedule_active ? "schedule" :
                          isScheduled ? "scheduled" :
                          (isRunning && !isPaused && !isSleeping) ? "live" :
                          isSleeping ? "sleeping" :
                          isPaused ? "paused" :
                          (ch.stream && ch.stream.running) ? "buffering" : "idle";
        card.dataset.state = cardState;

        const sumTag = card.querySelector('[data-slot="sum-tag"]');
        if (sumTag) {
          sumTag.textContent = ch.stream.msg_id ? `Track ${trackStr} • #${ch.stream.msg_id}` : `Track ${trackStr}`;
        }

        syncChannelCover(card.querySelector('[data-slot="cover"]'), ch, `Track ${trackStr}`, durStr);

        const kvEl = card.querySelector('[data-slot="kv"]');
        if (kvEl) {
          let kvLive = kvEl.querySelector('[data-slot="kv-live"]');
          let kvPrefs = kvEl.querySelector('[data-slot="kv-prefs"]');
          let kvSched = kvEl.querySelector('[data-slot="kv-sched"]');
          let kvUrl = kvEl.querySelector('[data-slot="kv-url"]');
          if (!kvLive || !kvPrefs || !kvSched || !kvUrl) {
            kvEl.innerHTML = `
              <div data-slot="kv-live" style="display:contents"></div>
              <div data-slot="kv-prefs" style="display:contents"></div>
              <div data-slot="kv-sched" style="display:contents"></div>
              <div data-slot="kv-url" style="display:contents"></div>
            `;
            kvLive = kvEl.querySelector('[data-slot="kv-live"]');
            kvPrefs = kvEl.querySelector('[data-slot="kv-prefs"]');
            kvSched = kvEl.querySelector('[data-slot="kv-sched"]');
            kvUrl = kvEl.querySelector('[data-slot="kv-url"]');
          }

          const previousQueue = kvLive.querySelector(".queue-details");
          if (previousQueue && previousQueue.dataset.cid !== undefined) {
            setQueueOpenState(previousQueue.dataset.cid, previousQueue.open);
          }

          const clearQueueButton = `<button type="button" class="mini-copy" style="min-height: 0; height: 20px; padding: 0 7px; font-size: 0.7rem; line-height: 18px;" onclick="event.preventDefault(); event.stopPropagation(); clearPlayNextQueue(${ch.cid})">${TgUI.icon("trash")} Clear</button>`;
          const queueHtml = qList.length > 1 ? `
            <details class="queue-details" data-cid="${ch.cid}" style="text-align: right; min-width: 0;">
              <summary style="display: inline-flex; align-items: center; gap: 6px; cursor: pointer; list-style: none; min-height: 20px;">
                <span class="kv-val" style="line-height: 20px;">Msg ${esc(qList[0])} (+${qList.length - 1}) ${TgUI.icon("chevron-down")}</span>
                ${clearQueueButton}
              </summary>
              <div class="kv-val" style="margin-top: 4px; white-space: normal; word-break: break-word; opacity: 0.8;">
                ${qList.map(id => `Msg ${esc(id)}`).join(", ")}
              </div>
            </details>` : qList.length === 1 ? `
            <div style="display: inline-flex; align-items: center; justify-content: flex-end; gap: 6px; min-height: 20px; min-width: 0;">
              <span class="kv-val" style="line-height: 20px;">Msg ${esc(qList[0])}</span>
              ${clearQueueButton}
            </div>` : `<span class="kv-val" style="line-height: 20px;">—</span>`;

          kvLive.innerHTML = `
            <div class="kv"><span class="kv-key">Track</span><span class="kv-val">${esc(trackStr)} (Msg ${esc(curMsg)})</span></div>
            <div class="kv kv-stack"><span class="kv-key">File</span><span class="kv-val filename-value" data-full-filename="${esc(fileName)}" title="${esc(fileName)}">${esc(fileName)}</span></div>
            <div class="kv kv-ends"><span class="kv-key">Ends</span><span class="kv-val" title="${esc(endInfo.full)}">${esc(endInfo.full)}</span></div>
            <div class="kv"><span class="kv-key">Size</span><span class="kv-val">${esc(sizeStr)}</span></div>
            <div class="kv"><span class="kv-key">Speed</span><span class="kv-val">${esc(speedStr)}</span></div>
            <div class="kv"><span class="kv-key">Viewers</span><span class="kv-val">${Number(ch.viewers || 0)} live (peak ${Number(ch.peak_viewers || 0)}) • ${esc(fmtBytes(Number(ch.egress_bytes || 0)))}</span></div>
            <div class="kv"><span class="kv-key">Playlist</span><span class="kv-val">${esc(ch.playlist.state)} (scan ${ch.playlist.next_scan_in ?? "—"}s)</span></div>
            <div class="kv"><span class="kv-key">Streams</span><span class="kv-val">${esc(probeSummary)}</span></div>
            <div class="kv kv-access"><span class="kv-key">Bot Access</span><span class="kv-val">${memMarkup}</span></div>
            <div class="kv" style="min-height: 30px; align-items: flex-start;">
              <span class="kv-key" style="white-space: nowrap; line-height: 20px;">Play Next Queue</span>
              ${queueHtml}
            </div>
          `;

          // Persist Play Next Queue dropdown open state per channel
          if (qList.length > 1) {
            const pqEl = kvLive.querySelector('.queue-details');
            if (pqEl && pqEl.dataset.cid !== undefined) {
              const queueCid = pqEl.dataset.cid;
              pqEl.open = chQueueOpen.get(queueCid) === true;
              pqEl.addEventListener("toggle", () => setQueueOpenState(queueCid, pqEl.open));
            }
          }

          const curCat = String(ch.category || "");
          const curOrder = Number(ch.sort_order || 0);
          const activeEl = document.activeElement;
          const prefsFocused = Boolean(activeEl && kvPrefs.contains(activeEl));
          const prefsState = `${curMode}|${curQual}|${curAudio}|${curCat}|${curOrder}|${trackOpts}|${customAudioOpt}|${noTracksHint}`;
          if (!prefsFocused && kvPrefs.dataset.state !== prefsState) {
            kvPrefs.dataset.state = prefsState;
            kvPrefs.innerHTML = `
              <div class="kv kv-stack">
                <span class="kv-key">Playback Mode, Quality, Audio &amp; Category</span>
                <div class="ch-prefs-row">
                  <select aria-label="Playback mode" onchange="setChannelPlaybackMode(${ch.cid}, this.value)">
                    <option value="loop-all" ${curMode === "loop-all" ? "selected" : ""}>Loop All</option>
                    <option value="shuffle" ${curMode === "shuffle" ? "selected" : ""}>Shuffle</option>
                    <option value="loop-one" ${curMode === "loop-one" ? "selected" : ""}>Loop One</option>
                    <option value="stop-after-current" ${curMode === "stop-after-current" ? "selected" : ""}>Stop After</option>
                  </select>
                  <select aria-label="Video quality" onchange="setChannelVideoQuality(${ch.cid}, this.value)">
                    <option value="auto" ${curQual === "auto" ? "selected" : ""}>Quality: Auto</option>
                    <option value="copy" ${curQual === "copy" ? "selected" : ""}>Copy (Zero CPU)</option>
                    <option value="1080p" ${curQual === "1080p" ? "selected" : ""}>1080p H.264</option>
                    <option value="720p" ${curQual === "720p" ? "selected" : ""}>720p H.264</option>
                    <option value="480p" ${curQual === "480p" ? "selected" : ""}>480p Data-Saver</option>
                  </select>
                  <select aria-label="Preferred audio" onchange="setChannelAudioLang(${ch.cid}, this.value)">
                    <option value="" ${!curAudio || curAudio === "all" ? "selected" : ""}>Multi-Audio (All)</option>
                    ${trackOpts}
                    ${customAudioOpt}
                    ${noTracksHint}
                  </select>
                </div>
                <div class="ch-meta-row">
                  <input type="text" data-meta-cat="${ch.cid}" value="${esc(curCat)}" placeholder="Category (e.g. Anime)" aria-label="Channel category" />
                  <input type="number" data-meta-order="${ch.cid}" value="${curOrder}" aria-label="Sort order" title="Sort order (lower shows first)" />
                  <button type="button" class="btn-sm" onclick="saveChannelMeta(${ch.cid}, this)">Save Group</button>
                </div>
              </div>
            `;
          }

          const schedFocused = Boolean(
            activeEl
            && kvSched.contains(activeEl)
            && (activeEl.tagName === "INPUT" && activeEl.type === "time")
          );
          const schedDirty = kvSched.dataset.dirty === "1";
          const schedSlots = (Array.isArray(sched.slots) && sched.slots.length)
            ? sched.slots
            : [{ enabled: true, start_at: sched.start_at || "", pause_at: sched.pause_at || "" }];
          const schedState = `${Boolean(sched.enabled)}|${Boolean(ch.controller && ch.controller.in_scheduled_pause)}|${JSON.stringify(schedSlots)}`;
          if (!schedFocused && !schedDirty && kvSched.dataset.state !== schedState) {
            kvSched.dataset.state = schedState;
            const schedIsOpen = chSchedOpen.get(String(ch.cid)) === true;
            const schedTag = computeSchedTag(sched, Boolean(ch.controller && ch.controller.in_scheduled_pause), schedSlots);
            const slotRowsHtml = schedSlots.map((slot) => `
              <div class="ch-sched-slot has-remove" data-sched-row="1">
                <label class="ch-sched-slot-toggle" title="Enable/disable this slot"><input type="checkbox" data-sched-slot-en="1" ${slot.enabled !== false ? "checked" : ""} onchange="markScheduleDirty(${ch.cid})" /></label>
                <label class="ch-sched-field"><span>Start</span><input type="time" data-sched-start="1" value="${esc(slot.start_at || "")}" title="Auto-Start Time (24h)" oninput="markScheduleDirty(${ch.cid})" /></label>
                <label class="ch-sched-field"><span>Pause</span><input type="time" data-sched-pause="1" value="${esc(slot.pause_at || "")}" title="Auto-Pause Time (24h)" oninput="markScheduleDirty(${ch.cid})" /></label>
                <button type="button" class="mini-copy ch-sched-remove" onclick="removeScheduleSlot(this, ${ch.cid})" title="Remove / clear slot">${TgUI.icon("xmark")}</button>
              </div>
            `).join("");
            kvSched.innerHTML = `
              <details class="ch-breakdown ch-sched-details" data-cid="${ch.cid}" ${schedIsOpen ? "open" : ""} ontoggle="setSchedOpenState(${ch.cid}, this.open, this)">
                <summary class="ch-breakdown-sum">
                  <span class="ch-breakdown-sum-left"><span class="ch-breakdown-arrow${schedIsOpen ? " is-open" : ""}" style="${schedIsOpen ? "transform:rotate(180deg)" : "transform:rotate(0deg)"}">${TgUI.icon("chevron-down")}</span><span>${TgUI.icon("clock")}Schedule</span></span>
                  <span class="ch-breakdown-tag">${esc(schedTag)}</span>
                </summary>
                <div class="ch-sched-box${sched.enabled ? "" : " is-disabled"}" id="sched-box-${ch.cid}" style="margin-top:8px">
                  <div class="ch-sched-head">
                    <label class="ch-sched-toggle"><input type="checkbox" id="sched-en-${ch.cid}" ${sched.enabled ? "checked" : ""} onchange="onScheduleMasterToggle(${ch.cid}, this.checked)" /> Enabled</label>
                    <div class="ch-sched-actions">
                      <button type="button" class="mini-copy" onclick="addScheduleSlot(${ch.cid})">${TgUI.icon("plus")} Slot</button>
                      <button type="button" class="mini-copy btn-primary" onclick="saveChannelSchedule(${ch.cid})">${TgUI.icon("floppy-disk")} Save</button>
                    </div>
                  </div>
                  <div id="sched-slots-${ch.cid}" class="ch-sched-slots">
                    ${slotRowsHtml}
                  </div>
                </div>
              </details>
            `;
          }

          const urlState = `${hlsUrl}|${hlsDisplay}`;
          if (kvUrl.dataset.state !== urlState) {
            kvUrl.dataset.state = urlState;
            kvUrl.innerHTML = `
              <div class="kv kv-stack">
                <span class="kv-key">HLS Stream URL</span>
                <div class="kv-url-row">
                  <span class="kv-val" title="${esc(hlsDisplay)}">${esc(hlsDisplay)}</span>
                  <button type="button" class="mini-copy" data-copy="${esc(hlsUrl)}" onclick="copyText(this.dataset.copy, 'HLS URL')">${TgUI.icon("copy")} Copy</button>
                </div>
              </div>
            `;
          }
        }

        const durSec = Number((ch.playback && ch.playback.duration_sec) || (ch.stream && ch.stream.duration) || 0);
        const elapSec = Number((ch.playback && ch.playback.elapsed_sec) || 0);
        const cidKey = String(ch.cid);
        const activeMsgNum = Number(ch.stream.msg_id || 0);
        const progressTrack = card.querySelector('[data-slot="progress-track"]');
        if (card.dataset.msgId && Number(card.dataset.msgId) !== activeMsgNum) {
          if (activeSeekDrag && activeSeekDrag.track === progressTrack) {
            const drag = activeSeekDrag;
            activeSeekDrag = null;
            progressTrack.classList.remove("dragging");
            if (progressTrack.releasePointerCapture && drag.pointerId !== undefined) {
              try { progressTrack.releasePointerCapture(drag.pointerId); } catch (_) {}
            }
          }
          invalidateSeekPreview(progressTrack);
        }
        card.dataset.duration = String(durSec);
        card.dataset.msgId = String(activeMsgNum);

        const isDraggingThis = activeSeekDrag && String(activeSeekDrag.cid) === cidKey;
        const opt = chSeekOptimistic.get(cidKey);
        const useOpt = Boolean(opt && Date.now() < opt.until && Number(opt.msgId || 0) === activeMsgNum);
        if (opt && !useOpt) chSeekOptimistic.delete(cidKey);
        const shownPct = useOpt ? opt.pct : pct;
        const shownElap = useOpt ? opt.sec : elapSec;

        const durEl = card.querySelector('[data-slot="time-dur"]');
        if (durEl) durEl.textContent = durStr;
        const trackWrap = card.querySelector('[data-slot="progress-track"]');
        if (trackWrap) {
          trackWrap.classList.toggle("seekable", durSec > 0);
          trackWrap.title = durSec > 0 ? "Drag or click progress bar to seek" : "";
        }
        if (!isDraggingThis) {
          const elapEl = card.querySelector('[data-slot="time-elapsed"]');
          if (elapEl) elapEl.textContent = fmtDurSec(shownElap) !== "—" ? fmtDurSec(shownElap) : "0:00";
          const progEl = card.querySelector('[data-slot="progress"]');
          if (progEl) progEl.style.width = `${shownPct}%`;
          const thumbEl = card.querySelector('[data-slot="seek-thumb"]');
          if (thumbEl) thumbEl.style.left = `${shownPct}%`;
        }

        const actEl = card.querySelector('[data-slot="actions"]');
        const actState = `${isRunning}:${isPaused}:${isSleeping}:${isScheduled}`;
        if (actEl && actEl.dataset.state !== actState) {
          actEl.dataset.state = actState;
          const dis = isRunning ? "" : "disabled";
          const startBtn = isRunning
            ? `<button type="button" class="btn-danger" onclick="streamAction(${ch.cid}, 'stop', true, this)">${TgUI.icon("stop")} Stop</button>`
            : `<button type="button" class="btn-success" onclick="streamAction(${ch.cid}, 'start', false, this)" title="${isScheduled ? "Start stream now (manual schedule override)" : "Start stream"}">${TgUI.icon("play")} ${isScheduled ? "Start Now" : "Start"}</button>`;
          const pauseResumeBtn = !isRunning
            ? `<button type="button" class="btn-warn" disabled title="Start stream first">${TgUI.icon("pause")} Pause</button>`
            : (isPaused
              ? `<button type="button" class="btn-success" onclick="streamAction(${ch.cid}, 'resume', false, this)" title="${isScheduled ? "Resume stream now (manual schedule override)" : "Resume stream"}">${TgUI.icon("play")} ${isScheduled ? "Resume Now" : "Resume"}</button>`
              : (isSleeping
                ? `<button type="button" class="btn-success" onclick="streamAction(${ch.cid}, 'resume', false, this)">${TgUI.icon("play")} Wake</button>`
                : `<button type="button" class="btn-warn" onclick="streamAction(${ch.cid}, 'pause', false, this)">${TgUI.icon("pause")} Pause</button>`));
          actEl.innerHTML = `
            ${startBtn}
            ${pauseResumeBtn}
            <button type="button" ${dis} onclick="streamAction(${ch.cid}, 'skip', false, this)">${TgUI.icon("forward-step")} Skip</button>
            <button type="button" onclick="streamAction(${ch.cid}, 'prev', false, this)">${TgUI.icon("backward-step")} Prev</button>
            <button type="button" onclick="streamAction(${ch.cid}, 'next', false, this)">${TgUI.icon("forward-fast")} Next</button>
            <button type="button" ${dis} onclick="streamAction(${ch.cid}, 'restart', true, this)">${TgUI.icon("rotate")} Restart</button>
          `;
        }
        card.dataset.searchText = `${ch.channel_name || ""} ${ch.cid} ${curMsg} ${(ch.stream && ch.stream.file_name) || ""}`.toLowerCase();
      }
      fitChannelFilenames();
      updateSeekCooldownUI();
      filterChannelsGrid();
    }

    function filterChannelsGrid() {
      const inp = document.getElementById("ch-search");
      const grid = document.getElementById("channels-grid");
      if (!inp || !grid) return;
      const q = inp.value.trim().toLowerCase();
      for (const card of grid.querySelectorAll("article.card[data-cid]")) {
        const hay = card.dataset.searchText || "";
        card.hidden = Boolean(q && !hay.includes(q));
      }
    }

    async function withBtnLoading(btn, fn) {
      if (!btn || btn.disabled) return await fn();
      const orig = btn.innerHTML;
      btn.disabled = true;
      btn.innerHTML = `${TgUI.icon("hourglass-half")} ${esc(btn.textContent.trim())}`;
      try {
        return await fn();
      } finally {
        btn.disabled = false;
        btn.innerHTML = orig;
      }
    }

    async function refreshChannelAccess(btn = null) {
      try {
        await withBtnLoading(btn, async () => {
          const res = await api("/api/v1/admin/channel_access/refresh", { method: "POST" });
          overviewData = res.overview;
          renderOverview();
          showToast("Channel access check updated");
        });
      } catch (e) { showToast("" + e.message); }
    }

    async function allStreams(action, needConfirm = false, btn = null) {
      if (needConfirm && !confirm(`Confirm ${action.replace('_', ' ')}?`)) return;
      try {
        await withBtnLoading(btn, async () => {
          const res = await api(`/api/v1/admin/streams/${action}`, { method: "POST" });
          overviewData = res.overview;
          renderOverview();
          if (res.skipped_scheduled > 0) {
            showToast(`${action} (${res.skipped_scheduled} skipped: scheduled off-hours)`);
          } else {
            showToast("Action completed: " + action);
          }
        });
      } catch (e) { showToast("" + e.message); }
    }

    function parseChannelIds(value) {
      const tokens = value.split(",").map(token => token.trim());
      if (!tokens.length || tokens.some(token => !/^-?\d+$/.test(token))) {
        throw new Error("Enter channel IDs as comma-separated whole numbers.");
      }
      const ids = tokens.map(Number);
      if (ids.some(cid => !Number.isSafeInteger(cid) || cid === 0)) {
        throw new Error("Each channel ID must be a non-zero safe integer.");
      }
      return [...new Set(ids)];
    }

    async function addChannel(e) {
      e.preventDefault();
      const form = e.currentTarget;
      const input = document.getElementById("add-cid");
      const submitBtn = form.querySelector('button[type="submit"]');
      const originalMarkup = submitBtn.innerHTML;
      let cids;
      try {
        cids = parseChannelIds(input.value);
      } catch (error) {
        showToast("" + error.message);
        input.focus();
        return;
      }

      const duplicateCount = input.value.split(",").length - cids.length;
      const added = [];
      const failed = [];
      let latestOverview = null;
      submitBtn.disabled = true;
      input.disabled = true;
      try {
        for (let index = 0; index < cids.length; index++) {
          const cid = cids[index];
          submitBtn.textContent = `Adding ${index + 1}/${cids.length}…`;
          try {
            const res = await api("/api/v1/admin/channels/add", {
              method: "POST",
              body: JSON.stringify({ cid, start_now: true })
            });
            latestOverview = res.overview;
            added.push(cid);
          } catch (error) {
            failed.push({ cid, message: error.message });
          }
        }

        if (latestOverview) {
          overviewData = latestOverview;
          renderOverview();
        }
        input.value = failed.map(item => item.cid).join(", ");
        const duplicateNote = duplicateCount
          ? ` (${duplicateCount} duplicate ID${duplicateCount === 1 ? "" : "s"} ignored)`
          : "";
        if (failed.length) {
          const details = failed.map(item => `${item.cid}: ${item.message}`).join("; ");
          showToast(`${added.length} added; ${failed.length} failed: ${details}${duplicateNote}`, 7000);
        } else {
          showToast(`Added & started ${added.length} channel${added.length === 1 ? "" : "s"}${duplicateNote}`);
        }
      } finally {
        submitBtn.disabled = false;
        submitBtn.innerHTML = originalMarkup;
        input.disabled = false;
      }
    }

    async function removeChannel(cid) {
      if (!confirm(`Remove channel ${cid} permanently? (Stops stream and removes from saved channels)`)) return;
      try {
        const res = await api(`/api/v1/admin/channel/${cid}`, { method: "DELETE" });
        overviewData = res.overview;
        renderOverview();
        showToast("Removed channel " + cid);
      } catch (e) { showToast("" + e.message); }
    }

    async function streamAction(cid, action, needConfirm = false, btn = null) {
      if (needConfirm && !confirm(`Confirm ${action.toUpperCase()} for channel ${cid}?`)) return;
      try {
        await withBtnLoading(btn, async () => {
          const res = await api(`/api/v1/admin/channel/${cid}/stream/${action}`, { method: "POST" });
          if (["next", "prev", "skip", "restart", "reset", "stop"].includes(action)) {
            chSeekCooldownUntil.delete(String(cid));
            chSeekOptimistic.delete(String(cid));
          }
          overviewData = res.overview;
          renderOverview();
          showToast(res.message || `${action} on ${cid}`);
        });
      } catch (e) { showToast("" + e.message); }
    }

    const JM_LIMIT = 48;
    let jmCid = null;
    let jmOffset = 0;
    let jmTotal = 0;
    let jmRanges = [];
    let jmRangesOpen = false;
    let jmSelectedMsgId = null;
    let jmCurMsgId = null;
    let jmNextMsgId = null;
    let jmSeekPreviewRequest = 0;
    let jmSeekPreviewObjectUrl = null;

    document.addEventListener("click", e => {
      if (typeof jmRangesOpen !== "undefined" && jmRangesOpen) {
        const menu = document.getElementById("jm-ranges-menu");
        const btn = document.getElementById("jm-page-btn");
        if (menu && !menu.contains(e.target) && (!btn || !btn.contains(e.target))) {
          jmRangesOpen = false;
          menu.hidden = true;
          btn?.setAttribute("aria-expanded", "false");
        }
      }
      if (typeof plRangesOpen !== "undefined" && plRangesOpen) {
        const panel = document.getElementById("pl-ranges-panel");
        const btn = document.getElementById("pl-page-btn");
        if (panel && !panel.contains(e.target) && (!btn || !btn.contains(e.target))) {
          plRangesOpen = false;
          panel.classList.remove("open");
          btn?.setAttribute("aria-expanded", "false");
        }
      }
    });

    document.addEventListener("keydown", e => {
      if (e.key === "Escape") {
        if (typeof plRangesOpen !== "undefined" && plRangesOpen) {
          plRangesOpen = false;
          document.getElementById("pl-ranges-panel")?.classList.remove("open");
          document.getElementById("pl-page-btn")?.setAttribute("aria-expanded", "false");
          e.preventDefault();
          return;
        }
        if (typeof jmRangesOpen !== "undefined" && jmRangesOpen) {
          jmRangesOpen = false;
          const menu = document.getElementById("jm-ranges-menu");
          if (menu) menu.hidden = true;
          document.getElementById("jm-page-btn")?.setAttribute("aria-expanded", "false");
          e.preventDefault();
          return;
        }
        closeJumpModal();
      }
    });

    function fmtDurSec(sec) {
      const s = Math.max(0, Math.floor(Number(sec || 0)));
      if (!s) return "—";
      const h = Math.floor(s / 3600);
      const m = Math.floor((s % 3600) / 60);
      const r = s % 60;
      const pad = n => String(n).padStart(2, "0");
      return h ? `${h}:${pad(m)}:${pad(r)}` : `${pad(m)}:${pad(r)}`;
    }

    function closeJumpModal() {
      const modal = document.getElementById("jump-modal");
      if (modal) modal.classList.remove("open");
      jmSelectedMsgId = null;
      clearJumpSeekPreview();
    }

    function clearJumpSeekPreview() {
      jmSeekPreviewRequest++;
      if (jmSeekPreviewObjectUrl) {
        URL.revokeObjectURL(jmSeekPreviewObjectUrl);
        jmSeekPreviewObjectUrl = null;
      }
      const output = document.getElementById("jm-seek-preview-output");
      const image = document.getElementById("jm-seek-preview-img");
      const status = document.getElementById("jm-seek-preview-status");
      const button = document.getElementById("jm-seek-preview-btn");
      if (output) output.style.display = "none";
      if (image) {
        image.removeAttribute("src");
        image.style.display = "none";
      }
      if (status) status.textContent = "";
      if (button) button.disabled = true;
    }

    async function setChannelPlaybackMode(cid, mode) {
      try {
        const data = await api(`/api/v1/admin/channel/${cid}/mode`, {
          method: "POST",
          body: JSON.stringify({ mode }),
        });
        if (data.overview) applyOverview(data.overview);
        showToast(`Playback mode: ${mode}`);
      } catch (e) { showToast("" + e.message); }
    }

    async function setChannelAudioLang(cid, audioLang) {
      try {
        const data = await api(`/api/v1/admin/channel/${cid}/audio`, {
          method: "POST",
          body: JSON.stringify({ audio_lang: audioLang }),
        });
        if (data.overview) applyOverview(data.overview);
        showToast(`Audio preference updated (applies on next track/restart)`);
      } catch (e) { showToast("" + e.message); }
    }

    async function setChannelVideoQuality(cid, quality) {
      try {
        const data = await api(`/api/v1/admin/channel/${cid}/quality`, {
          method: "POST",
          body: JSON.stringify({ quality }),
        });
        if (data.overview) applyOverview(data.overview);
        showToast(`Quality preset: ${quality} (applies on next track/restart)`);
      } catch (e) { showToast("" + e.message); }
    }

    function getNextScheduleStart(sched) {
      if (!sched || !sched.enabled) return "";
      const slots = (Array.isArray(sched.slots) && sched.slots.length)
        ? sched.slots
        : [{ enabled: true, start_at: sched.start_at || "", pause_at: sched.pause_at || "" }];
      const starts = [];
      for (const s of slots) {
        if (!s || s.enabled === false) continue;
        const st = String(s.start_at || "").trim();
        if (/^\d{2}:\d{2}$/.test(st)) starts.push(st);
      }
      if (!starts.length) return "";
      starts.sort();
      const nowD = new Date();
      const nowHm = `${String(nowD.getHours()).padStart(2, "0")}:${String(nowD.getMinutes()).padStart(2, "0")}`;
      for (const st of starts) {
        if (st > nowHm) return st;
      }
      return starts[0];
    }

    function markScheduleDirty(cid) {
      const box = document.getElementById(`sched-box-${cid}`);
      const kvSched = box && box.closest('[data-slot="kv-sched"]');
      if (kvSched) kvSched.dataset.dirty = "1";
    }

    function onScheduleMasterToggle(cid, checked) {
      const box = document.getElementById(`sched-box-${cid}`);
      if (box) box.classList.toggle("is-disabled", !checked);
      markScheduleDirty(cid);
    }

    function addScheduleSlot(cid) {
      const box = document.getElementById(`sched-slots-${cid}`);
      if (!box) return;
      markScheduleDirty(cid);
      const row = document.createElement("div");
      row.className = "ch-sched-slot has-remove";
      row.dataset.schedRow = "1";
      row.innerHTML = `
        <label class="ch-sched-slot-toggle" title="Enable/disable this slot"><input type="checkbox" data-sched-slot-en="1" checked onchange="markScheduleDirty(${cid})" /></label>
        <label class="ch-sched-field"><span>Start</span><input type="time" data-sched-start="1" value="" title="Auto-Start Time (24h)" oninput="markScheduleDirty(${cid})" /></label>
        <label class="ch-sched-field"><span>Pause</span><input type="time" data-sched-pause="1" value="" title="Auto-Pause Time (24h)" oninput="markScheduleDirty(${cid})" /></label>
        <button type="button" class="mini-copy ch-sched-remove" onclick="removeScheduleSlot(this, ${cid})" title="Remove / clear slot">${TgUI.icon("xmark")}</button>
      `;
      box.appendChild(row);
    }

    function removeScheduleSlot(btn, cid) {
      const row = btn && btn.closest('[data-sched-row="1"]');
      const box = row && row.parentElement;
      if (!row || !box) return;
      markScheduleDirty(cid);
      const rows = box.querySelectorAll('[data-sched-row="1"]');
      if (rows.length > 1) {
        row.remove();
      } else {
        const slotEn = row.querySelector('[data-sched-slot-en="1"]');
        const st = row.querySelector('[data-sched-start="1"]');
        const pa = row.querySelector('[data-sched-pause="1"]');
        if (slotEn) slotEn.checked = true;
        if (st) st.value = "";
        if (pa) pa.value = "";
        const en = document.getElementById(`sched-en-${cid}`);
        if (en) {
          en.checked = false;
          onScheduleMasterToggle(cid, false);
        }
      }
    }

    async function saveChannelSchedule(cid) {
      const enabled = Boolean(document.getElementById(`sched-en-${cid}`)?.checked);
      const box = document.getElementById(`sched-slots-${cid}`);
      const slots = [];
      if (box) {
        for (const row of box.querySelectorAll('[data-sched-row="1"]')) {
          const slotEn = Boolean(row.querySelector('[data-sched-slot-en="1"]')?.checked);
          const st = row.querySelector('[data-sched-start="1"]')?.value || "";
          const pa = row.querySelector('[data-sched-pause="1"]')?.value || "";
          if (st || pa) slots.push({ enabled: slotEn, start_at: st, pause_at: pa });
        }
      }
      const first = slots[0] || { start_at: "", pause_at: "" };
      try {
        const data = await api(`/api/v1/admin/channel/${cid}/schedule`, {
          method: "POST",
          body: JSON.stringify({ enabled, start_at: first.start_at, pause_at: first.pause_at, slots }),
        });
        const schedBox = document.getElementById(`sched-box-${cid}`);
        const kvSched = schedBox && schedBox.closest('[data-slot="kv-sched"]');
        if (kvSched) {
          kvSched.dataset.dirty = "";
          kvSched.dataset.state = "";
        }
        if (data.overview) applyOverview(data.overview);
        const summary = slots.map(s => `${s.start_at || "—"}–${s.pause_at || "—"}`).join(", ");
        showToast(enabled ? `Schedule saved (${summary || "no slots"})` : "Schedule disabled");
      } catch (e) { showToast("" + e.message); }
    }

    async function clearPlayNextQueue(cid) {
      try {
        const data = await api(`/api/v1/admin/channel/${cid}/queue-next`, { method: "DELETE" });
        if (data.overview) applyOverview(data.overview);
        showToast("Cleared Play Next queue");
      } catch (e) { showToast("" + e.message); }
    }

    async function queueJumpNext() {
      if (!jmCid || !jmSelectedMsgId) return;
      try {
        const data = await api(`/api/v1/admin/channel/${jmCid}/queue-next`, {
          method: "POST",
          body: JSON.stringify({ msg_id: jmSelectedMsgId }),
        });
        if (data.overview) applyOverview(data.overview);
        showToast(`Queued Msg ${jmSelectedMsgId} to play next`);
        closeJumpModal();
      } catch (e) { showToast("" + e.message); }
    }

    async function previewQuickTrack(which) {
      const target = which === "next" ? jmNextMsgId : jmCurMsgId;
      if (jmCid && target) previewJumpTrack(jmCid, target);
    }

    async function openJumpBrowser(cid) {
      jmCid = cid;
      jmOffset = 0;
      jmRanges = [];
      jmRangesOpen = false;
      jmSelectedMsgId = null;
      const chObj = overviewData && (overviewData.channels || []).find(c => String(c.cid) === String(cid));
      jmCurMsgId = chObj && chObj.player ? chObj.player.current_id : null;
      jmNextMsgId = chObj && chObj.player ? chObj.player.next_id : null;

      const curBtn = document.getElementById("jm-jump-cur-btn");
      const nxtBtn = document.getElementById("jm-jump-next-btn");
      if (curBtn) {
        curBtn.style.display = jmCurMsgId ? "inline-flex" : "none";
        if (jmCurMsgId) curBtn.innerHTML = `${TgUI.icon("play")} Now (${jmCurMsgId})`;
      }
      if (nxtBtn) {
        nxtBtn.style.display = jmNextMsgId ? "inline-flex" : "none";
        if (jmNextMsgId) nxtBtn.innerHTML = `${TgUI.icon("forward-step")} Next (${jmNextMsgId})`;
      }

      document.getElementById("jm-search").value = "";
      document.getElementById("jm-picker-view").style.display = "flex";
      document.getElementById("jm-preview-view").style.display = "none";
      document.getElementById("jm-title").innerHTML = `${TgUI.icon("bullseye")} Choose Message ID`;
      document.getElementById("jm-sub").textContent = `Channel ${cid} • Loading tracks…`;
      document.getElementById("jump-modal").classList.add("open");

      try {
        const probe = await api(`/api/v1/admin/channel/${cid}/playlist/items?offset=0&limit=1`);
        const curIdx = Number(probe.current_index || 0);
        const startOffset = Math.floor(curIdx / JM_LIMIT) * JM_LIMIT;
        await loadJumpPage(startOffset);
      } catch (e) {
        await loadJumpPage(0);
      }
    }

    function positionPlaylistRangeMenu(menu, anchor) {
      if (!menu || !anchor) return;

      const rect = anchor.getBoundingClientRect();
      const viewportWidth = Math.min(document.documentElement.clientWidth || window.innerWidth, window.innerWidth);
      const viewportHeight = window.innerHeight;
      const container = menu.closest(".modal-card, .card");
      const bounds = container
        ? container.getBoundingClientRect()
        : { left: 12, right: viewportWidth - 12, width: viewportWidth - 24 };
      const pad = 12;
      const availWidth = Math.max(220, bounds.width - pad * 2);
      const width = Math.min(520, availWidth, viewportWidth - 24);
      const above = Math.max(120, rect.top - 16);
      const below = Math.max(120, viewportHeight - rect.bottom - 16);
      const openBelow = below >= Math.min(260, above) || below >= above;
      const maxH = Math.min(300, openBelow ? below : above);
      const minLeft = Math.max(12, bounds.left + pad);
      const maxLeft = Math.min(viewportWidth - width - 12, bounds.right - width - pad);
      const desiredLeft = rect.left + (rect.width - width) / 2;
      const left = Math.max(minLeft, Math.min(Math.max(minLeft, maxLeft), desiredLeft));

      menu.style.position = "fixed";
      menu.style.width = `${width}px`;
      menu.style.maxHeight = `${maxH}px`;
      menu.style.left = `${left}px`;
      menu.style.right = "auto";
      menu.style.transform = "none";
      if (openBelow) {
        menu.style.top = `${Math.max(12, rect.bottom + 8)}px`;
        menu.style.bottom = "auto";
      } else {
        menu.style.top = "auto";
        menu.style.bottom = `${Math.max(12, viewportHeight - rect.top + 8)}px`;
      }
    }

    window.addEventListener("resize", () => {
      if (typeof plRangesOpen !== "undefined" && plRangesOpen) {
        positionPlaylistRangeMenu(
          document.getElementById("pl-ranges-panel"),
          document.getElementById("pl-page-btn")
        );
      }
      if (typeof jmRangesOpen !== "undefined" && jmRangesOpen) {
        positionPlaylistRangeMenu(
          document.getElementById("jm-ranges-menu"),
          document.getElementById("jm-page-btn")
        );
      }
    });

    function toggleJumpRanges() {
      if (!jmRanges || jmRanges.length <= 1) return;
      jmRangesOpen = !jmRangesOpen;
      const menu = document.getElementById("jm-ranges-menu");
      const pageBtn = document.getElementById("jm-page-btn");
      if (!menu) return;
      menu.hidden = !jmRangesOpen;
      pageBtn?.setAttribute("aria-expanded", String(jmRangesOpen));
      menu.innerHTML = jmRanges.map(r => {
        const isActive = jmOffset >= r.offset && jmOffset < r.end;
        const pStart = Math.floor(r.offset / JM_LIMIT) + 1;
        const pEnd = Math.max(pStart, Math.ceil(r.end / JM_LIMIT));
        const trackPart = (r.label || "").split(" (")[0] || `#${r.offset + 1}–${r.end}`;
        return `
          <button type="button" role="menuitem" class="id-pick-btn ${isActive ? "is-current" : ""}" onclick="selectJumpRange(${r.offset})">
            <div class="id-pick-top"><span>Pg ${pStart}–${pEnd}</span>${isActive ? '<span class="id-pick-pill">HERE</span>' : ""}</div>
            <span class="id-pick-num" style="font-size:13px">${esc(trackPart)}</span>
          </button>
        `;
      }).join("");
      if (jmRangesOpen) {
        positionPlaylistRangeMenu(menu, pageBtn);
        menu.querySelector("button")?.focus();
      }
    }

    function selectJumpRange(offset) {
      jmRangesOpen = false;
      const menu = document.getElementById("jm-ranges-menu");
      if (menu) menu.hidden = true;
      document.getElementById("jm-page-btn")?.setAttribute("aria-expanded", "false");
      loadJumpPage(Math.max(0, Number(offset) || 0));
    }

    async function loadJumpPage(offset = 0) {
      if (!jmCid) return;
      jmRangesOpen = false;
      const menu = document.getElementById("jm-ranges-menu");
      if (menu) menu.hidden = true;
      document.getElementById("jm-page-btn")?.setAttribute("aria-expanded", "false");
      jmOffset = Math.max(0, offset);
      const q = (document.getElementById("jm-search").value || "").trim();
      const grid = document.getElementById("jm-grid");
      grid.innerHTML = '<div class="ch-sub" style="grid-column:1/-1;padding:12px">Loading Message IDs…</div>';
      try {
        const data = await api(`/api/v1/admin/channel/${jmCid}/playlist/items?offset=${jmOffset}&limit=${JM_LIMIT}&q=${encodeURIComponent(q)}`);
        jmTotal = Number(data.total || 0);
        jmRanges = Array.isArray(data.ranges) ? data.ranges : [];
        const totalPages = Math.max(1, Math.ceil(jmTotal / JM_LIMIT));
        const curPage = Math.min(totalPages, Math.floor(jmOffset / JM_LIMIT) + 1);
        document.getElementById("jm-title").innerHTML = `${TgUI.icon("bullseye")} Choose Message ID`;
        document.getElementById("jm-sub").textContent = `${data.channel_name || jmCid} (${jmCid}) • ${jmTotal} track(s)`;

        const pageBtn = document.getElementById("jm-page-btn");
        if (pageBtn) {
          pageBtn.innerHTML = `${TgUI.icon("file-lines")} ${curPage}/${totalPages}`;
          pageBtn.disabled = jmRanges.length <= 1;
          pageBtn.title = jmRanges.length > 1 ? "Click to choose a range" : `Page ${curPage} of ${totalPages}`;
        }

        document.getElementById("jm-prev-btn").disabled = jmOffset <= 0;
        document.getElementById("jm-next-btn").disabled = (jmOffset + JM_LIMIT) >= jmTotal;

        if (!(data.items || []).length) {
          grid.innerHTML = '<div class="ch-sub" style="grid-column:1/-1;padding:14px;text-align:center">No matching tracks found.</div>';
          return;
        }
        grid.innerHTML = data.items.map(it => {
          const cls = it.is_current ? "is-current" : (it.is_next ? "is-next" : "");
          const pill = it.is_current
            ? '<span class="id-pick-pill">NOW</span>'
            : (it.is_queued ? '<span class="id-pick-pill">QUEUED</span>' : (it.is_next ? '<span class="id-pick-pill">NEXT</span>' : ""));
          const durTxt = it.duration_sec > 0 ? fmtDurSec(it.duration_sec) : "";
          const metaLine = it.file_name || durTxt
            ? `<div class="id-pick-meta" title="${esc(it.file_name || "")}">${esc(it.file_name || "")}${it.file_name && durTxt ? " · " : ""}${esc(durTxt)}</div>`
            : "";
          return `
            <button type="button" class="id-pick-btn ${cls}" onclick="previewJumpTrack(${jmCid}, ${it.msg_id})">
              <div class="id-pick-top"><span>#${it.index}</span>${pill}</div>
              <span class="id-pick-num">${it.is_current ? `${TgUI.icon("play")} ` : ""}${it.msg_id}</span>
              ${metaLine}
            </button>
          `;
        }).join("");
      } catch (e) {
        grid.innerHTML = `<div class="ch-sub" style="grid-column:1/-1;color:var(--rose)">${esc(e.message)}</div>`;
      }
    }

    function backToJumpPicker() {
      if (!jmCid) return closeJumpModal();
      clearJumpSeekPreview();
      document.getElementById("jm-picker-view").style.display = "flex";
      document.getElementById("jm-preview-view").style.display = "none";
      loadJumpPage(jmOffset);
    }

    async function previewJumpTrack(cid, msgId) {
      jmCid = cid;
      jmSelectedMsgId = msgId;
      clearJumpSeekPreview();
      const chObj = overviewData && (overviewData.channels || []).find(c => String(c.cid) === String(cid));
      jmCurMsgId = chObj && chObj.player ? chObj.player.current_id : null;
      jmNextMsgId = chObj && chObj.player ? chObj.player.next_id : null;
      const curBtn = document.getElementById("jm-jump-cur-btn");
      const nxtBtn = document.getElementById("jm-jump-next-btn");
      if (curBtn) {
        curBtn.style.display = jmCurMsgId ? "inline-flex" : "none";
        if (jmCurMsgId) curBtn.innerHTML = `${TgUI.icon("play")} Now (${jmCurMsgId})`;
      }
      if (nxtBtn) {
        nxtBtn.style.display = jmNextMsgId ? "inline-flex" : "none";
        if (jmNextMsgId) nxtBtn.innerHTML = `${TgUI.icon("forward-step")} Next (${jmNextMsgId})`;
      }
      document.getElementById("jump-modal").classList.add("open");
      document.getElementById("jm-picker-view").style.display = "none";
      document.getElementById("jm-preview-view").style.display = "flex";
      document.getElementById("jm-title").innerHTML = `${TgUI.icon("film")} Track Preview • Msg ${msgId}`;
      document.getElementById("jm-sub").textContent = `Channel ${cid} • Loading cover & metadata…`;

      const coverBox = document.getElementById("jm-cover-box");
      const nameBox = document.getElementById("jm-file-name");
      const statsGrid = document.getElementById("jm-stats-grid");
      const capBox = document.getElementById("jm-caption");
      const playBtn = document.getElementById("jm-play-btn");
      const seekPreviewBtn = document.getElementById("jm-seek-preview-btn");
      const curSeekBtn = document.getElementById("jm-use-current-seek-btn");
      const startAtInp = document.getElementById("jm-start-at");
      if (startAtInp) startAtInp.value = "";
      if (curSeekBtn) {
        const activeId = Number((chObj && chObj.player && chObj.player.current_id) || (chObj && chObj.stream && chObj.stream.msg_id) || 0);
        const curElap = Math.max(0, Math.floor(Number((chObj && chObj.playback && chObj.playback.elapsed_sec) || 0)));
        if (activeId && activeId === Number(msgId) && curElap > 0) {
          const seekTxt = fmtDurSec(curElap);
          curSeekBtn.dataset.seekPos = seekTxt;
          curSeekBtn.innerHTML = `${TgUI.icon("stopwatch")} Current (${esc(seekTxt)})`;
          curSeekBtn.style.display = "inline-flex";
        } else {
          curSeekBtn.dataset.seekPos = "";
          curSeekBtn.style.display = "none";
        }
      }
      playBtn.dataset.duration = "0";
      coverBox.innerHTML = '<span class="spinner" style="width:26px;height:26px;border-width:3px"></span>';
      nameBox.textContent = `Loading Msg ${msgId}…`;
      statsGrid.innerHTML = "";
      capBox.style.display = "none";
      playBtn.disabled = true;

      try {
        const res = await api(`/api/v1/admin/channel/${cid}/message/${msgId}/preview`);
        if (jmSelectedMsgId !== msgId) return;

        const posTxt = res.index ? `Track #${res.index} / ${res.total}` : "Not in playlist";
        document.getElementById("jm-sub").textContent = `${res.channel_name || cid} (${cid}) • ${posTxt}`;

        const resStr = (res.width && res.height) ? `${res.width}×${res.height}` : "—";
        const durStr = fmtDurSec(res.duration);
        const sizeStr = res.file_size ? fmtBytes(res.file_size) : "Unknown";

        if (res.has_thumb && res.thumb_url) {
          coverBox.innerHTML = `
            <img src="${esc(res.thumb_url)}" alt="Cover for ${msgId}" />
            <span class="cover-pill tl">#${esc(msgId)}</span>
            <span class="cover-pill bl" data-cover-resolution style="${resStr !== "—" ? "" : "display:none"}">${esc(resStr)}</span>
            <span class="cover-pill br" data-cover-duration style="${durStr !== "—" ? "" : "display:none"}">${TgUI.icon("stopwatch")} ${esc(durStr)}</span>
          `;
        } else {
          coverBox.innerHTML = `
            <span class="ch-sub">${TgUI.icon("film")} No cover / thumbnail available</span>
            <span class="cover-pill tl">#${esc(msgId)}</span>
            <span class="cover-pill br" data-cover-duration style="${durStr !== "—" ? "" : "display:none"}">${TgUI.icon("stopwatch")} ${esc(durStr)}</span>
          `;
        }
        const coverImage = coverBox.querySelector("img");
        if (coverImage) {
          coverImage.onerror = () => {
            coverImage.remove();
            const unavailable = document.createElement("span");
            unavailable.className = "ch-sub";
            unavailable.innerHTML = `${TgUI.icon("film")} Cover unavailable`;
            coverBox.insertBefore(unavailable, coverBox.firstChild);
          };
        }

        nameBox.textContent = res.file_name || `Message #${msgId}`;
        statsGrid.innerHTML = `
          <div class="preview-stat"><div class="preview-stat-lbl">File Size</div><div class="preview-stat-val">${esc(sizeStr)}</div></div>
          <div class="preview-stat"><div class="preview-stat-lbl">Duration</div><div class="preview-stat-val" data-preview-value="duration">${esc(durStr)}</div></div>
          <div class="preview-stat"><div class="preview-stat-lbl">Resolution</div><div class="preview-stat-val" data-preview-value="resolution">${esc(resStr)}</div></div>
          <div class="preview-stat"><div class="preview-stat-lbl">MIME Type</div><div class="preview-stat-val" title="${esc(res.mime_type || "—")}">${esc(res.mime_type || "—")}</div></div>
          ${res.metadata_pending
            ? '<div class="ch-sub" id="jm-metadata-status" style="grid-column:1 / -1;color:var(--muted)">Detecting video details…</div>'
            : (res.metadata_warning ? `<div class="ch-sub" style="grid-column:1 / -1;color:var(--amber)">${esc(res.metadata_warning)}</div>` : "")}
        `;
        if (res.caption) {
          capBox.style.display = "block";
          capBox.innerHTML = `<b style="color:var(--text)">Caption:</b> ${esc(res.caption)}`;
        }
        playBtn.dataset.duration = String(Number(res.duration || 0));
        playBtn.disabled = !res.in_playlist;
        playBtn.innerHTML = res.in_playlist ? `${TgUI.icon("play")} Play It` : `${TgUI.icon("triangle-exclamation")} Not in Playlist`;
        seekPreviewBtn.disabled = false;
        if (res.metadata_pending) loadJumpDocumentMetadata(cid, msgId);
      } catch (e) {
        coverBox.innerHTML = `<span class="ch-sub" style="color:var(--rose)">${esc(e.message)}</span>`;
        nameBox.textContent = "Failed loading video details";
      }
    }

    async function loadJumpDocumentMetadata(cid, msgId) {
      try {
        const metadata = await api(
          `/api/v1/admin/channel/${encodeURIComponent(cid)}/message/${encodeURIComponent(msgId)}/metadata`
        );
        if (
          String(jmCid) !== String(cid) ||
          Number(jmSelectedMsgId) !== Number(msgId)
        ) return;

        const duration = Number(metadata.duration || 0);
        const width = Number(metadata.width || 0);
        const height = Number(metadata.height || 0);
        const durationText = fmtDurSec(duration);
        const resolutionText = width && height ? `${width}×${height}` : "—";
        const durationValue = document.querySelector('[data-preview-value="duration"]');
        const resolutionValue = document.querySelector('[data-preview-value="resolution"]');
        if (durationValue) durationValue.textContent = durationText;
        if (resolutionValue) resolutionValue.textContent = resolutionText;
        const durationPill = document.querySelector("#jm-cover-box [data-cover-duration]");
        if (durationPill) {
          durationPill.innerHTML = duration ? `${TgUI.icon("stopwatch")} ${esc(durationText)}` : "";
          durationPill.style.display = duration ? "" : "none";
        }
        const resolutionPill = document.querySelector("#jm-cover-box [data-cover-resolution]");
        if (resolutionPill) {
          resolutionPill.textContent = resolutionText;
          resolutionPill.style.display = resolutionText !== "—" ? "" : "none";
        }
        const status = document.getElementById("jm-metadata-status");
        if (status) {
          status.textContent = metadata.metadata_warning || "";
          status.style.color = metadata.metadata_warning ? "var(--amber)" : "var(--muted)";
        }
        const playBtn = document.getElementById("jm-play-btn");
        if (playBtn) playBtn.dataset.duration = String(duration);
      } catch (error) {
        if (
          String(jmCid) !== String(cid) ||
          Number(jmSelectedMsgId) !== Number(msgId)
        ) return;
        const status = document.getElementById("jm-metadata-status");
        if (status) {
          status.textContent = error.message || "Could not detect video details.";
          status.style.color = "var(--amber)";
        }
      }
    }

    function fillCurrentSeek() {
      const btn = document.getElementById("jm-use-current-seek-btn");
      const input = document.getElementById("jm-start-at");
      if (!input) return;
      const chObj = overviewData && (overviewData.channels || []).find(c => String(c.cid) === String(jmCid));
      const activeId = Number((chObj && chObj.player && chObj.player.current_id) || (chObj && chObj.stream && chObj.stream.msg_id) || 0);
      const liveElap = Math.max(0, Math.floor(Number((chObj && chObj.playback && chObj.playback.elapsed_sec) || 0)));
      const pos = (activeId && activeId === Number(jmSelectedMsgId) && liveElap > 0)
        ? fmtDurSec(liveElap)
        : (btn && btn.dataset.seekPos ? btn.dataset.seekPos : "");
      if (pos) {
        input.value = pos;
        input.focus();
      }
    }

    async function previewJumpFrame() {
      if (!jmCid || !jmSelectedMsgId) return;
      const position = (document.getElementById("jm-start-at")?.value || "").trim() || "0";
      const output = document.getElementById("jm-seek-preview-output");
      const status = document.getElementById("jm-seek-preview-status");
      const image = document.getElementById("jm-seek-preview-img");
      const button = document.getElementById("jm-seek-preview-btn");
      const requestId = ++jmSeekPreviewRequest;
      const msgId = jmSelectedMsgId;
      output.style.display = "grid";
      status.textContent = `Loading frame at ${position}…`;
      image.style.display = "none";
      button.disabled = true;

      try {
        const query = new URLSearchParams({
          msg_id: String(msgId),
          position,
          r: String(requestId),
        });
        const response = await fetch(
          `/api/v1/admin/channel/${encodeURIComponent(jmCid)}/seek-preview?${query}`,
          { credentials: "same-origin" }
        );
        if (response.status === 401) {
          location.replace("/admin");
          throw new Error("Session expired");
        }
        if (!response.ok) {
          const data = await response.json().catch(() => ({}));
          throw new Error(data.detail || "Seek preview unavailable");
        }

        const blob = await response.blob();
        if (requestId !== jmSeekPreviewRequest || msgId !== jmSelectedMsgId) return;
        if (jmSeekPreviewObjectUrl) URL.revokeObjectURL(jmSeekPreviewObjectUrl);
        jmSeekPreviewObjectUrl = URL.createObjectURL(blob);
        image.src = jmSeekPreviewObjectUrl;
        image.style.display = "block";
        const actualSec = Number(response.headers.get("X-Seek-Preview-Timestamp"));
        const actualTime = Number.isFinite(actualSec)
          ? (fmtDurSec(actualSec) === "—" ? "0:00" : fmtDurSec(actualSec))
          : position;
        status.textContent = `Frame preview at ${actualTime} • Msg ${msgId}`;
      } catch (e) {
        if (requestId !== jmSeekPreviewRequest || msgId !== jmSelectedMsgId) return;
        status.textContent = e.message;
        showToast("" + e.message);
      } finally {
        if (requestId === jmSeekPreviewRequest && msgId === jmSelectedMsgId) {
          button.disabled = false;
        }
      }
    }

    async function playJumpPreview() {
      if (!jmCid || !jmSelectedMsgId) return;
      const btn = document.getElementById("jm-play-btn");
      const startVal = (document.getElementById("jm-start-at")?.value || "").trim();
      const durSec = Number(btn.dataset.duration || 0);
      btn.disabled = true;
      btn.innerHTML = '<span class="spinner"></span> Switching…';
      try {
        const ok = await jumpTo(jmCid, jmSelectedMsgId, true, startVal, durSec);
        if (ok) closeJumpModal();
      } finally {
        btn.disabled = false;
        btn.innerHTML = `${TgUI.icon("play")} Play It`;
      }
    }

    function getSeekCooldownRemSec(cid) {
      const until = chSeekCooldownUntil.get(String(cid)) || 0;
      const remMs = until - Date.now();
      return remMs > 0 ? Math.ceil(remMs / 1000) : 0;
    }

    function checkSeekCooldown(cid) {
      const rem = getSeekCooldownRemSec(cid);
      if (rem > 0) {
        showToast(`Seeked recently — try again after ${rem}s`);
        return false;
      }
      return true;
    }

    function updateSeekCooldownUI() {
      const cards = document.querySelectorAll("#channels-grid article.card[data-cid]");
      for (const card of cards) {
        const cid = card.dataset.cid;
        const rem = getSeekCooldownRemSec(cid);
        if (rem <= 0) chSeekCooldownUntil.delete(String(cid));
        const cdEl = card.querySelector('[data-slot="seek-cd"]');
        if (cdEl) cdEl.innerHTML = rem > 0 ? `${TgUI.icon("hourglass-half")} Seek cooldown ${rem}s` : "";
        const trackWrap = card.querySelector('[data-slot="progress-track"]');
        if (trackWrap) trackWrap.classList.toggle("on-cooldown", rem > 0);
      }
    }

    let seekPreviewTimer = 0;
    let seekPreviewTimerTrack = null;
    let seekPreviewRequest = 0;

    function clearSeekPreviewTimer(track = null) {
      if (track && seekPreviewTimerTrack !== track) return;
      clearTimeout(seekPreviewTimer);
      seekPreviewTimer = 0;
      seekPreviewTimerTrack = null;
    }

    function scheduleSeekPreview(track, cid, msgId, sec) {
      const bucketKey = `${msgId}:${Math.floor(sec / 2)}`;
      if (
        track.dataset.seekPreviewBucket === bucketKey &&
        track.classList.contains("previewing")
      ) {
        positionSeekPreview(track, sec);
        const loading = track.querySelector('[data-slot="seek-preview-loading"]');
        if (loading && loading.style.display !== "none") {
          loading.textContent = `Loading ${fmtDurSec(sec)}…`;
        }
        return;
      }
      clearSeekPreviewTimer();
      const requestId = prepareSeekPreview(track, sec, bucketKey);
      if (!requestId) return;
      seekPreviewTimerTrack = track;
      seekPreviewTimer = setTimeout(() => {
        clearSeekPreviewTimer(track);
        requestSeekPreview(track, cid, msgId, sec, requestId);
      }, 120);
    }

    function positionSeekPreview(track, sec) {
      const preview = track.querySelector('[data-slot="seek-preview"]');
      if (!preview) return;
      const rect = track.getBoundingClientRect();
      const durSec = Number((track.closest("article.card")?.dataset?.duration) || 0);
      const pct = durSec > 0 ? Math.max(0, Math.min(100, sec * 100 / durSec)) : 0;
      preview.style.left = `${Math.max(90, Math.min(rect.width - 90, rect.width * pct / 100))}px`;
      preview.style.transform = "translateX(-50%)";
    }

    function prepareSeekPreview(track, sec, bucketKey) {
      if (!track) return 0;
      const preview = track.querySelector('[data-slot="seek-preview"]');
      const loading = track.querySelector('[data-slot="seek-preview-loading"]');
      const img = track.querySelector('[data-slot="seek-preview-img"]');
      if (!preview || !loading || !img) return 0;

      positionSeekPreview(track, sec);
      const requestId = ++seekPreviewRequest;
      track.dataset.seekPreviewRequest = String(requestId);
      track.dataset.seekPreviewBucket = bucketKey;
      img.onload = null;
      img.onerror = null;
      img.style.display = "none";
      img.removeAttribute("src");
      loading.style.display = "grid";
      loading.textContent = `Loading ${fmtDurSec(sec)}…`;
      track.classList.add("previewing");
      return requestId;
    }

    function requestSeekPreview(track, cid, msgId, sec, requestId) {
      if (
        !track ||
        !cid ||
        !msgId ||
        sec < 0 ||
        track.dataset.seekPreviewRequest !== String(requestId)
      ) return;
      const loading = track.querySelector('[data-slot="seek-preview-loading"]');
      const img = track.querySelector('[data-slot="seek-preview-img"]');
      if (!loading || !img) return;
      const card = track.closest("article.card");
      const isCurrentRequest = () =>
        track.isConnected &&
        track.dataset.seekPreviewRequest === String(requestId) &&
        Number(card?.dataset?.msgId || 0) === Number(msgId) &&
        track.classList.contains("previewing");

      img.onload = () => {
        if (!isCurrentRequest()) return;
        img.style.display = "block";
        loading.style.display = "none";
      };
      img.onerror = () => {
        if (!isCurrentRequest()) return;
        delete track.dataset.seekPreviewBucket;
        img.style.display = "none";
        loading.style.display = "grid";
        loading.textContent = "Preview unavailable";
      };
      img.src = `/api/v1/admin/channel/${encodeURIComponent(cid)}/seek-preview?seconds=${encodeURIComponent(sec)}&msg_id=${encodeURIComponent(msgId)}&r=${requestId}`;
    }

    function previewSeekHover(ev, cid) {
      if (activeSeekDrag) return;
      const track = ev.currentTarget;
      const card = track.closest("article.card");
      const durSec = Number(card?.dataset?.duration || 0);
      const msgId = Number(card?.dataset?.msgId || 0);
      if (!durSec || !msgId) return;
      const rect = track.getBoundingClientRect();
      if (!rect || rect.width <= 0) return;
      const pct = Math.max(0, Math.min(1, (ev.clientX - rect.left) / rect.width));
      const sec = Math.round(pct * durSec);
      scheduleSeekPreview(track, cid, msgId, sec);
    }

    function hideSeekPreview(track) {
      if (!track) return;
      if (activeSeekDrag && activeSeekDrag.track === track) return;
      invalidateSeekPreview(track);
    }

    function invalidateSeekPreview(track) {
      if (!track) return;
      clearSeekPreviewTimer(track);
      const requestId = ++seekPreviewRequest;
      track.dataset.seekPreviewRequest = String(requestId);
      delete track.dataset.seekPreviewBucket;
      const img = track.querySelector('[data-slot="seek-preview-img"]');
      if (img) {
        img.onload = null;
        img.onerror = null;
        img.style.display = "none";
        img.removeAttribute("src");
      }
      track.classList.remove("previewing");
    }

    function applyDragVisual(drag, clientX) {
      const rect = drag.track.getBoundingClientRect();
      if (!rect || rect.width <= 0) return;
      const ratio = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
      const pct = ratio * 100;
      const sec = Math.round(ratio * drag.durSec);
      drag.pct = pct;
      drag.sec = sec;
      const tsStr = fmtDurSec(sec) !== "—" ? fmtDurSec(sec) : "0:00";
      if (drag.fill) drag.fill.style.width = `${pct}%`;
      if (drag.thumb) drag.thumb.style.left = `${pct}%`;
      if (drag.bubble) {
        drag.bubble.style.left = `${pct}%`;
        drag.bubble.textContent = tsStr;
      }
      if (drag.elapEl) drag.elapEl.textContent = tsStr;
      scheduleSeekPreview(drag.track, drag.cid, drag.msgId, drag.sec);
    }

    function startSeekDrag(ev, cid) {
      if (ev.button !== undefined && ev.button !== 0) return;
      const track = ev.currentTarget;
      const card = track && track.closest("article.card");
      const durSec = Number((card && card.dataset && card.dataset.duration) || 0);
      if (!durSec || durSec <= 0) return;
      if (!checkSeekCooldown(cid)) return;
      ev.preventDefault();

      activeSeekDrag = {
        cid,
        card,
        track,
        fill: track.querySelector('[data-slot="progress"]'),
        thumb: track.querySelector('[data-slot="seek-thumb"]'),
        bubble: track.querySelector('[data-slot="seek-bubble"]'),
        elapEl: card ? card.querySelector('[data-slot="time-elapsed"]') : null,
        durSec,
        msgId: Number((card && card.dataset && card.dataset.msgId) || 0),
        pct: 0,
        sec: 0,
        pointerId: ev.pointerId,
      };
      track.classList.add("dragging");
      if (track.setPointerCapture && ev.pointerId !== undefined) {
        try { track.setPointerCapture(ev.pointerId); } catch (_) {}
      }
      applyDragVisual(activeSeekDrag, ev.clientX);
    }

    window.addEventListener("pointermove", ev => {
      if (!activeSeekDrag) return;
      applyDragVisual(activeSeekDrag, ev.clientX);
    });

    window.addEventListener("pointerup", ev => {
      if (!activeSeekDrag) return;
      applyDragVisual(activeSeekDrag, ev.clientX);
      const drag = activeSeekDrag;
      activeSeekDrag = null;
      drag.track.classList.remove("dragging");
      hideSeekPreview(drag.track);
      if (drag.track.releasePointerCapture && drag.pointerId !== undefined) {
        try { drag.track.releasePointerCapture(drag.pointerId); } catch (_) {}
      }
      const tsLabel = fmtDurSec(drag.sec) !== "—" ? fmtDurSec(drag.sec) : "0:00";
      seekTo(drag.cid, String(drag.sec), {
        skipCooldownCheck: true,
        optimisticPct: drag.pct,
        optimisticSec: drag.sec,
        confirmLabel: tsLabel,
        msgId: drag.msgId,
      });
    });

    window.addEventListener("pointercancel", () => {
      if (!activeSeekDrag) return;
      activeSeekDrag.track.classList.remove("dragging");
      hideSeekPreview(activeSeekDrag.track);
      activeSeekDrag = null;
      renderOverview();
    });

    async function _performSeek(cid, payload, opts = {}) {
      const cidKey = String(cid);
      if (!opts.skipCooldownCheck && !checkSeekCooldown(cid)) {
        renderOverview();
        return false;
      }

      if (seekConfirmEnabled) {
        const chObj = overviewData && (overviewData.channels || []).find(c => String(c.cid) === cidKey);
        const chLabel = (chObj && chObj.channel_name) ? `${chObj.channel_name} (${cid})` : String(cid);
        const targetText = opts.confirmLabel
          || (payload.delta !== undefined
            ? `${Number(payload.delta) >= 0 ? "+" : ""}${payload.delta}s`
            : String(payload.position || ""));
        if (!confirm(`Confirm seek on ${chLabel} to ${targetText}?`)) {
          renderOverview();
          return false;
        }
      }

      const card = document.querySelector(`#channels-grid article.card[data-cid="${cid}"]`);
      const curMsgId = opts.msgId || Number((card && card.dataset && card.dataset.msgId) || 0);
      const durSec = Number((card && card.dataset && card.dataset.duration) || 0);
      chSeekCooldownUntil.set(cidKey, Date.now() + SEEK_COOLDOWN_MS);
      if (opts.optimisticPct !== undefined && opts.optimisticSec !== undefined) {
        chSeekOptimistic.set(cidKey, {
          pct: opts.optimisticPct,
          sec: opts.optimisticSec,
          msgId: curMsgId,
          until: Date.now() + 6500,
        });
      }
      updateSeekCooldownUI();

      try {
        const res = await api(`/api/v1/admin/channel/${cid}/seek`, {
          method: "POST",
          body: JSON.stringify(payload)
        });
        if (durSec > 0 && res.seek_sec !== undefined) {
          const finalPct = Math.max(0, Math.min(100, (Number(res.seek_sec) / durSec) * 100));
          chSeekOptimistic.set(cidKey, {
            pct: finalPct,
            sec: Number(res.seek_sec),
            msgId: curMsgId,
            until: Date.now() + 6500,
          });
        }
        overviewData = res.overview;
        renderOverview();
        if (opts.onSuccess) opts.onSuccess(res);
        showToast(`Seeked ${cid} → ${res.seek_label}`);
        return true;
      } catch (e) {
        chSeekCooldownUntil.delete(cidKey);
        chSeekOptimistic.delete(cidKey);
        renderOverview();
        showToast("" + e.message);
        return false;
      }
    }

    async function seekTo(cid, positionOverride = null, opts = {}) {
      const inp = document.getElementById(`seek-${cid}`);
      const raw = positionOverride !== null ? String(positionOverride).trim() : (inp ? inp.value.trim() : "");
      if (!raw) return showToast("Enter seek position (e.g. 05:30, +30s, or 50%)");
      return _performSeek(cid, { position: raw }, {
        ...opts,
        onSuccess: () => {
          if (inp && positionOverride === null) inp.value = "";
        },
      });
    }

    async function seekDelta(cid, deltaSec) {
      return _performSeek(cid, { delta: Number(deltaSec) });
    }

    async function jumpTo(cid, explicitId = null, skipPreview = false, startPosition = "", previewDurSec = 0) {
      const inp = document.getElementById(`jump-${cid}`);
      if (explicitId === null && !skipPreview) {
        const typed = Number(inp ? inp.value : 0);
        if (!typed) return openJumpBrowser(cid);
        return previewJumpTrack(cid, typed);
      }
      const msgId = explicitId !== null ? explicitId : Number(inp ? inp.value : 0);
      if (!msgId) {
        showToast("Enter a valid message ID");
        return false;
      }
      const payload = { msg_id: msgId };
      if (startPosition) {
        payload.position = startPosition;
        if (previewDurSec > 0) payload.duration_sec = previewDurSec;
      }
      try {
        const res = await api(`/api/v1/admin/channel/${cid}/jump`, {
          method: "POST",
          body: JSON.stringify(payload)
        });
        chSeekCooldownUntil.delete(String(cid));
        chSeekOptimistic.delete(String(cid));
        overviewData = res.overview;
        renderOverview();
        if (inp) inp.value = "";
        showToast(res.start_at > 0 ? `Jumped ${cid} → ${msgId} (${fmtDurSec(res.start_at)})` : `Jumped ${cid} → ${msgId}`);
        return true;
      } catch (e) {
        showToast("" + e.message);
        return false;
      }
    }

    function computeSchedTag(sched, inPause, schedSlots) {
      const slots = Array.isArray(schedSlots) ? schedSlots : [];
      const activeSlotCount = slots.filter(s => s && s.enabled !== false && (s.start_at || s.pause_at)).length;
      if (!sched || !sched.enabled) return "Off";
      let schedCountdown = "";
      if (activeSlotCount > 0) {
        const nowD = new Date();
        const nowSec = nowD.getHours() * 3600 + nowD.getMinutes() * 60 + nowD.getSeconds();
        let bestDelta = null;
        let bestAct = "";
        for (const s of slots) {
          if (!s || s.enabled === false) continue;
          for (const [k, act] of [["start_at", "Start"], ["pause_at", "Pause"]]) {
            const v = String(s[k] || "").trim();
            if (/^\d{2}:\d{2}$/.test(v)) {
              const [hh, mm] = v.split(":").map(Number);
              let d = hh * 3600 + mm * 60 - nowSec;
              if (d <= 0) d += 86400;
              if (bestDelta === null || d < bestDelta) {
                bestDelta = d;
                bestAct = act;
              }
            }
          }
        }
        if (bestDelta !== null) {
          const h = Math.floor(bestDelta / 3600);
          const m = Math.floor((bestDelta % 3600) / 60);
          const s = bestDelta % 60;
          const txt = h ? `${h}h ${String(m).padStart(2, "0")}m` : (m < 10 ? `${m}m ${String(s).padStart(2, "0")}s` : `${m}m`);
          schedCountdown = ` • ${bestAct} ${txt}`;
        }
      }
      return `${activeSlotCount} slot${activeSlotCount === 1 ? "" : "s"} • ${inPause ? "Off-hours" : "Active"}${schedCountdown}`;
    }

    function syncPresetSelector(presets) {
      const sel = document.getElementById("bulk-preset-select");
      if (!sel || document.activeElement === sel) return;
      const names = Object.keys(presets || {}).sort();
      const nextKey = names.join("|");
      if (sel.dataset.presetsKey === nextKey) return;
      sel.dataset.presetsKey = nextKey;
      const prev = sel.value;
      if (!names.length) {
        sel.innerHTML = '<option value="">No presets saved</option>';
        return;
      }
      sel.innerHTML = names.map(n => `<option value="${esc(n)}" ${n === prev ? "selected" : ""}>${esc(n)}</option>`).join("");
    }

    async function saveChannelMeta(cid, btn = null) {
      const catEl = document.querySelector(`[data-meta-cat="${cid}"]`);
      const ordEl = document.querySelector(`[data-meta-order="${cid}"]`);
      const category = catEl ? catEl.value.trim() : "";
      const sort_order = ordEl ? Number(ordEl.value || 0) : 0;
      try {
        await withBtnLoading(btn, async () => {
          const data = await api(`/api/v1/admin/channel/${cid}/meta`, {
            method: "POST",
            body: JSON.stringify({ category, sort_order }),
          });
          applyOverview(data.overview);
          showToast("Channel category and order saved", "success");
        });
      } catch (e) {
        showToast(e.message, "error");
      }
    }

    function togglePresetCreator(forceState) {
      const form = document.getElementById("preset-creator-form");
      if (!form) return;
      const show = typeof forceState === "boolean" ? forceState : form.style.display === "none";
      form.style.display = show ? "flex" : "none";
      if (show) {
        const inp = document.getElementById("preset-new-name");
        if (inp) inp.focus();
      }
    }

    async function createPresetFromForm(btn = null) {
      const nameEl = document.getElementById("preset-new-name");
      const qualEl = document.getElementById("preset-new-quality");
      const enEl = document.getElementById("preset-new-sched-en");
      const startEl = document.getElementById("preset-new-start");
      const pauseEl = document.getElementById("preset-new-pause");
      const name = nameEl ? nameEl.value.trim() : "";
      if (!name) {
        showToast("Enter a preset name", "warning");
        if (nameEl) nameEl.focus();
        return;
      }
      const qual = qualEl ? qualEl.value : "auto";
      const enabled = Boolean(enEl && enEl.checked);
      const start_at = startEl ? startEl.value : "";
      const pause_at = pauseEl ? pauseEl.value : "";
      const sched = {
        enabled,
        start_at: enabled ? start_at : "",
        pause_at: enabled ? pause_at : "",
        slots: enabled ? [{ enabled: true, start_at, pause_at }] : [],
      };
      try {
        await withBtnLoading(btn, async () => {
          const data = await api("/api/v1/admin/presets", {
            method: "POST",
            body: JSON.stringify({ name, video_quality: qual, schedule: sched }),
          });
          applyOverview(data.overview);
          const sel = document.getElementById("bulk-preset-select");
          if (sel) {
            delete sel.dataset.presetsKey;
            syncPresetSelector(data.presets || {});
            sel.value = data.name || name;
          }
          if (nameEl) nameEl.value = "";
          togglePresetCreator(false);
          showToast(`Saved preset "${name}"`, "success");
        });
      } catch (e) {
        showToast(e.message, "error");
      }
    }

    async function applyBulkPreset(btn = null) {
      const sel = document.getElementById("bulk-preset-select");
      const name = sel ? sel.value : "";
      if (!name) {
        showToast("Select or save a preset first", "warning");
        return;
      }
      try {
        await withBtnLoading(btn, async () => {
          const data = await api("/api/v1/admin/presets/apply", {
            method: "POST",
            body: JSON.stringify({ name }),
          });
          applyOverview(data.overview);
          showToast(`Applied "${name}" to ${data.applied} channel(s)`, "success");
        });
      } catch (e) {
        showToast(e.message, "error");
      }
    }

    async function deleteBulkPreset(btn = null) {
      const sel = document.getElementById("bulk-preset-select");
      const name = sel ? sel.value : "";
      if (!name) return;
      try {
        await withBtnLoading(btn, async () => {
          const data = await api(`/api/v1/admin/presets/${encodeURIComponent(name)}`, { method: "DELETE" });
          applyOverview(data.overview);
          showToast(`Deleted preset "${name}"`, "info");
        });
      } catch (e) {
        showToast(e.message, "error");
      }
    }

