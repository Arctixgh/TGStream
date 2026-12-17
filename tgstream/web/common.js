(() => {
  const esc = (s) =>
    String(s ?? "").replace(/[&<>"']/g, (c) => ({
      "&": "&amp;",
      "<": "&lt;",
      ">": "&gt;",
      '"': "&quot;",
      "'": "&#39;",
    }[c]));

  function fmtBytes(b) {
    if (!b) return "0 B";
    const u = ["B", "KB", "MB", "GB", "TB"];
    let i = 0;
    while (b >= 1024 && i < u.length - 1) {
      b /= 1024;
      i++;
    }
    return b.toFixed(1) + " " + u[i];
  }

  function fmtDuration(sec) {
    const s = Math.max(0, Math.floor(Number(sec || 0)));
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const r = s % 60;
    const pad = (n) => String(n).padStart(2, "0");
    return h > 0 ? `${pad(h)}:${pad(m)}:${pad(r)}` : `${pad(m)}:${pad(r)}`;
  }

  function fmtEndsText(pb, isPaused, isRunning) {
    const info = pb || {};
    const dur = Number(info.duration_sec || 0);
    const elapsed = Number(info.elapsed_sec || 0);
    const rem = info.remaining_sec;
    const endsTs = info.ends_at_ts;
    if (!isRunning) return { pos: "—", ends: "—", full: "—" };

    const pos = dur > 0 ? `${fmtDuration(elapsed)} / ${fmtDuration(dur)}` : `${fmtDuration(elapsed)} played`;
    let ends = "Calculating…";
    if (isPaused) {
      const remTxt = rem != null ? `${fmtDuration(rem)} left` : "—";
      ends = `⏸ Paused (${remTxt})`;
    } else if (rem != null && endsTs) {
      const clock = new Date(endsTs * 1000).toLocaleTimeString([], {
        hour: "2-digit",
        minute: "2-digit",
      });
      ends = `${fmtDuration(rem)} left (${clock})`;
    }
    return { pos, ends, full: `${pos} • ${ends}` };
  }

  function applyTheme(t, btnId = "theme-btn") {
    const mode = t === "light" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", mode);
    try {
      localStorage.setItem("tgstream_theme", mode);
    } catch (_) {}
    const btn = document.getElementById(btnId);
    if (btn) btn.textContent = mode === "light" ? "🌙" : "☀️";
  }

  function initTheme(btnId = "theme-btn") {
    let saved = document.documentElement.getAttribute("data-theme") || "dark";
    try {
      const s = localStorage.getItem("tgstream_theme");
      if (s === "light" || s === "dark") saved = s;
    } catch (_) {}
    applyTheme(saved, btnId);
  }

  function toggleTheme(btnId = "theme-btn") {
    const cur = document.documentElement.getAttribute("data-theme") || "dark";
    applyTheme(cur === "dark" ? "light" : "dark", btnId);
  }

  let toastTimer = null;
  function showToast(msg, ms = 2200) {
    const t = document.getElementById("toast");
    if (!t) return;
    t.textContent = msg;
    t.classList.add("show");
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => t.classList.remove("show"), ms);
  }

  function selectAllInput(el) {
    if (!el) return;
    el.focus();
    el.select();
    try {
      el.setSelectionRange(0, el.value.length);
    } catch (_) {}
  }

  function legacyExecCopy(text) {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.top = "0";
    ta.style.left = "-9999px";
    ta.style.opacity = "0";
    ta.style.fontSize = "16px";
    document.body.appendChild(ta);
    const sel = document.getSelection();
    const prevRange = sel && sel.rangeCount > 0 ? sel.getRangeAt(0) : null;
    ta.focus();
    ta.select();
    try {
      ta.setSelectionRange(0, text.length);
    } catch (_) {}
    let ok = false;
    try {
      ok = document.execCommand("copy");
    } catch (_) {
      ok = false;
    }
    document.body.removeChild(ta);
    if (prevRange && sel) {
      sel.removeAllRanges();
      sel.addRange(prevRange);
    }
    return ok;
  }

  function flashCopied(btn) {
    if (!btn) return;
    const orig = btn.dataset.orig || btn.innerHTML;
    btn.dataset.orig = orig;
    btn.classList.add("btn-success");
    btn.innerHTML = "✅ Copied";
    clearTimeout(btn._copyTimer);
    btn._copyTimer = setTimeout(() => {
      btn.classList.remove("btn-success");
      btn.innerHTML = orig;
    }, 1400);
  }

  function copyText(text, opts = {}) {
    if (!text || text === "—") return;
    const { btn = null, label = text, onFallback = null } =
      typeof opts === "string" ? { label: opts } : opts;

    const succeed = () => {
      flashCopied(btn);
      showToast("✅ Copied: " + label);
    };
    const fail = () => {
      if (typeof onFallback === "function") {
        onFallback(text);
      } else {
        window.prompt("Copy " + label + ":", text);
      }
    };

    if (window.isSecureContext && navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(succeed).catch(() => {
        if (legacyExecCopy(text)) succeed();
        else fail();
      });
      return;
    }
    if (legacyExecCopy(text)) succeed();
    else fail();
  }

  window.TgUI = {
    esc,
    fmtBytes,
    fmtDuration,
    fmtEndsText,
    applyTheme,
    initTheme,
    toggleTheme,
    showToast,
    selectAllInput,
    legacyExecCopy,
    flashCopied,
    copyText,
  };
})();
