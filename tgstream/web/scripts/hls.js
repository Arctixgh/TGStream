(() => {
  const { esc, fmtBytes, fmtDuration, fmtEndsText, selectAllInput } = window.TgUI;
  let hlsInstance = null;
  let lastChannels = [];
  let networkBase = "";
  let activeFilter = "all";
  let activeCategory = "all";
  let activePlayerUrl = "";
  let activePlayerCid = null;
  const cardShareOpen = new Map();
  let lanDisclosureInitialized = false;
  const prismPlayStreamButtonLabel = document.getElementById("prismplay-stream-button-label").textContent;
  let preferredAudioLang = "";
  let preferredAudioIndex = 0;
  const chLogoCache = new Map();

  function syncHeaderHeight() {
    const header = document.querySelector(".hub-header");
    if (!header) return;
    const h = Math.ceil(header.getBoundingClientRect().height);
    if (h > 0) {
      document.documentElement.style.setProperty("--hub-header-h", `${h}px`);
    }
  }

  syncHeaderHeight();
  const hubHeaderEl = document.querySelector(".hub-header");
  if (hubHeaderEl && typeof ResizeObserver !== "undefined") {
    new ResizeObserver(syncHeaderHeight).observe(hubHeaderEl);
  }
  window.addEventListener("resize", syncHeaderHeight, { passive: true });

  const initialLanInput = document.getElementById("lan-home-input");
  if (initialLanInput && !initialLanInput.value) {
    initialLanInput.value = location.origin + "/";
  }

  TgUI.initTheme("theme-btn");

  function openCopyModal(text) {
    const modal = document.getElementById("copy-modal");
    const inp = document.getElementById("copy-modal-input");
    inp.value = text;
    modal.classList.add("open");
    setTimeout(() => selectAllInput(inp), 40);
  }

  function closeCopyModal() {
    document.getElementById("copy-modal").classList.remove("open");
  }

  function copyText(text, btn) {
    TgUI.copyText(text, { btn, label: text, onFallback: openCopyModal });
  }

  function getChannelUrls(ch) {
    const currentUrl = location.origin + ch.hls_url;
    const lanUrl = (networkBase || location.origin) + ch.hls_url;
    return { currentUrl, lanUrl };
  }

  function copyLanHome(btn) {
    copyText((networkBase || location.origin) + "/", btn);
  }

  function copyUrl(cid, useNetwork, btn) {
    const ch = lastChannels.find((c) => String(c.cid) === String(cid));
    if (!ch) return;
    const { currentUrl, lanUrl } = getChannelUrls(ch);
    copyText(useNetwork ? lanUrl : currentUrl, btn);
  }

  function copyActivePlayerUrl(btn) {
    if (activePlayerUrl) copyText(activePlayerUrl, btn);
  }

  function changeAudioTrack(idx) {
    if (hlsInstance && idx !== "") {
      const i = Number(idx);
      preferredAudioIndex = i;
      const tr = (hlsInstance.audioTracks || [])[i];
      preferredAudioLang = tr ? tr.lang || tr.name || "" : "";
      hlsInstance.audioTrack = i;
    }
  }

  function showPlayerError(msg) {
    const box = document.getElementById("player-error");
    if (!box) return;
    box.textContent = msg || "";
    box.classList.toggle("show", Boolean(msg));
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

  function updateActivePlayerEnds() {
    const el = document.getElementById("player-ends");
    const epgBox = document.getElementById("player-epg");
    const epgList = document.getElementById("player-epg-list");
    if (!el || activePlayerCid == null) return;
    const ch = lastChannels.find((c) => String(c.cid) === String(activePlayerCid));
    if (!ch) {
      el.textContent = "";
      if (epgBox) epgBox.hidden = true;
      return;
    }
    const nextSchedStart = getNextScheduleStart(ch.schedule);
    const info = ch.state === "scheduled"
      ? { full: nextSchedStart ? `Scheduled off-hours (starts ${nextSchedStart})` : "Scheduled off-hours" }
      : fmtEndsText(ch, ch.state === "paused", ch.state !== "idle", ch.state === "sleeping" || Boolean(ch.paused_idle));
    el.innerHTML = info.full !== "—" ? `${TgUI.icon("flag-checkered")} ${esc(info.full)}` : "";

    if (epgBox && epgList) {
      const upcoming = Array.isArray(ch.upcoming) ? ch.upcoming : [];
      if (!upcoming.length) {
        epgBox.hidden = true;
        epgList.innerHTML = "";
      } else {
        epgBox.hidden = false;
        epgList.innerHTML = upcoming.slice(0, 4).map((u, idx) => {
          const eta = u.est_start_ts
            ? new Date(Number(u.est_start_ts) * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
            : (idx === 0 ? "Next" : `+${idx + 1}`);
          const dur = u.duration_sec ? fmtDuration(u.duration_sec) : "";
          return `
            <div class="player-epg-item">
              <span class="player-epg-eta">${esc(eta)}</span>
              <span class="player-epg-name" title="${esc(u.file_name || "")}">${esc(u.file_name || `Msg ${u.msg_id}`)}</span>
              ${dur ? `<span class="player-epg-dur">${esc(dur)}</span>` : ""}
            </div>
          `;
        }).join("");
      }
    }
  }

  function copyM3uPlaylist(btn) {
    const url = `${networkBase || window.location.origin}/playlist.m3u`;
    copyText(url, btn);
  }

  function copyXmltvEpg(btn) {
    const url = `${networkBase || window.location.origin}/epg.xml`;
    copyText(url, btn);
  }

  function prismPlayUrl(action, mediaUrl) {
    const params = new URLSearchParams({ url: mediaUrl });
    return `prismplay://${action}?${params.toString()}`;
  }

  function openPrismPlaylist() {
    const url = `${networkBase || window.location.origin}/playlist.m3u`;
    window.location.assign(prismPlayUrl("playlist", url));
  }

  function syncPlayUrlParam(cid) {
    try {
      const u = new URL(window.location.href);
      if (cid !== null && cid !== undefined && cid !== "") u.searchParams.set("play", String(cid));
      else u.searchParams.delete("play");
      history.replaceState(null, "", u.pathname + u.search + u.hash);
    } catch (_) {}
  }

  function snapToLive() {
    const video = document.getElementById("video");
    if (!video) return;
    if (hlsInstance && typeof hlsInstance.liveSyncPosition === "number" && Number.isFinite(hlsInstance.liveSyncPosition)) {
      video.currentTime = hlsInstance.liveSyncPosition;
    } else if (video.seekable && video.seekable.length > 0) {
      video.currentTime = video.seekable.end(video.seekable.length - 1);
    }
    video.play().catch(() => {});
  }

  async function togglePiP() {
    const video = document.getElementById("video");
    if (!video || !document.pictureInPictureEnabled) return;
    try {
      if (document.pictureInPictureElement) {
        await document.exitPictureInPicture();
      } else {
        await video.requestPictureInPicture();
      }
    } catch (_) {}
  }

  function restoreVideoPrefs(video) {
    try {
      const vol = localStorage.getItem("tgstream_hls_volume");
      if (vol !== null && !Number.isNaN(Number(vol))) {
        video.volume = Math.max(0, Math.min(1, Number(vol)));
      }
      const muted = localStorage.getItem("tgstream_hls_muted");
      if (muted !== null) {
        video.muted = muted === "1";
      }
    } catch (_) {}
    if (!video.dataset.prefBound) {
      video.dataset.prefBound = "1";
      video.addEventListener("volumechange", () => {
        try {
          localStorage.setItem("tgstream_hls_volume", String(video.volume));
          localStorage.setItem("tgstream_hls_muted", video.muted ? "1" : "0");
        } catch (_) {}
      });
    }
  }

  function playStream(cid) {
    const ch = lastChannels.find((c) => String(c.cid) === String(cid));
    if (!ch) return;
    if (!ch.hls_ready || ch.schedule_paused || ch.state === "paused" || ch.state === "idle") return;
    const name = ch.channel_name;
    const url = ch.hls_url;
    const { lanUrl } = getChannelUrls(ch);
    activePlayerUrl = lanUrl;
    activePlayerCid = ch.cid;
    syncPlayUrlParam(ch.cid);
    updateActivePlayerEnds();

    const workspace = document.getElementById("hub-workspace");
    const panel = document.getElementById("player-panel");
    const video = document.getElementById("video");
    const audioSel = document.getElementById("audio-track-select");
    const liveBtn = document.getElementById("live-edge-btn");
    const pipBtn = document.getElementById("pip-btn");
    audioSel.classList.remove("show");
    audioSel.innerHTML = "";
    if (liveBtn) liveBtn.style.display = "inline-flex";
    if (pipBtn) pipBtn.style.display = document.pictureInPictureEnabled ? "inline-flex" : "none";
    showPlayerError("");
    restoreVideoPrefs(video);

    document.getElementById("player-title").textContent = name;
    document.getElementById("player-raw-link").href = url;
    panel.classList.add("active");
    if (workspace) workspace.classList.add("is-watching");
    const navPlayerLink = document.getElementById("nav-player-link");
    if (navPlayerLink) navPlayerLink.hidden = false;

    if (hlsInstance) {
      hlsInstance.destroy();
      hlsInstance = null;
    }

    if (window.Hls && Hls.isSupported()) {
      let mediaRecoveries = 0;
      hlsInstance = new Hls({ lowLatencyMode: false, liveSyncDurationCount: 2 });
      hlsInstance.loadSource(url);
      hlsInstance.attachMedia(video);
      hlsInstance.on(Hls.Events.MANIFEST_PARSED, () => {
        video.play().catch(() => {});
      });
      hlsInstance.on(Hls.Events.AUDIO_TRACKS_UPDATED, (_, data) => {
        const tracks = data.audioTracks || [];
        if (tracks.length > 0) {
          let target = hlsInstance.audioTrack;
          if (preferredAudioLang) {
            const match = tracks.findIndex((t) => (t.lang || t.name || "") === preferredAudioLang);
            if (match >= 0) target = match;
          } else if (preferredAudioIndex >= 0 && preferredAudioIndex < tracks.length) {
            target = preferredAudioIndex;
          }
          if (target < 0 || target >= tracks.length) target = 0;
          if (hlsInstance.audioTrack !== target) {
            hlsInstance.audioTrack = target;
          }
        }
        if (tracks.length > 1) {
          audioSel.innerHTML = tracks
            .map(
              (t, i) =>
                `<option value="${i}" ${i === hlsInstance.audioTrack ? "selected" : ""}>${esc(t.name || t.lang || "Track " + (i + 1))}</option>`
            )
            .join("");
          audioSel.classList.add("show");
        } else {
          audioSel.classList.remove("show");
        }
      });
      hlsInstance.on(Hls.Events.ERROR, (_, data) => {
        if (!data.fatal) return;
        if (data.type === Hls.ErrorTypes.NETWORK_ERROR) {
          showPlayerError("Stream buffering or reconnecting (" + data.details + ")");
          hlsInstance.startLoad();
        } else if (data.type === Hls.ErrorTypes.MEDIA_ERROR && mediaRecoveries < 2) {
          mediaRecoveries += 1;
          hlsInstance.recoverMediaError();
        } else {
          showPlayerError("Browser cannot decode this stream (" + data.details + "). Try VLC / MPV with the Copy Stream link.");
        }
      });
    } else if (video.canPlayType("application/vnd.apple.mpegurl")) {
      video.src = url;
      video.onerror = () => showPlayerError("Native HLS playback failed. Try copying the stream URL into VLC / MPV.");
      video.play().catch(() => {});
    } else {
      showPlayerError("HLS playback is not supported in this browser. Copy the stream URL into VLC or MPV.");
    }
    renderGrid();
    requestAnimationFrame(() => {
      const header = document.querySelector(".hub-header");
      const offset = (header ? header.getBoundingClientRect().height : 64) + 12;
      const top = Math.max(0, window.scrollY + panel.getBoundingClientRect().top - offset);
      window.scrollTo({ top, behavior: "smooth" });
    });
  }

  function closePlayer() {
    const workspace = document.getElementById("hub-workspace");
    const panel = document.getElementById("player-panel");
    const video = document.getElementById("video");
    const audioSel = document.getElementById("audio-track-select");
    if (hlsInstance) {
      hlsInstance.destroy();
      hlsInstance = null;
    }
    audioSel.classList.remove("show");
    audioSel.innerHTML = "";
    showPlayerError("");
    video.onerror = null;
    video.pause();
    video.removeAttribute("src");
    video.load();
    activePlayerUrl = "";
    activePlayerCid = null;
    syncPlayUrlParam(null);
    const liveBtn = document.getElementById("live-edge-btn");
    const pipBtn = document.getElementById("pip-btn");
    if (liveBtn) liveBtn.style.display = "none";
    if (pipBtn) pipBtn.style.display = "none";
    const endsEl = document.getElementById("player-ends");
    if (endsEl) endsEl.textContent = "";
    const epgBox = document.getElementById("player-epg");
    if (epgBox) epgBox.hidden = true;
    panel.classList.remove("active");
    if (workspace) workspace.classList.remove("is-watching");
    const navPlayerLink = document.getElementById("nav-player-link");
    if (navPlayerLink) navPlayerLink.hidden = true;
    renderGrid();
  }

  function setFilter(state, btn) {
    activeFilter = state;
    document.querySelectorAll("#filter-tabs .tab").forEach((el) => el.classList.remove("active"));
    if (btn) btn.classList.add("active");
    renderGrid();
  }

  function setCategoryFilter(cat) {
    activeCategory = cat || "all";
    renderGrid();
  }

  function syncCategoryFilter() {
    const sel = document.getElementById("category-filter");
    if (!sel) return;
    const cats = Array.from(new Set(lastChannels.map((c) => String(c.category || "").trim()).filter(Boolean))).sort();
    if (!cats.length) {
      sel.hidden = true;
      activeCategory = "all";
      return;
    }
    if (activeCategory !== "all" && !cats.includes(activeCategory)) activeCategory = "all";
    sel.innerHTML = `<option value="all">All Categories</option>` + cats.map((c) => `<option value="${esc(c)}" ${c === activeCategory ? "selected" : ""}>${esc(c)}</option>`).join("");
    sel.hidden = false;
  }

  function setCardShareOpen(cid, isOpen) {
    cardShareOpen.set(String(cid), Boolean(isOpen));
  }

  function applyFilter() {
    renderGrid();
  }

  function renderGrid() {
    const grid = document.getElementById("grid");
    const q = (document.getElementById("search-input").value || "").trim().toLowerCase();
    const filtered = lastChannels.filter((ch) => {
      if (activeFilter !== "all" && ch.state !== activeFilter
          && !(activeFilter === "scheduled" && ch.schedule_active)) return false;
      if (activeCategory !== "all" && String(ch.category || "").trim() !== activeCategory) return false;
      if (q) {
        const hay = (String(ch.channel_name || "") + " " + String(ch.cid || "") + " " + String(ch.file_name || "")).toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    if (!filtered.length) {
      grid.className = "";
      grid.innerHTML = lastChannels.length
        ? '<div class="empty">No channels match your current filter.</div>'
        : '<div class="empty">No active HLS streams right now.</div>';
      return;
    }
    grid.className = "grid";

    grid.innerHTML = filtered
      .map((ch) => {
        const trackStr = ch.playlist_size ? `${ch.track_index} / ${ch.playlist_size}` : "—";
        const pct = Math.max(0, Math.min(100, Number(ch.progress || 0)));
        const speedStr = ch.speed_bps ? fmtBytes(ch.speed_bps) + "/s" : "—";
        const sizeStr = ch.file_size ? `${fmtBytes(ch.bytes_sent)} / ${fmtBytes(ch.file_size)}` : "—";
        const clientStr = ch.client_index != null ? `#${ch.client_index}` : "—";
        const initial = String(ch.channel_name || "C").trim().charAt(0).toUpperCase() || "C";
        const { lanUrl } = getChannelUrls(ch);
        const cidKey = String(ch.cid);
        const cidAttr = esc(ch.cid);
        const isShareOpen = cardShareOpen.get(cidKey) !== false;
        const logoUrl = ch.logo_url || "";
        const fallbackLogo = "/assets/channel_fallback.png";
        const logoImg =
          logoUrl && chLogoCache.get(cidKey) !== "missing"
            ? `<img src="${esc(logoUrl)}" alt="" onload="chLogoCache.set('${cidAttr}','ok')" onerror="chLogoCache.set('${cidAttr}','missing');this.onerror=function(){this.remove()};this.src='${fallbackLogo}'" />`
            : `<img src="${fallbackLogo}" alt="" onerror="this.onerror=null;this.remove()" />`;
        const isScheduled = ch.state === "scheduled" || Boolean(ch.schedule_active);
        const isSchedulePaused = Boolean(ch.schedule_paused);
        const isSleeping = Boolean(ch.paused_idle) || ch.state === "sleeping";
        const nextSchedStart = getNextScheduleStart(ch.schedule);
        const endInfo = ch.state === "scheduled"
          ? { full: nextSchedStart ? `Starts ${nextSchedStart}` : "Scheduled", short: nextSchedStart || "Scheduled" }
          : fmtEndsText(ch, ch.state === "paused", ch.state !== "idle", isSleeping);
        const endPos = endInfo.pos || (isScheduled ? (nextSchedStart ? `Starts ${nextSchedStart}` : "Scheduled") : "—");
        const endEta = endInfo.ends || (isScheduled ? (isSleeping ? "Sleeping" : "Off-hours") : "—");
        const metaPosHtml = endPos !== "—" ? `<span>${TgUI.icon("stopwatch")} ${esc(endPos)}</span>` : `<span>${TgUI.icon("stopwatch")} —</span>`;
        const metaEtaHtml = endEta !== "—" ? `<span>${TgUI.icon("flag-checkered")} ${esc(endEta)}</span>` : `<span>${TgUI.icon("flag-checkered")} —</span>`;
        const badgeLabel = isSchedulePaused
          ? "schedule paused"
          : (ch.schedule_active && isSleeping
            ? "schedule • sleeping"
            : (isScheduled && isSleeping
              ? "scheduled • sleeping"
              : (ch.schedule_active ? "schedule" : (isScheduled ? "scheduled" : (isSleeping ? "sleeping" : ch.state)))));
        const badgeIcon = isSchedulePaused ? "circle-pause" : isScheduled ? "clock" : isSleeping ? "moon" : ch.state === "live" ? "circle-play" : ch.state === "paused" ? "circle-pause" : ch.state === "buffering" ? "spinner" : "circle";
        const badgeClass = isSchedulePaused
          ? "scheduled-paused"
          : (ch.schedule_active && isSleeping
            ? "schedule-sleeping"
            : (isScheduled && isSleeping
              ? "scheduled-sleeping"
              : (ch.schedule_active
                ? "schedule"
                : (isScheduled ? "scheduled" : ch.state))));
        const cardState = badgeClass;
        const isWatching = activePlayerCid != null && String(activePlayerCid) === cidKey;

        return `
          <article class="card${isWatching ? " is-watching" : ""}" data-state="${esc(cardState)}">
            <div class="card-top">
              <div class="ch-ident">
                <div class="ch-avatar">${esc(initial)}${logoImg}</div>
                <div class="ch-meta">
                  <div class="ch-name" title="${esc(ch.channel_name)}">${esc(ch.channel_name)}</div>
                  <div class="ch-id">${cidAttr} &bull; Worker ${esc(clientStr)}</div>
                </div>
              </div>
              <span class="badge ${esc(badgeClass)}" title="${!isSchedulePaused && isScheduled && isSleeping ? "Scheduled off-hours; channel is sleeping until a viewer connects" : esc(badgeLabel)}"><span class="dot"></span>${TgUI.icon(badgeIcon)} ${esc(badgeLabel)}</span>
            </div>

            <div class="now-playing">
              <div class="np-top">
                <span class="np-label">Now Playing</span>
                <span class="np-track">Track ${esc(trackStr)}</span>
              </div>
              <div class="np-file" title="${esc(ch.file_name)}">${esc(ch.file_name)}</div>
            </div>

            <div class="progress-wrap">
              <div class="progress-track"><div class="progress-fill" style="width:${pct}%"></div></div>
              <div class="meta-row">
                <span>${esc(sizeStr)} (${pct.toFixed(1)}%)</span>
                <span>${TgUI.icon("bolt")} ${esc(speedStr)}</span>
              </div>
              <div class="meta-row">
                ${metaPosHtml}
                ${metaEtaHtml}
              </div>
            </div>

            <div class="actions">
              <button type="button" class="btn-primary actions-wide" ${ch.hls_ready ? "" : "disabled"} onclick="playStream('${cidAttr}')">${TgUI.icon(isWatching ? "tv" : "play")} ${isWatching ? "Watching Now" : "Watch Live"}</button>
            </div>

            <details class="card-share-details" ${isShareOpen ? "open" : ""} ontoggle="setCardShareOpen('${cidAttr}', this.open)">
              <summary class="card-share-summary">Stream links &amp; sharing</summary>
              <div class="card-share-content">
                <div class="url-box">
                  <input class="url-input" type="text" readonly value="${esc(lanUrl)}" onclick="TgUI.selectAllInput(this)" aria-label="Stream URL" />
                  <button type="button" class="btn-sm" onclick="copyUrl('${cidAttr}', true, this)">${TgUI.icon("wifi")} Copy LAN</button>
                </div>
                <div class="actions card-share-actions">
                  <a class="btn" href="${esc(prismPlayUrl("stream", lanUrl))}">${TgUI.icon("play")} ${esc(prismPlayStreamButtonLabel)}</a>
                  <button type="button" onclick="copyUrl('${cidAttr}', false, this)">${TgUI.icon("copy", "regular")} Copy URL</button>
                  <a class="btn" href="${esc(ch.hls_url)}" target="_blank">${TgUI.icon("file-lines")} Open .m3u8</a>
                </div>
              </div>
            </details>
          </article>
        `;
      })
      .join("");
    renderEpgGuide(filtered);
  }

  function renderEpgGuide(channelsToShow = lastChannels) {
    const section = document.getElementById("hub-epg");
    const navLink = document.getElementById("nav-epg-link");
    const guide = document.getElementById("epg-guide");
    const hasAnyChannels = lastChannels.length > 0;
    if (section) section.hidden = !hasAnyChannels;
    if (navLink) navLink.hidden = !hasAnyChannels;
    if (!guide || !hasAnyChannels) return;
    if (!channelsToShow.length) {
      guide.innerHTML = '<div class="empty">No channels match your current filter.</div>';
      return;
    }

    const fallbackLogo = "/assets/channel_fallback.png";
    guide.innerHTML = channelsToShow.map((ch) => {
      const cidKey = String(ch.cid);
      const cidAttr = esc(ch.cid);
      const initial = String(ch.channel_name || "C").trim().charAt(0).toUpperCase() || "C";
      const logoUrl = ch.logo_url || "";
      const logoImg =
        logoUrl && chLogoCache.get(cidKey) !== "missing"
          ? `<img src="${esc(logoUrl)}" alt="" onload="chLogoCache.set('${cidAttr}','ok')" onerror="chLogoCache.set('${cidAttr}','missing');this.onerror=function(){this.remove()};this.src='${fallbackLogo}'" />`
          : `<img src="${fallbackLogo}" alt="" onerror="this.onerror=null;this.remove()" />`;

      const pct = Math.max(0, Math.min(100, Number(ch.progress || 0)));
      const endInfo = fmtEndsText(ch, ch.state === "paused", ch.state !== "idle", Boolean(ch.paused_idle) || ch.state === "sleeping");
      const isWatching = activePlayerCid != null && String(activePlayerCid) === cidKey;
      const upcoming = Array.isArray(ch.upcoming) ? ch.upcoming.slice(0, 4) : [];

      const upSlots = upcoming.length
        ? upcoming.map((u, idx) => {
            const eta = u.est_start_ts
              ? new Date(Number(u.est_start_ts) * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
              : (idx === 0 ? "Next" : `+${idx + 1}`);
            const dur = u.duration_sec ? fmtDuration(u.duration_sec) : "";
            const title = u.file_name || `Msg ${u.msg_id}`;
            return `
              <div class="epg-slot epg-slot--upcoming">
                <div class="epg-slot-top">
                  <span class="epg-slot-eta">${esc(eta)}</span>
                  ${dur ? `<span class="epg-slot-dur">${esc(dur)}</span>` : ""}
                </div>
                <div class="epg-slot-title" title="${esc(title)}">${esc(title)}</div>
              </div>
            `;
          }).join("")
        : '<div class="epg-slot epg-slot--empty"><span>No upcoming tracks queued</span></div>';

      return `
        <article class="epg-row${isWatching ? " is-watching" : ""}">
          <div class="epg-channel-col">
            <div class="ch-avatar">${esc(initial)}${logoImg}</div>
            <div class="epg-channel-meta">
              <div class="epg-channel-name" title="${esc(ch.channel_name)}">${esc(ch.channel_name)}</div>
              <button type="button" class="btn-sm btn-primary epg-watch-btn" ${ch.hls_ready ? "" : "disabled"} onclick="playStream('${cidAttr}')">
                ${TgUI.icon(isWatching ? "tv" : "play")} ${isWatching ? "Watching" : "Watch"}
              </button>
            </div>
          </div>
          <div class="epg-slots">
            <button type="button" class="epg-slot epg-slot--now" ${ch.hls_ready ? "" : "disabled"} onclick="playStream('${cidAttr}')" title="Click to watch live">
              <div class="epg-slot-top">
                <span class="epg-now-pill">${esc(ch.state || "live")}</span>
                <span class="epg-slot-dur">${esc(endInfo.ends)}</span>
              </div>
              <div class="epg-slot-title" title="${esc(ch.file_name || "")}">${esc(ch.file_name || "Idle")}</div>
              <div class="epg-progress-track"><div class="epg-progress-fill" style="width:${pct}%"></div></div>
            </button>
            ${upSlots}
          </div>
        </article>
      `;
    }).join("");
  }

  function render(data, force = false) {
    lastChannels = data.channels || [];
    networkBase = data.network_base || "";

    const banner = document.getElementById("lan-banner");
    const lanInput = document.getElementById("lan-home-input");
    const shareBase = networkBase || location.origin;
    if (!lanDisclosureInitialized) {
      banner.open = true;
      lanDisclosureInitialized = true;
    }
    if (shareBase) {
      const lanUrl = shareBase + "/";
      if (document.activeElement !== lanInput) {
        lanInput.value = lanUrl;
      }
      banner.classList.add("active");
    } else {
      banner.classList.remove("active");
    }

    document.getElementById("stat-channels").textContent = lastChannels.length;
    document.getElementById("stat-workers").textContent = data.workers;
    document.getElementById("stat-load").textContent = data.total_load;
    syncCategoryFilter();
    updateActivePlayerEnds();

    const grid = document.getElementById("grid");
    const active = document.activeElement;
    if (!force && active && grid.contains(active) && active.tagName === "INPUT") {
      return;
    }
    renderGrid();
    if (!activePlayerCid) {
      try {
        const reqCid = new URLSearchParams(window.location.search).get("play");
        if (reqCid) {
          const match = lastChannels.find((c) => String(c.cid) === String(reqCid) && c.hls_ready);
          if (match) playStream(match.cid);
        }
      } catch (_) {}
    }
  }

  document.addEventListener("keydown", (e) => {
    const tag = e.target && e.target.tagName ? e.target.tagName.toLowerCase() : "";
    if (tag === "input" || tag === "textarea" || tag === "select" || (e.target && e.target.isContentEditable)) {
      if (e.key === "Escape" && e.target) e.target.blur();
      return;
    }
    if (e.key === "/" && !e.ctrlKey && !e.metaKey && !e.altKey) {
      e.preventDefault();
      const s = document.getElementById("search-input");
      if (s) s.focus();
      return;
    }
    const copyModal = document.getElementById("copy-modal");
    if (e.key === "Escape") {
      if (copyModal && copyModal.classList.contains("open")) {
        closeCopyModal();
      } else if (activePlayerCid !== null) {
        closePlayer();
      }
      return;
    }
    if (activePlayerCid === null) return;
    const video = document.getElementById("video");
    if (!video) return;
    if (e.key === " " || e.key.toLowerCase() === "k") {
      e.preventDefault();
      if (video.paused) video.play().catch(() => {});
      else video.pause();
    } else if (e.key.toLowerCase() === "m") {
      video.muted = !video.muted;
    } else if (e.key.toLowerCase() === "f") {
      if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
      else if (video.requestFullscreen) video.requestFullscreen().catch(() => {});
    }
  });

  async function fetchStreams(force = false) {
    try {
      const res = await fetch("/api/v1/streams", { cache: "no-store" });
      if (res.ok) render(await res.json(), force);
    } catch (_) {}
  }

  fetchStreams(true);
  setInterval(() => fetchStreams(false), 3000);

  if ("serviceWorker" in navigator) {
    window.addEventListener("load", () => {
      navigator.serviceWorker
        .register("/sw.js")
        .then((reg) => console.log("[SW] Registered:", reg.scope))
        .catch((err) => console.warn("[SW] Registration failed:", err));
    });
    let refreshing = false;
    navigator.serviceWorker.addEventListener("controllerchange", () => {
      if (refreshing) return;
      refreshing = true;
      window.location.reload();
    });
  }

  Object.assign(window, {
    openCopyModal,
    closeCopyModal,
    copyLanHome,
    copyUrl,
    copyActivePlayerUrl,
    copyM3uPlaylist,
    copyXmltvEpg,
    openPrismPlaylist,
    changeAudioTrack,
    snapToLive,
    togglePiP,
    playStream,
    closePlayer,
    setFilter,
    setCategoryFilter,
    setCardShareOpen,
    applyFilter,
    fetchStreams,
    chLogoCache,
  });
})();
