(() => {
  function iconMarkup(name, style = "solid") {
    return `<i class="fa-${style} fa-${name}" aria-hidden="true"></i>`;
  }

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

  function fmtEndsText(pb, isPaused, isRunning, isSleeping) {
    const info = pb || {};
    const dur = Number(info.duration_sec || 0);
    const elapsed = Number(info.elapsed_sec || 0);
    const rem = info.remaining_sec;
    const endsTs = info.ends_at_ts;
    if (!isRunning) return { pos: "—", ends: "—", full: "—" };

    const pos = dur > 0 ? `${fmtDuration(elapsed)} / ${fmtDuration(dur)}` : `${fmtDuration(elapsed)} played`;
    let ends = "Calculating…";
    if (isSleeping && !isPaused) {
      const remTxt = rem != null ? `${fmtDuration(rem)} left` : "wakes on play";
      ends = `Sleeping (${remTxt})`;
    } else if (isPaused) {
      const remTxt = rem != null ? `${fmtDuration(rem)} left` : "—";
      ends = `Paused (${remTxt})`;
    } else if (rem != null && endsTs) {
      const clock = new Date(endsTs * 1000).toLocaleTimeString([], {
        hour: "2-digit",
        minute: "2-digit",
      });
      ends = `${fmtDuration(rem)} left (${clock})`;
    }
    return { pos, ends, full: `${pos} • ${ends}` };
  }

  // Exact 55 themes: [id, name, group("dark_amoled"|"deep_dark"|"light"), isDark,
  //   bg, bg2, surface, elevated, container, subtle,
  //   accent, accent2, accentSoft, onAccent, border, borderSubtle, scrim,
  //   text, secondary, muted, success, successBg, warning, warningBg, danger, dangerBg]
  const THEME_SPECS = [
    // ── 1. Dark / AMOLED (18 Themes) ──────────────────────────────────
    ["classic_dark", "Classic Dark", "dark_amoled", true, "#121212", "#161616", "#1C1C1E", "#242426", "#2C2C2E", "#19191B", "#3B82F6", "#60A5FA", "#1A2B4C", "#FFFFFF", "#323236", "#26262A", "#BF000000", "#F3F4F6", "#A1A1AA", "#71717A", "#22C55E", "#122B1D", "#F59E0B", "#2F230E", "#EF4444", "#331618"],
    ["tgstream_brand", "TGStream Brand", "dark_amoled", true, "#10141B", "#161C26", "#1B222D", "#252E3A", "#303A48", "#1F2732", "#FFAC02", "#00BBF4", "#3D2D0A", "#1A1002", "#3B4654", "#2A333F", "#C2090F16", "#F7F7F8", "#B5B8C2", "#7D8291", "#34D399", "#102C22", "#FFD166", "#3A2D12", "#F87171", "#38161A"],
    ["graphite_amber", "Graphite Amber", "dark_amoled", true, "#0E0F12", "#14161A", "#191B20", "#23262D", "#2B2F38", "#1E2127", "#F59E0B", "#FBBF24", "#3A290B", "#1A1002", "#3E424D", "#2B2E36", "#C2050608", "#F7F7F8", "#B5B8C2", "#7D8291", "#34D399", "#102C22", "#FCD34D", "#382C0C", "#F87171", "#38161A"],
    ["amoled_midnight", "AMOLED Midnight", "dark_amoled", true, "#000000", "#050812", "#0A0F1D", "#111A30", "#182442", "#0D1426", "#3B82F6", "#60A5FA", "#10244D", "#FFFFFF", "#253A68", "#162442", "#CC000000", "#F5F8FF", "#9DB2D8", "#677CA6", "#34D399", "#0B2920", "#FBBF24", "#30240A", "#F87171", "#331419"],
    ["obsidian_emerald", "Obsidian Emerald", "dark_amoled", true, "#030B08", "#06130E", "#0A1B14", "#11291F", "#17362A", "#0D2119", "#10B981", "#34D399", "#0A3828", "#021A11", "#21523E", "#15382A", "#C7010604", "#ECFDF5", "#97C6B3", "#60937F", "#4ADE80", "#0D3321", "#FBBF24", "#32270C", "#FB7185", "#36141D"],
    ["royal_violet", "Royal Violet", "dark_amoled", true, "#090514", "#100A21", "#17102E", "#221842", "#2C2054", "#1C1438", "#9333EA", "#C084FC", "#2F1854", "#FFFFFF", "#48367D", "#2F2357", "#C704020A", "#F7F2FF", "#BBAAD9", "#8372A8", "#34D399", "#102C24", "#FBBF24", "#34260D", "#FB7185", "#3A1523"],
    ["slate_ocean", "Slate Ocean", "dark_amoled", true, "#060E17", "#0B1624", "#102033", "#172D47", "#1E3959", "#13263C", "#0EA5E9", "#38BDF8", "#0E324D", "#031521", "#2D5178", "#1D3857", "#C702070D", "#F0F9FF", "#9CBCD4", "#6688A6", "#2DD4BF", "#0C3030", "#FBBF24", "#33270D", "#FB7185", "#361620"],
    ["tiffany_noir", "Tiffany Noir", "dark_amoled", true, "#020708", "#061012", "#0B181A", "#122528", "#183135", "#0E1E21", "#0ABAB5", "#5EEAD4", "#0A393A", "#021A1A", "#224E54", "#153438", "#CC010405", "#F0FDFA", "#98C4C5", "#5F8D8F", "#34D399", "#0A2E25", "#FBBF24", "#31260C", "#FB7185", "#35141E"],
    ["carbon_crimson", "Carbon Crimson", "dark_amoled", true, "#0C090B", "#130E11", "#1B1418", "#271D22", "#33262C", "#21181D", "#DC2626", "#FB7185", "#47161B", "#FFFFFF", "#523942", "#38262D", "#C7070405", "#FFF5F6", "#CBB1B7", "#91747B", "#34D399", "#112C22", "#FBBF24", "#36280D", "#FF5C72", "#45141C"],
    ["phantom_blue", "Phantom Blue", "dark_amoled", true, "#040712", "#090F24", "#0F1836", "#16234D", "#1F2F63", "#121D40", "#6366F1", "#818CF8", "#1E2461", "#FFFFFF", "#30478A", "#1E2E5E", "#CC02030A", "#EEF2FF", "#A5B4E0", "#6E7EB3", "#34D399", "#0C2A24", "#FBBF24", "#32260D", "#FB7185", "#371622"],
    ["onyx_copper", "Onyx Copper", "dark_amoled", true, "#0A0807", "#120E0C", "#1A1411", "#261E19", "#332821", "#201915", "#D97745", "#F0A574", "#422415", "#1C0C04", "#523F33", "#382B23", "#CC050403", "#FFF8F3", "#CCBAAD", "#947F71", "#34D399", "#112C22", "#FBBF24", "#36280D", "#F87171", "#3A1718"],
    ["midnight_plum", "Midnight Plum", "dark_amoled", true, "#0D0610", "#150B1A", "#1E1026", "#2B1836", "#382047", "#24142E", "#D946EF", "#F0ABFC", "#441952", "#1E0424", "#5A376E", "#3E244D", "#C7070309", "#FDF4FF", "#CCAED6", "#92729E", "#34D399", "#102C23", "#FBBF24", "#36270D", "#FB7185", "#3C1524"],
    ["high_contrast", "High Contrast", "dark_amoled", true, "#000000", "#000000", "#0A0A0A", "#1A1A1A", "#262626", "#0F0F0F", "#1A73E8", "#4A90F0", "#0E294D", "#FFFFFF", "#8A8A8A", "#5A5A5A", "#D9000000", "#FFFFFF", "#E5E5E5", "#B0B0B0", "#5FCB8A", "#0F2E1C", "#E5B454", "#33260E", "#FF6B6B", "#381414"],
    ["amber_terminal", "Amber Terminal", "dark_amoled", true, "#0D0A05", "#090703", "#141008", "#1E170B", "#2B2110", "#0F0C06", "#CC7A00", "#E08E10", "#3B2404", "#140C00", "#3A2C16", "#221A0C", "#CC060402", "#FFC24D", "#D9A33A", "#997126", "#5FCB8A", "#122B1B", "#E5B454", "#36280E", "#FF6B6B", "#3B1616"],
    ["synthwave", "Synthwave", "dark_amoled", true, "#1B0B33", "#140826", "#210E3D", "#2B134D", "#371A61", "#180A2E", "#E03CAE", "#EC5BC0", "#4A133C", "#FFFFFF", "#47237A", "#2B134D", "#C70C0418", "#F4EEFF", "#D8C7F7", "#A28CC7", "#50FA7B", "#143B24", "#F1FA8C", "#3B3D1C", "#FF5555", "#42141E"],
    ["solarized_dark", "Solarized (dark)", "dark_amoled", true, "#002B36", "#00252E", "#073642", "#0A3F4C", "#0E4B5A", "#00252E", "#268BD2", "#3A99DA", "#0B3C5D", "#FFFFFF", "#0E4B5A", "#00212B", "#C700181F", "#EEE8D5", "#93A1A1", "#768D92", "#859900", "#1F3614", "#B58900", "#382F0B", "#DC322F", "#3D161A"],
    ["ocean_deep", "Ocean", "dark_amoled", true, "#062B36", "#04222B", "#093644", "#0E4354", "#145266", "#052630", "#0F9F94", "#14B8A6", "#093D3B", "#FFFFFF", "#186178", "#0B3A49", "#C702171E", "#E8F6F8", "#BCE0E6", "#7FAAB3", "#5FCB8A", "#0E3625", "#E5B454", "#382D12", "#FF6B6B", "#3D181C"],
    ["forest_pine", "Forest", "dark_amoled", true, "#0E2318", "#0A1B12", "#132D1F", "#193A28", "#214A34", "#0C1F15", "#1E9E50", "#2BB463", "#113D23", "#FFFFFF", "#28593F", "#153323", "#C706120B", "#EAF5EE", "#C2DEC9", "#85A890", "#5FCB8A", "#123823", "#E5B454", "#382D12", "#FF6B6B", "#3D181A"],

    // ── 2. Deep / Soft Dark (22 Themes) ───────────────────────────────
    ["fresh_canopy", "Fresh Canopy", "deep_dark", true, "#0C1A13", "#11241B", "#162E22", "#1E3D2E", "#264C3A", "#1A3527", "#4ADE80", "#86EFAC", "#19452B", "#062111", "#346950", "#244A38", "#BD060F0A", "#F0FDF4", "#A7D1B8", "#719E84", "#4ADE80", "#153D26", "#FACC15", "#3A3210", "#FB7185", "#3D1A23"],
    ["forest_moss", "Forest Moss", "deep_dark", true, "#141911", "#1B2217", "#222B1D", "#2D3826", "#384630", "#273121", "#84CC16", "#BEF264", "#304215", "#152104", "#4E6144", "#374530", "#BD0A0D08", "#F4F7F0", "#B7C4AE", "#839179", "#4ADE80", "#1A3822", "#EAB308", "#3D3310", "#F87171", "#3F1C1C"],
    ["mocha_roast", "Mocha Roast", "deep_dark", true, "#18110E", "#211814", "#2A1F1A", "#382A23", "#45352C", "#31241E", "#D4A373", "#E9C8A6", "#4A3422", "#211409", "#634C40", "#47362D", "#BD0D0907", "#FAF3EE", "#CEB8AC", "#998175", "#52C48A", "#193627", "#F3B749", "#423114", "#F07167", "#451D1B"],
    ["sandstone", "Sandstone", "deep_dark", true, "#1C1915", "#25211C", "#2F2A23", "#3D362D", "#4A4238", "#352F28", "#E09F3E", "#F2C57C", "#4D3919", "#211605", "#695E4F", "#4D443A", "#BD0F0D0B", "#FAF7F2", "#CDC4B8", "#998F82", "#4ADE80", "#1B3826", "#FCD34D", "#443612", "#E76F51", "#472119"],
    ["slate_graphite", "Slate Graphite", "deep_dark", true, "#14181F", "#1B2029", "#222834", "#2C3443", "#364052", "#272E3B", "#94A3B8", "#CBD5E1", "#323C4D", "#0F172A", "#4E5B73", "#384254", "#BD0A0C10", "#F1F5F9", "#B3C0D1", "#7D8DA3", "#34D399", "#15362C", "#FBBF24", "#3D3014", "#F87171", "#401C20"],
    ["burgundy_velvet", "Burgundy Velvet", "deep_dark", true, "#190B11", "#231018", "#2E1520", "#3D1C2B", "#4C2436", "#351825", "#F43F5E", "#FDA4AF", "#541828", "#FFFFFF", "#703850", "#52273A", "#BD0D0508", "#FFF1F4", "#D9B2BE", "#A37886", "#34D399", "#153428", "#FBBF24", "#423012", "#FF6B81", "#521825"],
    ["arctic_dusk", "Arctic Dusk", "deep_dark", true, "#101926", "#162233", "#1D2C40", "#263952", "#304766", "#213248", "#7DD3FC", "#BAE6FD", "#1D4159", "#082032", "#45638A", "#314866", "#BD080D14", "#F0F9FF", "#AEC5DE", "#7893B0", "#34D399", "#12362D", "#FBBF24", "#3D3114", "#FB7185", "#401B26"],
    ["deep_teal", "Deep Teal", "deep_dark", true, "#0A1A1E", "#0F2429", "#153036", "#1C3F47", "#234E58", "#18373E", "#2DD4BF", "#5EEAD4", "#134745", "#042220", "#316C78", "#224E57", "#BD050E10", "#ECFEFF", "#A3CCD1", "#6B999E", "#4ADE80", "#123B2B", "#FBBF24", "#3B3012", "#FB7185", "#3E1924"],
    ["charcoal_violet", "Charcoal Violet", "deep_dark", true, "#17151F", "#1F1C29", "#272334", "#332E44", "#3E3852", "#2C283B", "#A78BFA", "#C4B5FD", "#3A305C", "#190E33", "#595175", "#403A57", "#BD0B0A10", "#F5F3FF", "#C0B8D4", "#8C82A3", "#34D399", "#16362B", "#FBBF24", "#3F3114", "#FB7185", "#431C28"],
    ["ember_glow", "Ember Glow", "deep_dark", true, "#1A0E0A", "#24140E", "#2E1A13", "#3D231A", "#4C2C21", "#351E16", "#FF6B35", "#FFA552", "#522514", "#240B03", "#704232", "#523024", "#BD0E0705", "#FFF5F0", "#D9B8AC", "#A68174", "#34D399", "#173527", "#FCD34D", "#473411", "#FB7185", "#4A1922"],
    ["nord", "Nord", "deep_dark", true, "#2E3440", "#272C36", "#333947", "#434C5E", "#4C566A", "#3B4252", "#88C0D0", "#9DCDDB", "#2F4652", "#1A232B", "#4C566A", "#262B35", "#BD1B1F26", "#ECEFF4", "#D8DEE9", "#94A0B8", "#A3BE8C", "#313D2F", "#EBCB8B", "#453E2E", "#FF6B6B", "#4A2B30"],
    ["dracula", "Dracula", "deep_dark", true, "#282A36", "#21222C", "#2B2E3B", "#343746", "#44475A", "#21222C", "#BD93F9", "#CBA8FA", "#3D3354", "#191226", "#44475A", "#191A21", "#BD14151C", "#F8F8F2", "#E4E4DE", "#A2A3B2", "#50FA7B", "#234232", "#F1FA8C", "#42452B", "#FF5555", "#47242A"],
    ["gruvbox_dark", "Gruvbox (dark)", "deep_dark", true, "#282828", "#1D2021", "#32302F", "#3C3836", "#504945", "#1D2021", "#FE8019", "#FE9540", "#4D2E17", "#1D1105", "#504945", "#1D2021", "#BD141414", "#EBDBB2", "#D5C4A1", "#A89984", "#B8BB26", "#383A18", "#FABD2F", "#473818", "#FB4934", "#47201C"],
    ["catppuccin_mocha", "Catppuccin (mocha)", "deep_dark", true, "#1E1E2E", "#181825", "#292C3C", "#313244", "#45475A", "#181825", "#CBA6F7", "#D6B9F9", "#3B3052", "#181124", "#45475A", "#11111B", "#BD0F0F18", "#CDD6F4", "#BAC2DE", "#9399B2", "#A6E3A1", "#243B2A", "#F9E2AF", "#403A2B", "#F38BA8", "#422330"],
    ["tokyo_night", "Tokyo Night", "deep_dark", true, "#1A1B26", "#16161E", "#1E2030", "#292E42", "#333952", "#16161E", "#7AA2F7", "#8FB2FA", "#233052", "#0E1629", "#3B4261", "#15161E", "#BD0D0D14", "#C0CAF5", "#A9B1D6", "#787C99", "#9ECE6A", "#263622", "#E0AF68", "#3B3020", "#F7768E", "#40202A"],
    ["rose_pine", "Rosé Pine", "deep_dark", true, "#191724", "#1F1D2E", "#1F1D2E", "#26233A", "#403D52", "#1F1D2E", "#C4A7E7", "#D3BCF0", "#382E4F", "#171224", "#403D52", "#26233A", "#BD0C0B12", "#E0DEF4", "#908CAA", "#6E6A86", "#9CCFD8", "#22363D", "#F6C177", "#403122", "#EB6F92", "#421F2D"],
    ["one_dark", "One Dark", "deep_dark", true, "#282C34", "#21252B", "#2C313A", "#353B45", "#3E4451", "#21252B", "#61AFEF", "#7CBDF2", "#253B4F", "#0E1B26", "#3E4451", "#181A1F", "#BD14161A", "#ABB2BF", "#9DA5B4", "#7F848E", "#98C379", "#2A3B28", "#E5C07B", "#423A28", "#E06C75", "#45252A"],
    ["everforest", "Everforest", "deep_dark", true, "#2D353B", "#272E33", "#323C41", "#3A454A", "#475258", "#272E33", "#A7C080", "#B8CE94", "#35422E", "#182112", "#475258", "#232A2E", "#BD171B1E", "#D3C6AA", "#9DA9A0", "#859289", "#A7C080", "#32402C", "#DBBC7F", "#453D2D", "#E67E80", "#472B2E"],
    ["kanagawa", "Kanagawa", "deep_dark", true, "#1F1F28", "#16161D", "#22222C", "#2A2A37", "#363646", "#16161D", "#7E9CD8", "#93ADE0", "#262E45", "#101524", "#363646", "#16161D", "#BD0F0F14", "#DCD7BA", "#C8C093", "#727169", "#98BB6C", "#283322", "#E6C384", "#3D3424", "#E82424", "#42181C"],
    ["aurora", "Aurora", "deep_dark", true, "#15122E", "#100D24", "#1A1636", "#221D45", "#2C2657", "#120F29", "#F0508C", "#F56EA0", "#4A1B38", "#FFFFFF", "#38306E", "#221D45", "#BD0A0817", "#F2EEFC", "#D0C6EB", "#968AB8", "#5FCB8A", "#16362A", "#E5B454", "#3D2E18", "#FF6B6B", "#451A24"],
    ["bordeaux", "Bordeaux", "deep_dark", true, "#2A0E17", "#200A11", "#34121D", "#421725", "#521D2E", "#240C14", "#C8784C", "#D88A5E", "#4D271C", "#1F0E06", "#632438", "#3B1421", "#BD15070C", "#F7ECEE", "#DCC4C9", "#A6868D", "#5FCB8A", "#1A3624", "#E5B454", "#422F16", "#FF6B6B", "#4A1A20"],
    ["espresso", "Espresso", "deep_dark", true, "#1E1712", "#17110D", "#261D17", "#31261E", "#3D3026", "#1A1410", "#B87A45", "#C88C58", "#422C1A", "#1C1006", "#4D3C30", "#2E231C", "#BD0F0B09", "#F5EFEA", "#D8CCC2", "#9E8F83", "#5FCB8A", "#173623", "#E5B454", "#3D2E14", "#FF6B6B", "#421B1B"],

    // ── 3. Light / Soft Light (15 Themes) ─────────────────────────────
    ["minimal_white", "Minimal White", "light", false, "#F6F8FA", "#EEF2F6", "#FFFFFF", "#FFFFFF", "#ECEFF4", "#F1F4F8", "#2563EB", "#3B82F6", "#DBEAFE", "#FFFFFF", "#D0D7DE", "#E5E9F0", "#880B1220", "#0F172A", "#475569", "#64748B", "#059669", "#D1FAE5", "#D97706", "#FEF3C7", "#DC2626", "#FEE2E2"],
    ["rose_quartz", "Rose Quartz", "light", false, "#FDF2F5", "#F8E5EB", "#FFFAFC", "#FFFFFF", "#F5DFE6", "#FAEBF0", "#DB2777", "#F472B6", "#FCE7F3", "#FFFFFF", "#E5B8C6", "#F2D4DE", "#88240B16", "#361221", "#734257", "#996B7F", "#059669", "#D1FAE5", "#D97706", "#FEF3C7", "#BE123C", "#FFE4E6"],
    ["daylight_sky", "Daylight Sky", "light", false, "#F0F7FF", "#E3EFFD", "#FAFDFF", "#FFFFFF", "#DCEBFA", "#E8F3FE", "#0284C7", "#38BDF8", "#E0F2FE", "#FFFFFF", "#B3D2F2", "#D2E4F7", "#88071729", "#0C233D", "#3D5E82", "#6687AB", "#059669", "#D1FAE5", "#D97706", "#FEF3C7", "#DC2626", "#FEE2E2"],
    ["sage_linen", "Sage Linen", "light", false, "#F2F6F1", "#E6EDE5", "#FAFDF9", "#FFFFFF", "#DFE8DD", "#ECF2EB", "#2E7D52", "#52A678", "#DCF2E5", "#FFFFFF", "#B9CCB6", "#D6E2D4", "#880E1C13", "#18291E", "#476350", "#6E8A77", "#15803D", "#DCFCE7", "#B45309", "#FEF3C7", "#DC2626", "#FEE2E2"],
    ["golden_hour", "Golden Hour", "light", false, "#FEF9EE", "#FAEFD7", "#FFFDF7", "#FFFFFF", "#F7E7C6", "#FBF3DF", "#D97706", "#F59E0B", "#FEF3C7", "#FFFFFF", "#E5C992", "#F2DFBA", "#88241605", "#332008", "#70532C", "#997B52", "#059669", "#D1FAE5", "#B45309", "#FDE68A", "#DC2626", "#FEE2E2"],
    ["lavender_haze", "Lavender Haze", "light", false, "#F6F3FF", "#ECE6FC", "#FCFAFF", "#FFFFFF", "#E6DFFA", "#F1ECFD", "#7C3AED", "#A78BFA", "#EDE9FE", "#FFFFFF", "#CBBCEE", "#E0D6F7", "#88160C29", "#221340", "#56447D", "#7E6EA6", "#059669", "#D1FAE5", "#D97706", "#FEF3C7", "#E11D48", "#FFE4E6"],
    ["arctic_mist", "Arctic Mist", "light", false, "#F1F7F9", "#E4EFF3", "#FAFDFF", "#FFFFFF", "#DCEAEF", "#EAF3F6", "#0F766E", "#14B8A6", "#CCFBF1", "#FFFFFF", "#B4CFD9", "#D3E4EA", "#88091A1F", "#0F262E", "#42636E", "#6B8B96", "#059669", "#D1FAE5", "#D97706", "#FEF3C7", "#DC2626", "#FEE2E2"],
    ["peach_blossom", "Peach Blossom", "light", false, "#FFF5F0", "#FCE8DF", "#FFFCFA", "#FFFFFF", "#FADFD3", "#FEEFE7", "#EA580C", "#FB923C", "#FFEDD5", "#FFFFFF", "#EDBEA9", "#F7D9CA", "#88261006", "#38190B", "#784C38", "#A17561", "#059669", "#D1FAE5", "#D97706", "#FEF3C7", "#DC2626", "#FEE2E2"],
    ["ocean_breeze", "Ocean Breeze", "light", false, "#EDF9FA", "#DEF2F5", "#F9FEFF", "#FFFFFF", "#D3ECF0", "#E5F6F8", "#0891B2", "#22D3EE", "#CFFAFE", "#FFFFFF", "#A6D5DC", "#CBE7EB", "#88061D24", "#0B2B33", "#396570", "#638E99", "#059669", "#D1FAE5", "#D97706", "#FEF3C7", "#DC2626", "#FEE2E2"],
    ["warm_ivory", "Warm Ivory", "light", false, "#F8F5EE", "#EFEAE0", "#FDFAF4", "#FFFFFF", "#EAE3D6", "#F3EEE4", "#9A5B2C", "#C47F4B", "#F3E4D5", "#FFFFFF", "#D4C8B4", "#E5DDD0", "#881F1710", "#2B2118", "#635344", "#8C7B6B", "#15803D", "#DCFCE7", "#B45309", "#FEF3C7", "#B91C1C", "#FEE2E2"],
    ["catppuccin_latte", "Catppuccin (latte)", "light", false, "#EFF1F5", "#E6E9EF", "#F7F8FA", "#FFFFFF", "#BCC0CC", "#E6E9EF", "#8839EF", "#9A55F2", "#E8DDFC", "#FFFFFF", "#BCC0CC", "#DCE0E8", "#881E2030", "#4C4F69", "#5C5F77", "#7C7F93", "#40A02B", "#D9F2D3", "#DF8E1D", "#FAEBCD", "#D20F39", "#FAD7DF"],
    ["solarized_light", "Solarized (light)", "light", false, "#FDF6E3", "#EEE8D5", "#FFFBF0", "#FFFFFF", "#DDD6C1", "#EEE8D5", "#268BD2", "#3A99DA", "#D8ECFA", "#FFFFFF", "#D3CBB7", "#E6DFCA", "#88073642", "#586E75", "#657B83", "#839496", "#859900", "#E8EDC7", "#B58900", "#F5E8C4", "#DC322F", "#FAD8D7"],
    ["dawn", "Dawn", "light", false, "#FBF4F2", "#F3E9E6", "#FFFAF8", "#FFFFFF", "#E2CFCB", "#F3E9E6", "#D23A6E", "#DC5383", "#FADCE6", "#FFFFFF", "#D8C0BA", "#EBDCD8", "#88241218", "#331E24", "#5E414A", "#8C6B75", "#2E8B57", "#D6F2E2", "#C77D1A", "#FAE8CE", "#D12F2F", "#FAD8D8"],
    ["sand_dune", "Sand", "light", false, "#F3EAD7", "#E8DEC8", "#F9F3E6", "#FFFFFF", "#D4C6A9", "#E8DEC8", "#A3561A", "#B5651D", "#F0DEC8", "#FFFFFF", "#C7B797", "#DFD3B9", "#8821180E", "#2E2216", "#594633", "#856E57", "#2E8B57", "#D6ECE0", "#C77D1A", "#F5E3C6", "#D12F2F", "#F5D5D5"],
    ["sky_breeze", "Sky", "light", false, "#E4EFFA", "#D6E6F5", "#EEF5FC", "#FFFFFF", "#B8D1EA", "#D6E6F5", "#1E6FD9", "#3A85E3", "#D2E4FA", "#FFFFFF", "#A5C3E0", "#C7DCF0", "#880B1829", "#12263F", "#375173", "#637E9E", "#2E8B57", "#D4EFE0", "#C77D1A", "#F7E7CE", "#D12F2F", "#FAD8D8"],
  ];

  const THEMES = Object.fromEntries(
    THEME_SPECS.map((s) => [
      s[0],
      {
        id: s[0],
        name: s[1],
        group: s[2],
        is_dark: s[3],
        css_classes: "theme-" + s[0].replace(/_/g, "-"),
        colors: {
          bg: s[4],
          bg2: s[5],
          surface: s[6],
          elevated: s[7],
          container: s[8],
          subtle: s[9],
          accent: s[10],
          accent2: s[11],
          accentSoft: s[12],
          onAccent: s[13],
          border: s[14],
          borderSubtle: s[15],
          scrim: s[16],
          text: s[17],
          secondary: s[18],
          muted: s[19],
          success: s[20],
          successBg: s[21],
          warning: s[22],
          warningBg: s[23],
          danger: s[24],
          dangerBg: s[25],
        },
      },
    ])
  );
  const DEFAULT_THEME = "tgstream_brand";
  const LEGACY_THEME_MAP = {
    dark: "classic_dark",
    light: "minimal_white",
    ocean: "slate_ocean",
    crimson: "rose_quartz",
    cyber_pink: "synthwave",
    nord_frost: "nord",
    dracula_dusk: "dracula",
    sunset_ember: "ember_glow",
    lavender_mist: "lavender_haze",
    mint_breeze: "sage_linen",
  };

  function parseHex(hex) {
    const clean = String(hex || "").replace("#", "").trim();
    if (clean.length === 8) {
      return [
        parseInt(clean.slice(2, 4), 16),
        parseInt(clean.slice(4, 6), 16),
        parseInt(clean.slice(6, 8), 16),
        parseInt(clean.slice(0, 2), 16) / 255,
      ];
    }
    if (clean.length === 3) {
      return [
        parseInt(clean[0] + clean[0], 16),
        parseInt(clean[1] + clean[1], 16),
        parseInt(clean[2] + clean[2], 16),
        1,
      ];
    }
    return [
      parseInt(clean.slice(0, 2) || "0", 16),
      parseInt(clean.slice(2, 4) || "0", 16),
      parseInt(clean.slice(4, 6) || "0", 16),
      1,
    ];
  }

  function hexToRgba(hex, alpha) {
    const [r, g, b] = parseHex(hex);
    return `rgba(${r}, ${g}, ${b}, ${alpha})`;
  }

  function aarrggbbToCss(hex) {
    const [r, g, b, a] = parseHex(hex);
    return `rgba(${r}, ${g}, ${b}, ${a.toFixed(2)})`;
  }

  function mixHex(h1, h2, ratio = 0.5) {
    const a = parseHex(h1);
    const b = parseHex(h2);
    const t = Math.max(0, Math.min(1, ratio));
    const ch = (i) => Math.round(a[i] * (1 - t) + b[i] * t).toString(16).padStart(2, "0");
    return `#${ch(0)}${ch(1)}${ch(2)}`;
  }

  function resolveThemeId(t) {
    const key = String(t || "").toLowerCase();
    if (THEMES[key]) return key;
    if (LEGACY_THEME_MAP[key]) return LEGACY_THEME_MAP[key];
    return DEFAULT_THEME;
  }

  function syncThemeMeta(themeColor) {
    let meta = document.querySelector('meta[name="theme-color"]');
    if (!meta) {
      meta = document.createElement("meta");
      meta.name = "theme-color";
      document.head.appendChild(meta);
    }
    if (themeColor) meta.setAttribute("content", themeColor);
  }

  let activeThemeBtnId = "theme-btn";

  function applyTheme(t, btnId = "theme-btn") {
    activeThemeBtnId = btnId;
    const id = resolveThemeId(t);
    const cfg = THEMES[id];
    const c = cfg.colors;
    const dark = Boolean(cfg.is_dark);
    const root = document.documentElement;
    const scrimCss = aarrggbbToCss(c.scrim);

    const vars = {
      "--theme-color": c.bg,
      "--bg": c.bg,
      "--bg-2": c.bg2,
      "--bg-glow-1": hexToRgba(c.accent, dark ? 0.14 : 0.10),
      "--bg-glow-2": hexToRgba(c.accent2, dark ? 0.11 : 0.08),
      "--surface": hexToRgba(c.surface, dark ? 0.94 : 0.97),
      "--surface-solid": c.surface,
      "--surface-glass": hexToRgba(c.bg2, dark ? 0.88 : 0.90),
      "--surface-2": c.elevated,
      "--surface-3": c.container,
      "--surface-subtle": c.subtle,
      "--topbar-bg": hexToRgba(c.bg2, 0.88),
      "--backdrop-bg": scrimCss,
      "--media-bg": c.bg2,
      "--overlay-bg": scrimCss,
      "--overlay-text": c.text,
      "--overlay-border": c.borderSubtle,
      "--border": c.border,
      "--border-subtle": c.borderSubtle,
      "--border-hi": hexToRgba(c.accent, 0.50),
      "--text": c.text,
      "--text-soft": c.secondary,
      "--muted": c.secondary,
      "--dim": c.muted,
      "--emerald": c.accent,
      "--cyan": c.accent2,
      "--amber": c.warning,
      "--rose": c.danger,
      "--accent-1": c.accent,
      "--accent-2": c.accent2,
      "--accent-grad": `linear-gradient(135deg, ${c.accent}, ${c.accent2})`,
      "--accent-grad-h": `linear-gradient(90deg, ${c.accent}, ${c.accent2})`,
      "--accent-grad-v": `linear-gradient(180deg, ${c.accent}, ${c.accent2})`,
      "--on-accent": c.onAccent,
      "--on-accent-dark": c.onAccent,
      "--accent-soft": c.accentSoft,
      "--accent-soft-2": hexToRgba(c.accent2, dark ? 0.14 : 0.11),
      "--accent-border": hexToRgba(c.accent, 0.44),
      "--accent-glow": hexToRgba(c.accent, dark ? 0.24 : 0.18),
      "--focus-ring": hexToRgba(c.accent, 0.20),
      "--cyan-soft": hexToRgba(c.accent2, 0.15),
      "--cyan-border": hexToRgba(c.accent2, 0.42),
      "--amber-soft": c.warningBg,
      "--amber-border": hexToRgba(c.warning, 0.42),
      "--rose-soft": c.dangerBg,
      "--rose-border": hexToRgba(c.danger, 0.42),
      "--success": c.success,
      "--success-bg": c.successBg,
      "--success-text": c.success,
      "--danger-text": c.danger,
      "--shadow": dark ? "0 16px 38px rgba(0, 0, 0, 0.52)" : "0 12px 28px rgba(15, 23, 42, 0.08)",
    };

    for (const [k, v] of Object.entries(vars)) {
      root.style.setProperty(k, v);
    }
    root.setAttribute("data-theme", id);
    root.style.colorScheme = dark ? "dark" : "light";
    for (const cls of Array.from(root.classList)) {
      if (cls.startsWith("theme-")) root.classList.remove(cls);
    }
    if (cfg.css_classes) root.classList.add(cfg.css_classes);

    try {
      localStorage.setItem("tgstream_theme", id);
      localStorage.setItem(
        "tgstream_theme_boot",
        JSON.stringify({
          id,
          cls: cfg.css_classes || "",
          scheme: dark ? "dark" : "light",
          bg: c.bg,
          text: c.text,
          card: c.surface,
          primary: c.accent,
          accent: c.accent2,
        })
      );
    } catch (_) {}

    syncThemeMeta(c.bg);

    const btn = document.getElementById(btnId);
    if (btn) {
      btn.innerHTML = iconMarkup(dark ? "palette" : "sun");
      btn.title = `Theme: ${cfg.name} (click to choose)`;
      btn.setAttribute("aria-label", `Current theme ${cfg.name}, open theme picker`);
    }

    const menu = document.getElementById("tg-theme-menu");
    if (menu) {
      menu.querySelectorAll(".theme-opt").forEach((el) => {
        el.classList.toggle("active", el.dataset.themeId === id);
      });
    }
  }

  let themeModeFilter = "all";

  function renderThemeMenuGroups(filterText = "") {
    const q = String(filterText || "").trim().toLowerCase();
    const curId = resolveThemeId(document.documentElement.getAttribute("data-theme"));
    const matchMode = (t) =>
      themeModeFilter === "all" ||
      (themeModeFilter === "dark" && t.is_dark) ||
      (themeModeFilter === "light" && !t.is_dark);
    const match = (id, t) =>
      matchMode(t) && (!q || t.name.toLowerCase().includes(q) || id.toLowerCase().includes(q));
    const groups = [
      ["dark_amoled", "1. Dark / AMOLED"],
      ["deep_dark", "2. Deep / Soft Dark"],
      ["light", "3. Light / Soft Light"],
    ];
    const renderOpts = (entries) =>
      entries
        .map(([id, t]) => {
          const act = id === curId ? "active" : "";
          return `
            <button type="button" class="theme-opt ${act}" data-theme-id="${esc(id)}" onclick="TgUI.selectTheme('${esc(id)}')">
              <span class="theme-swatches">
                <span class="theme-sw" style="background:${esc(t.colors.bg)}"></span>
                <span class="theme-sw" style="background:${esc(t.colors.accent)}"></span>
                <span class="theme-sw" style="background:${esc(t.colors.accent2)}"></span>
              </span>
              <span class="theme-opt-name">${esc(t.name)}</span>
            </button>
          `;
        })
        .join("");

    let html = "";
    for (const [gKey, gLabel] of groups) {
      const entries = Object.entries(THEMES).filter(([id, t]) => t.group === gKey && match(id, t));
      if (!entries.length) continue;
      html += `<div class="theme-group-lbl">${gLabel} (${entries.length})</div><div class="theme-grid">${renderOpts(entries)}</div>`;
    }
    return html || '<div class="theme-group-lbl" style="text-align:center;padding:12px">No themes match</div>';
  }

  function filterThemes(val) {
    const body = document.getElementById("tg-theme-list");
    if (body) body.innerHTML = renderThemeMenuGroups(val);
  }

  function setThemeModeFilter(mode, btnEl) {
    themeModeFilter = mode === "dark" || mode === "light" ? mode : "all";
    const tabs = document.querySelectorAll("#tg-theme-mode-tabs .theme-mode-tab");
    tabs.forEach((el) => el.classList.toggle("active", el === btnEl || el.dataset.mode === themeModeFilter));
    const inp = document.getElementById("tg-theme-search");
    filterThemes(inp ? inp.value : "");
  }

  function ensureThemeMenu() {
    let menu = document.getElementById("tg-theme-menu");
    if (menu) return menu;
    menu = document.createElement("div");
    menu.id = "tg-theme-menu";
    menu.className = "theme-menu";
    menu.setAttribute("role", "menu");

    menu.innerHTML = `
      <div class="theme-menu-head">
        <span>${iconMarkup("palette")} Themes (${Object.keys(THEMES).length})</span>
      </div>
      <div id="tg-theme-mode-tabs" class="theme-mode-tabs">
        <button type="button" class="theme-mode-tab active" data-mode="all" onclick="TgUI.setThemeModeFilter('all', this)">All</button>
        <button type="button" class="theme-mode-tab" data-mode="dark" onclick="TgUI.setThemeModeFilter('dark', this)">${iconMarkup("moon")} Dark</button>
        <button type="button" class="theme-mode-tab" data-mode="light" onclick="TgUI.setThemeModeFilter('light', this)">${iconMarkup("sun")} Light</button>
      </div>
      <input type="search" id="tg-theme-search" class="theme-search" placeholder="Filter ${Object.keys(THEMES).length} themes..." oninput="TgUI.filterThemes(this.value)" />
      <div id="tg-theme-list" class="theme-list">${renderThemeMenuGroups("")}</div>
    `;
    document.body.appendChild(menu);

    document.addEventListener("click", (e) => {
      if (!menu.classList.contains("open")) return;
      const btn = document.getElementById(activeThemeBtnId);
      if (menu.contains(e.target) || (btn && btn.contains(e.target))) return;
      menu.classList.remove("open");
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") menu.classList.remove("open");
    });
    return menu;
  }

  function selectTheme(id) {
    applyTheme(id, activeThemeBtnId);
    const menu = document.getElementById("tg-theme-menu");
    if (menu) menu.classList.remove("open");
  }

  function initTheme(btnId = "theme-btn") {
    let saved = document.documentElement.getAttribute("data-theme") || DEFAULT_THEME;
    try {
      const s = localStorage.getItem("tgstream_theme");
      if (s) saved = s;
    } catch (_) {}
    applyTheme(saved, btnId);
  }

  function toggleTheme(btnId = "theme-btn") {
    activeThemeBtnId = btnId;
    const menu = ensureThemeMenu();
    const isOpen = menu.classList.toggle("open");
    if (!isOpen) return;
    const inp = document.getElementById("tg-theme-search");
    if (inp && inp.value) {
      inp.value = "";
      filterThemes("");
    }
    const btn = document.getElementById(btnId);
    if (btn) {
      const rect = btn.getBoundingClientRect();
      const vw = Math.min(document.documentElement.clientWidth || window.innerWidth, window.innerWidth);
      const vh = window.innerHeight;
      const mw = Math.min(340, vw - 20);
      const left = Math.max(10, Math.min(rect.right - mw, vw - mw - 10));
      const top = Math.max(10, Math.min(rect.bottom + 8, vh - 220));
      menu.style.left = `${left}px`;
      menu.style.top = `${top}px`;
      menu.style.maxHeight = `${Math.max(200, vh - top - 16)}px`;
    }
  }

  let toastTimer = null;
  const toastIcons = [
    ["⚠️", "triangle-exclamation"],
    ["🛡", "shield-halved"],
    ["✅", "circle-check"],
    ["❌", "circle-xmark"],
    ["ℹ️", "circle-info"],
    ["⏳", "hourglass-half"],
    ["⏱", "stopwatch"],
    ["📨", "paper-plane"],
    ["📩", "envelope"],
    ["📱", "mobile-screen-button"],
    ["🔄", "rotate"],
    ["🔁", "rotate"],
    ["🔌", "plug"],
    ["🔓", "unlock"],
    ["🔒", "lock"],
    ["🔑", "key"],
    ["🔗", "link"],
    ["🚀", "rocket"],
    ["🗑", "trash"],
    ["🧹", "broom"],
    ["🎯", "bullseye"],
    ["⏰", "clock"],
    ["⏭", "forward-step"],
    ["↩", "reply"],
    ["⚡", "bolt"],
  ];

  function showToast(msg, ms = 2200) {
    const t = document.getElementById("toast");
    if (!t) return;
    const text = String(msg ?? "");
    const leadingIcon = toastIcons.find(([emoji]) => text.startsWith(emoji));
    if (leadingIcon) {
      t.innerHTML = `${iconMarkup(leadingIcon[1])} ${esc(text.slice(leadingIcon[0].length).trimStart())}`;
    } else {
      t.textContent = text;
    }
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
    btn.innerHTML = `${iconMarkup("check")} Copied`;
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
    THEMES,
    icon: iconMarkup,
    esc,
    fmtBytes,
    fmtDuration,
    fmtEndsText,
    applyTheme,
    selectTheme,
    initTheme,
    toggleTheme,
    filterThemes,
    setThemeModeFilter,
    showToast,
    selectAllInput,
    legacyExecCopy,
    flashCopied,
    copyText,
  };
})();
