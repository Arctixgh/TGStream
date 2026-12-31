    function setConfiguredChannelPickerOpen(open) {
      const picker = document.getElementById("configured-channel-picker");
      const trigger = document.getElementById("configured-channel-trigger");
      const menu = document.getElementById("configured-channel-menu");
      if (!picker || !trigger || !menu) return;
      picker.classList.toggle("is-open", open);
      picker.closest(".configured-channel-panel")?.classList.toggle("is-picker-open", open);
      picker.classList.remove("opens-up");
      if (open && window.innerWidth <= 600) {
        const topbarBottom = (document.querySelector(".topbar")?.getBoundingClientRect().bottom ?? 0) + 8;
        const navTop = document.querySelector(".nav-strip")?.getBoundingClientRect().top ?? window.innerHeight;
        const rect = trigger.getBoundingClientRect();
        const desiredHeight = Math.min(window.innerHeight * 0.45, 320);
        const top = Math.max(topbarBottom, Math.min(rect.bottom + 8, navTop - desiredHeight - 12));
        const maxH = Math.max(140, Math.floor(navTop - top - 12));
        picker.classList.remove("opens-up");
        menu.style.position = "fixed";
        menu.style.left = "12px";
        menu.style.right = "12px";
        menu.style.top = `${Math.round(top)}px`;
        menu.style.bottom = "auto";
        menu.style.width = "auto";
        menu.style.setProperty("--configured-channel-menu-max-height", `${maxH}px`);
        menu.style.maxHeight = `${maxH}px`;
        trigger.setAttribute("aria-expanded", "true");
        menu.hidden = false;
        return;
      } else {
        menu.style.removeProperty("--configured-channel-menu-max-height");
        menu.style.position = "";
        menu.style.left = "";
        menu.style.right = "";
        menu.style.top = "";
        menu.style.bottom = "";
        menu.style.width = "";
        menu.style.maxHeight = "";
      }
      trigger.setAttribute("aria-expanded", String(open));
      menu.hidden = !open;
    }

    function toggleConfiguredChannelPicker() {
      const menu = document.getElementById("configured-channel-menu");
      setConfiguredChannelPickerOpen(Boolean(menu && menu.hidden));
    }

    function handleConfiguredChannelPickerKeydown(event) {
      if (event.key !== "Escape") return;
      event.preventDefault();
      setConfiguredChannelPickerOpen(false);
      document.getElementById("configured-channel-trigger")?.focus();
    }

    document.addEventListener("click", event => {
      const picker = document.getElementById("configured-channel-picker");
      if (picker && !picker.contains(event.target)) setConfiguredChannelPickerOpen(false);
    });

    function filterConfiguredChannels() {
      const input = document.getElementById("configured-channel-filter");
      const list = document.getElementById("configured-channel-list");
      if (!input || !list) return;
      const query = input.value.trim().toLowerCase();
      for (const row of list.querySelectorAll(".configured-channel-row")) {
        row.hidden = Boolean(query && !(row.dataset.searchText || "").includes(query));
      }
    }

    function renderConfiguredChannels(overview) {
      const list = document.getElementById("configured-channel-list");
      const count = document.getElementById("configured-channel-count");
      if (!list || !count) return;

      const configured = Array.isArray(overview.configured_channels)
        ? [...new Set(overview.configured_channels.map(Number).filter(Number.isSafeInteger))]
        : [];
      const registered = new Set((overview.channels || []).map(ch => Number(ch.cid)));
      const channelNames = overview.channels_dict || {};

      count.textContent = `${registered.size} in player · ${configured.length} available`;

      if (!configured.length) {
        list.innerHTML = '<div class="configured-channel-empty ch-sub">No channel IDs found in .env CHANNELSLIST.</div>';
        return;
      }

      list.innerHTML = configured.map(cid => {
        const isRegistered = registered.has(cid);
        const cidStr = String(cid);
        const name = channelNames[cidStr] || (overview.channels || []).find(c => String(c.cid) === cidStr)?.channel_name || cidStr;
        const statusLabel = isRegistered ? "In player" : "Available";
        const actionLabel = isRegistered
          ? `Remove channel ${cidStr} from player`
          : `Add and start channel ${cidStr} to player`;
        const statusIcon = TgUI.icon(isRegistered ? "circle-check" : "circle-plus");
        const actionIcon = isRegistered
          ? TgUI.icon("trash")
          : `${TgUI.icon("plus")} ${TgUI.icon("play")}`;

        return `
          <div class="configured-channel-row" data-search-text="${esc(name).toLowerCase()} ${esc(cidStr)}">
            <div class="ch-row-info">
              <span class="ch-row-name" title="${esc(name)}">${esc(name)}</span>
              <span class="ch-row-id">${esc(cidStr)}</span>
            </div>
            <div class="ch-row-status">
              <span class="badge ${isRegistered ? "in-player" : "idle"}" role="img" aria-label="${statusLabel}" title="${statusLabel}">${statusIcon}</span>
            </div>
            <div class="ch-row-actions">
              <button type="button" class="btn-sm configured-channel-action ${isRegistered ? "btn-danger" : "btn-success"}" aria-label="${esc(actionLabel)}" title="${esc(actionLabel)}" onclick="toggleConfiguredChannel(${cid}, ${isRegistered}, this)">
                ${actionIcon}
              </button>
            </div>
          </div>
        `;
      }).join("");
      filterConfiguredChannels();
    }

    async function toggleConfiguredChannel(cid, isRegistered, btn) {
      if (isRegistered && !confirm(`Remove channel ${cid} from the player? This stops its stream.`)) return;
      try {
        await withBtnLoading(btn, async () => {
          const res = isRegistered
            ? await api(`/api/v1/admin/channel/${cid}`, { method: "DELETE" })
            : await api("/api/v1/admin/channels/add", {
                method: "POST",
                body: JSON.stringify({ cid, start_now: true })
              });
          overviewData = res.overview;
          renderOverview();
          showToast(isRegistered ? `🗑 Removed channel ${cid} from player` : `✅ Added and started channel ${cid}`);
        });
      } catch (e) {
        showToast("❌ " + e.message);
      }
    }
