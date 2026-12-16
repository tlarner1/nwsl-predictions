/* ==========================================================================
   NWSL Elo Projections — Interactive Application Logic
   Exact Dixon-Coles Match Engine + Multi-Mode Season Views + Depth Charts
   ========================================================================== */

(() => {
  "use strict";

  const state = {
    data: null,
    activeKey: "primary", // "primary" | "archive"
    activeView: "rankings",
    sortCol: null,
    sortDir: "desc",
    movesFilter: { q: "", club: "ALL", type: "ALL" },
    movesSortCol: "move_date",
    movesSortDir: "desc",
    drawerClub: null,
    drawerPosGroup: "ALL",
    drawerMovesSort: "date_desc",
  };

  /* ---------- Formatting & Color Helpers ---------- */

  const esc = (s) =>
    String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");

  const fmtPct = (v, d = 1) =>
    v == null || Number.isNaN(v) ? "—" : `${(v * 100).toFixed(d)}%`;

  const fmtNum = (v, d = 1, forceSign = false) => {
    if (v == null || Number.isNaN(v)) return "—";
    const s = Number(v).toFixed(d);
    if (forceSign && Number(v) > 0) return `+${s}`;
    return s;
  };

  const fmtInt = (v) =>
    v == null || Number.isNaN(v) ? "—" : Math.round(Number(v)).toLocaleString("en-US");

  const fmtHumanDate = (iso) => {
    if (!iso) return "";
    const parts = String(iso).split("-").map(Number);
    if (parts.length !== 3) return iso;
    const dt = new Date(Date.UTC(parts[0], parts[1] - 1, parts[2]));
    return dt.toLocaleDateString("en-US", {
      month: "long",
      day: "numeric",
      year: "numeric",
      timeZone: "UTC",
    });
  };

  const fmtShortDate = (iso) => {
    if (!iso) return "—";
    const parts = String(iso).split("-").map(Number);
    if (parts.length !== 3 || parts.some(Number.isNaN)) return iso;
    const dt = new Date(Date.UTC(parts[0], parts[1] - 1, parts[2]));
    return dt.toLocaleDateString("en-US", {
      month: "short",
      day: "numeric",
      year: "numeric",
      timeZone: "UTC",
    });
  };

  const isValidIsoDate = (iso) => {
    const [y, mo, d] = iso.split("-").map(Number);
    const dt = new Date(Date.UTC(y, mo - 1, d));
    return dt.getUTCFullYear() === y && dt.getUTCMonth() === mo - 1 && dt.getUTCDate() === d;
  };

  const extractMoveDate = (m) => {
    if (!m) return "";
    const raw = String(m.move_date ?? "").trim();
    const rawMatch = raw.match(/^(\d{4}-\d{2}-\d{2})(?:$|T|\s)/);
    if (rawMatch && isValidIsoDate(rawMatch[1])) return rawMatch[1];
    const noteMatch = String(m.notes ?? "").trim().match(/^(\d{4}-\d{2}-\d{2})\s*\|/);
    if (noteMatch && isValidIsoDate(noteMatch[1])) return noteMatch[1];
    return "";
  };

  const stripNoteDatePrefix = (notes) =>
    String(notes ?? "").replace(/^\s*\d{4}-\d{2}-\d{2}\s*\|\s*/, "");

  const fmtUtcRaw = (isoUtc) =>
    isoUtc ? String(isoUtc).replace("T", " ").replace("Z", " UTC") : "";

  const fmtUpdateTimestamp = (isoUtc) => {
    if (!isoUtc) return "";
    const dt = new Date(isoUtc);
    if (Number.isNaN(dt.getTime())) return fmtUtcRaw(isoUtc);
    try {
      const datePart = dt.toLocaleDateString("en-US", {
        month: "short",
        day: "numeric",
        year: "numeric",
      });
      const timePart = dt.toLocaleTimeString("en-US", {
        hour: "numeric",
        minute: "2-digit",
        timeZoneName: "short",
      });
      return `${datePart} · ${timePart}`;
    } catch {
      return fmtUtcRaw(isoUtc);
    }
  };

  const CLOCK_ICON_SVG = `<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="8" cy="8" r="6.25"/><path d="M8 4.6v3.6l2.4 1.4"/></svg>`;

  function probToAmerican(p) {
    const c = Math.max(0.001, Math.min(0.999, p));
    const odds = c >= 0.5 ? Math.round((c / (1 - c)) * -100) : Math.round(((1 - c) / c) * 100);
    return odds > 0 ? `+${odds}` : `${odds}`;
  }

  function lerpColor(hexA, hexB, t) {
    const u = Math.max(0, Math.min(1, t));
    const a = parseInt(hexA.slice(1), 16);
    const b = parseInt(hexB.slice(1), 16);
    const ar = (a >> 16) & 255, ag = (a >> 8) & 255, ab = a & 255;
    const br = (b >> 16) & 255, bg = (b >> 8) & 255, bb = b & 255;
    const r = Math.round(ar + (br - ar) * u);
    const g = Math.round(ag + (bg - ag) * u);
    const bl = Math.round(ab + (bb - ab) * u);
    return `rgb(${r}, ${g}, ${bl})`;
  }

  function scaleHeat(val, min, max, palette = "blue") {
    const t = max > min ? Math.max(0, Math.min(1, (val - min) / (max - min))) : 0.5;
    let bg;
    let text = "#14171A";

    if (palette === "amber" || palette === "yellow") {
      bg = t < 0.5
        ? lerpColor("#FFFFFF", "#FCD98D", t * 2)
        : lerpColor("#FCD98D", "#C85A17", (t - 0.5) * 2);
      text = t > 0.80 ? "#FFFFFF" : "#14171A";
    } else if (palette === "prob-amber" || palette === "prob-yellow") {
      bg = t <= 0.0005
        ? "#FFFFFF"
        : t < 0.5
        ? lerpColor("#FFFFFF", "#FCD98D", t * 2)
        : lerpColor("#FCD98D", "#C85A17", (t - 0.5) * 2);
      text = t > 0.80 ? "#FFFFFF" : "#14171A";
    } else if (palette === "blue-soft") {
      bg = t < 0.5
        ? lerpColor("#FFFFFF", "#D4E6F2", t * 2)
        : lerpColor("#D4E6F2", "#74A9CF", (t - 0.5) * 2);
      text = "#14171A";
    } else if (palette === "prob-blue") {
      bg = t <= 0.0005
        ? "#FFFFFF"
        : t < 0.5
        ? lerpColor("#FFFFFF", "#9ECAE1", t * 2)
        : lerpColor("#9ECAE1", "#1B5E9E", (t - 0.5) * 2);
      text = t > 0.68 ? "#FFFFFF" : "#14171A";
    } else {
      bg = t < 0.5
        ? lerpColor("#FFFFFF", "#9ECAE1", t * 2)
        : lerpColor("#9ECAE1", "#1B5E9E", (t - 0.5) * 2);
      text = t > 0.68 ? "#FFFFFF" : "#14171A";
    }
    return `background:${bg};color:${text};`;
  }

  function logoFor(teamName) {
    const b = currentBundle();
    const hit = (b.teams || []).find((t) => t.team === teamName);
    if (hit && hit.logo) return hit.logo;
    const slug = String(teamName || "").toLowerCase().replace(/[^a-z0-9]+/g, "_");
    return `assets/logos/${slug}.png`;
  }

  function hasValidArchive() {
    const a = state.data && state.data.archive;
    return Boolean(a && a.season && a.mode && Array.isArray(a.teams) && a.teams.length > 0);
  }

  function currentBundle() {
    if (state.activeKey === "archive" && hasValidArchive()) return state.data.archive;
    return state.data.primary;
  }

  function primaryMovesBundle() {
    return state.data.primary;
  }

  /* ---------- Exact Dixon-Coles Math (matches nwsl_prediction_model.R) ---------- */

  const FACT = [1, 1, 2, 6, 24, 120, 720, 5040, 40320, 362880, 3628800, 39916800, 479001600];

  function dpois(k, lam) {
    if (lam <= 0) return k === 0 ? 1 : 0;
    return (Math.exp(-lam) * Math.pow(lam, k)) / FACT[k];
  }

  function dcScorelineMatrix(eGh, eGa, rho = 0.08, maxG = 12) {
    const n = maxG + 1;
    const pH = Array.from({ length: n }, (_, k) => dpois(k, eGh));
    const pA = Array.from({ length: n }, (_, k) => dpois(k, eGa));
    const mat = Array.from({ length: n }, (_, i) =>
      Array.from({ length: n }, (_, j) => pH[i] * pA[j])
    );

    if (Math.abs(rho) > 1e-8) {
      mat[0][0] *= Math.max(1e-6, 1 - eGh * eGa * rho);
      mat[1][0] *= Math.max(1e-6, 1 + eGa * rho);
      mat[0][1] *= Math.max(1e-6, 1 + eGh * rho);
      mat[1][1] *= Math.max(1e-6, 1 - rho);
    }

    let total = 0;
    for (let i = 0; i < n; i++) for (let j = 0; j < n; j++) total += mat[i][j];
    for (let i = 0; i < n; i++) for (let j = 0; j < n; j++) mat[i][j] /= total;
    return mat;
  }

  function evaluateMatch(teamA, teamB, venue, params) {
    const halfHfa = (params.home_field ?? 30.0) / 2;
    const avgG = params.avg_goals ?? 1.35;
    const rho = params.dc_rho ?? 0.08;

    let hfaA = 0, hfaB = 0;
    if (venue === "home_a") { hfaA = halfHfa; hfaB = -halfHfa; }
    else if (venue === "home_b") { hfaA = -halfHfa; hfaB = halfHfa; }

    const eGa = avgG * Math.pow(10, (teamA.bO_Elo - teamB.bD_Elo + hfaA) / 400);
    const eGb = avgG * Math.pow(10, (teamB.bO_Elo - teamA.bD_Elo + hfaB) / 400);

    const mat90 = dcScorelineMatrix(eGa, eGb, rho, 12);
    let pA90 = 0, pD90 = 0, pB90 = 0;
    for (let i = 0; i <= 12; i++) {
      for (let j = 0; j <= 12; j++) {
        if (i > j) pA90 += mat90[i][j];
        else if (i === j) pD90 += mat90[i][j];
        else pB90 += mat90[i][j];
      }
    }

    // 30-min Extra Time Poisson (E[G]/3) + 50/50 PK shootout
    const matET = dcScorelineMatrix(eGa / 3, eGb / 3, 0, 6);
    let pAet = 0, pDet = 0, pBet = 0;
    for (let i = 0; i <= 6; i++) {
      for (let j = 0; j <= 6; j++) {
        if (i > j) pAet += matET[i][j];
        else if (i === j) pDet += matET[i][j];
        else pBet += matET[i][j];
      }
    }

    const pAdvA = pA90 + pD90 * (pAet + 0.5 * pDet);
    const pAdvB = 1 - pAdvA;

    return {
      eGa, eGb, mat90,
      pA90, pD90, pB90,
      pAdvA, pAdvB,
      pWinET_A: pD90 * pAet,
      pWinET_B: pD90 * pBet,
      pPK: pD90 * pDet,
    };
  }

  /* ---------- Navigation & Season Switching ---------- */

  function bindGlobalEvents() {
    document.querySelectorAll(".nav-tab").forEach((btn) => {
      btn.addEventListener("click", () => switchView(btn.dataset.view));
    });

    const btnPrimary = document.getElementById("btn-season-primary");
    const btnArchive = document.getElementById("btn-season-archive");

    btnPrimary.addEventListener("click", () => {
      state.activeKey = "primary";
      state.sortCol = null;
      closeDrawer();
      updateSeasonButtons();
      renderAllActive();
    });
    btnArchive.addEventListener("click", () => {
      if (!hasValidArchive()) return;
      state.activeKey = "archive";
      state.sortCol = null;
      closeDrawer();
      updateSeasonButtons();
      renderAllActive();
    });

    // Drawer close
    document.getElementById("drawer-close").addEventListener("click", closeDrawer);
    document.getElementById("drawer-backdrop").addEventListener("click", closeDrawer);
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") closeDrawer();
    });

    // Simulator controls
    ["sim-team-a", "sim-team-b", "sim-venue", "sim-format"].forEach((id) => {
      document.getElementById(id).addEventListener("change", renderSimulatorOutput);
    });
    document.getElementById("sim-swap-btn").addEventListener("click", () => {
      const a = document.getElementById("sim-team-a");
      const b = document.getElementById("sim-team-b");
      const tmp = a.value;
      a.value = b.value;
      b.value = tmp;
      renderSimulatorOutput();
    });

    // Moves filters & sorting
    document.getElementById("moves-search").addEventListener("input", (e) => {
      state.movesFilter.q = e.target.value.trim().toLowerCase();
      renderMovesTable();
    });
    document.getElementById("moves-club-filter").addEventListener("change", (e) => {
      state.movesFilter.club = e.target.value;
      renderMovesTable();
    });
    document.getElementById("moves-sort-select").addEventListener("change", (e) => {
      const [col, dir] = String(e.target.value || "move_date:desc").split(":");
      state.movesSortCol = col || "move_date";
      state.movesSortDir = dir === "asc" ? "asc" : "desc";
      renderMovesTable();
    });
  }

  function updateSeasonButtons() {
    const p = state.data.primary;
    const a = hasValidArchive() ? state.data.archive : null;
    const btnP = document.getElementById("btn-season-primary");
    const btnA = document.getElementById("btn-season-archive");

    const modeLabel = (m) =>
      m === "preseason" ? "Preseason" : m === "playoffs" ? "Playoffs" : "Season";
    btnP.textContent = `${p.season} ${modeLabel(p.mode)}`;
    btnP.classList.toggle("active", state.activeKey === "primary");

    if (a) {
      btnA.hidden = false;
      btnA.textContent = `${a.season} ${modeLabel(a.mode)} Replay`;
      btnA.classList.toggle("active", state.activeKey === "archive");
    } else {
      btnA.hidden = true;
      if (state.activeKey === "archive") state.activeKey = "primary";
    }

    const b = currentBundle();
    const asOfEl = document.getElementById("as-of-meta");
    if (state.activeKey === "primary" && state.data.generated_utc) {
      asOfEl.textContent = `Updated ${fmtUpdateTimestamp(state.data.generated_utc)}`;
      asOfEl.title = `Model build: ${fmtUtcRaw(state.data.generated_utc)}`;
    } else {
      asOfEl.textContent = `Snapshot: ${fmtHumanDate(b.as_of_date)}`;
      asOfEl.title = `Archived season snapshot (${b.as_of_date})`;
    }
  }

  function switchView(view) {
    state.activeView = view;
    document.querySelectorAll(".nav-tab").forEach((b) => {
      b.classList.toggle("active", b.dataset.view === view);
    });
    document.querySelectorAll(".view-panel").forEach((p) => {
      p.classList.toggle("active", p.id === `view-${view}`);
    });
    if (view === "landscape") renderLandscape();
  }

  /* ---------- View 1: Rankings, Summary Strip, Match Odds, SOS ---------- */

  function renderSummaryStrip(bundle) {
    const el = document.getElementById("summary-strip");
    const teams = bundle.teams || [];
    if (!teams.length) { el.innerHTML = ""; return; }

    let tiles = [];
    if (bundle.mode === "preseason") {
      const top = [...teams].sort((a, b) => b.b_Elo - a.b_Elo)[0];
      const biggestGain = [...teams].sort((a, b) => (b.roster_adj ?? 0) - (a.roster_adj ?? 0))[0];
      const avgAligned = teams.reduce((acc, t) => acc + (t.continuity_pct ?? 0), 0) / teams.length;
      const avgRaw = teams.reduce((acc, t) => acc + (t.raw_continuity_pct ?? t.continuity_pct ?? 0), 0) / teams.length;
      const movesList = bundle.moves || [];
      const moveCount = movesList.length;
      const latestMoveDate = movesList.reduce((best, m) => {
        const d = extractMoveDate(m);
        return d && d > best ? d : best;
      }, "");

      tiles = [
        {
          label: `#1 Projected`,
          value: `<img src="${esc(top.logo)}" alt="" /><span>${esc(top.team)}</span>`,
          sub: `<span class="mono">${fmtNum(top.ovr_disp, 1)}</span> overall · Off ${fmtNum(top.off_disp, 1)} / Def ${fmtNum(top.def_disp, 1)}`,
          highlight: true,
        },
        {
          label: "Biggest Offseason Boost",
          value: `<img src="${esc(biggestGain.logo)}" alt="" /><span>${esc(biggestGain.team)}</span>`,
          sub: `<span class="mono delta-pos">${fmtNum(biggestGain.roster_adj, 1, true)}</span> rating pts from roster moves`,
        },
        {
          label: "Returning Talent",
          value: `<span class="mono">${fmtPct(avgAligned, 1)}</span>`,
          sub: `League avg · <span class="mono">${fmtPct(avgRaw, 1)}</span> of ${bundle.season - 1} minutes back`,
        },
        {
          label: "Offseason Moves",
          value: `<span class="mono">${moveCount}</span>`,
          sub: latestMoveDate
            ? `Latest: <span class="mono">${esc(fmtShortDate(latestMoveDate))}</span> · transfers &amp; departures`
            : "Transfers, signings, departures &amp; injuries",
        },
      ];
    } else if (bundle.mode === "regular_season") {
      const shieldFav = [...teams].sort((a, b) => b.shield - a.shield)[0];
      const titleFav = [...teams].sort((a, b) => b.champion - a.champion)[0];
      const nOdds = (bundle.match_odds || []).length;
      tiles = [
        {
          label: "NWSL Shield Favorite",
          value: `<img src="${esc(shieldFav.logo)}" alt="" /><span>${esc(shieldFav.team)}</span>`,
          sub: `<span class="mono">${fmtPct(shieldFav.shield, 1)}</span> chance · <span class="mono">${fmtNum(shieldFav.points, 1)}</span> proj. pts`,
          highlight: true,
        },
        {
          label: "Championship Favorite",
          value: `<img src="${esc(titleFav.logo)}" alt="" /><span>${esc(titleFav.team)}</span>`,
          sub: `<span class="mono">${fmtPct(titleFav.champion, 1)}</span> to win the title`,
        },
        {
          label: "Upcoming Matches",
          value: `<span class="mono">${nOdds}</span>`,
          sub: "Win, draw &amp; loss odds below",
        },
        {
          label: "Season Simulations",
          value: `<span class="mono">${fmtInt(state.data.model_params.n_sims)}</span>`,
          sub: "Full-season &amp; 8-team playoff sims",
        },
      ];
    } else {
      const fav = [...teams].sort((a, b) => b.champ_prob - a.champ_prob)[0];
      const alive = teams.filter((t) => t.alive).length;
      tiles = [
        {
          label: "Title Favorite",
          value: `<img src="${esc(fav.logo)}" alt="" /><span>${esc(fav.team)}</span>`,
          sub: `<span class="mono">${fmtPct(fav.champ_prob, 1)}</span> to win the title`,
          highlight: true,
        },
        {
          label: "Clubs Remaining",
          value: `<span class="mono">${alive} of ${teams.length}</span>`,
          sub: "Single-elimination knockout bracket",
        },
        {
          label: "Playoff Matches",
          value: `<span class="mono">${(bundle.match_odds || []).length}</span>`,
          sub: "Win &amp; advancement odds",
        },
        {
          label: "Simulations",
          value: `<span class="mono">${fmtInt(state.data.model_params.n_sims)}</span>`,
          sub: `As of ${fmtHumanDate(bundle.as_of_date)}`,
        },
      ];
    }

    el.innerHTML = tiles
      .map(
        (t) => `
      <div class="stat-tile${t.highlight ? " stat-tile--highlight" : ""}">
        <div class="stat-label">${esc(t.label)}</div>
        <div class="stat-value">${t.value}</div>
        <div class="stat-sub">${t.sub}</div>
      </div>`
      )
      .join("");
  }

  function getEloChange(t) {
    if (t.elo_change != null && !Number.isNaN(Number(t.elo_change))) {
      const v = Number(t.elo_change);
      return Math.abs(v) < 1e-6 ? 0 : v;
    }
    if (t.ovr_disp != null && t.end_disp != null) {
      const v = Number((Number(t.ovr_disp) - Number(t.end_disp)).toFixed(1));
      return Math.abs(v) < 1e-6 ? 0 : v;
    }
    return null;
  }

  function getTableColumns(mode, season = 2027) {
    const prevSeason = season - 1;
    if (mode === "preseason") {
      return [
        { key: "rank", label: "#", align: "left", defaultDir: "asc" },
        { key: "team", label: "Club", align: "left", defaultDir: "asc" },
        { key: "end_disp", label: `End ${prevSeason}`, defaultDir: "desc", tip: `Final ${prevSeason} rating (100 = league average)` },
        { key: "continuity_pct", label: "Continuity", defaultDir: "desc", tip: `Share of key ${prevSeason} talent returning to the club` },
        { key: "roster_adj", label: "Roster Adj", defaultDir: "desc", tip: "Rating impact from projected roster strength and offseason moves" },
        { key: "off_disp", label: "Offense", defaultDir: "desc", groupStart: true },
        { key: "def_disp", label: "Defense", defaultDir: "desc" },
        { key: "ovr_disp", label: `Proj ${season}`, defaultDir: "desc", groupStart: true, tip: `Projected ${season} overall rating (100 = league average)` },
        { key: "elo_change", label: `+/- vs ${prevSeason}`, defaultDir: "desc", tip: `Total rating change from end of ${prevSeason} to projected ${season}` },
      ];
    }
    if (mode === "regular_season") {
      return [
        { key: "rank", label: "#", align: "left", defaultDir: "asc" },
        { key: "team", label: "Club", align: "left", defaultDir: "asc" },
        { key: "off_disp", label: "Offense", defaultDir: "desc", groupStart: true },
        { key: "def_disp", label: "Defense", defaultDir: "desc" },
        { key: "points", label: "Proj. Pts", defaultDir: "desc", groupStart: true },
        { key: "pts_change", label: "+/- Pts", defaultDir: "desc" },
        { key: "avg_GD", label: "Proj. GD", defaultDir: "desc" },
        { key: "playoff_prob", label: "Playoffs", defaultDir: "desc", groupStart: true },
        { key: "home_field_prob", label: "Top 4", defaultDir: "desc" },
        { key: "shield", label: "Shield", defaultDir: "desc" },
        { key: "champion", label: "Title", defaultDir: "desc" },
      ];
    }
    return [
      { key: "seed", label: "Seed", align: "left", defaultDir: "asc" },
      { key: "team", label: "Club", align: "left", defaultDir: "asc" },
      { key: "off_disp", label: "Offense", defaultDir: "desc", groupStart: true },
      { key: "def_disp", label: "Defense", defaultDir: "desc" },
      { key: "semi_prob", label: "Semis", defaultDir: "desc", groupStart: true },
      { key: "final_prob", label: "Final", defaultDir: "desc" },
      { key: "champ_prob", label: "Title", defaultDir: "desc" },
    ];
  }

  function renderRankingsTable(bundle) {
    const cols = getTableColumns(bundle.mode, bundle.season);
    const hasDepth = bundle.depth_charts && Object.keys(bundle.depth_charts).length > 0;
    const isPrimary = state.activeKey === "primary";
    const updatedLabel = state.data.generated_utc
      ? fmtUpdateTimestamp(state.data.generated_utc)
      : fmtHumanDate(bundle.as_of_date);
    const utcRaw = fmtUtcRaw(state.data.generated_utc);

    // Set headers & last updated timestamp badge
    document.getElementById("rankings-title").textContent =
      bundle.mode === "preseason"
        ? `${bundle.season} NWSL Preseason Power Rankings`
        : bundle.mode === "regular_season"
        ? `${bundle.season} NWSL Season Projections`
        : `${bundle.season} NWSL Playoff Projections`;

    document.getElementById("rankings-subtitle").textContent = hasDepth
      ? "Click a club to view its projected depth chart and offseason moves."
      : `End-of-season replay from the ${bundle.season} NWSL projections.`;

    const updatedEl = document.getElementById("rankings-updated");
    if (updatedEl) {
      if (isPrimary) {
        updatedEl.className = "update-badge";
        updatedEl.innerHTML = `${CLOCK_ICON_SVG}<span>Updated ${esc(updatedLabel)}</span>`;
        updatedEl.title = utcRaw ? `Exact model build: ${utcRaw}` : "";
      } else {
        updatedEl.className = "update-badge update-badge--archive";
        updatedEl.innerHTML = `${CLOCK_ICON_SVG}<span>Snapshot: ${esc(fmtHumanDate(bundle.as_of_date))}</span>`;
        updatedEl.title = utcRaw ? `Historical replay · Latest site build: ${utcRaw}` : "";
      }
    }

    const hintEl = document.getElementById("rankings-hint");
    if (hintEl) {
      hintEl.textContent =
        bundle.mode === "playoffs"
          ? "8-team knockout bracket"
          : "Top 8 make playoffs";
    }

    const defaultSort = bundle.mode === "preseason" ? "ovr_disp" : bundle.mode === "regular_season" ? "points" : "champ_prob";
    const sortCol = state.sortCol || defaultSort;
    const sortDir = state.sortCol ? state.sortDir : "desc";

    const thead = document.getElementById("rankings-thead");
    thead.innerHTML = `<tr>${cols
      .map((c) => {
        const isSorted = c.key === sortCol;
        const arrow = isSorted ? (sortDir === "asc" ? "&#9650;" : "&#9660;") : "&#8597;";
        const cls = [
          "sortable",
          c.align === "left" ? "col-left" : "",
          c.groupStart ? "col-group-start" : "",
          isSorted ? "sorted" : "",
        ]
          .filter(Boolean)
          .join(" ");
        const tipAttr = c.tip ? ` title="${esc(c.tip)}"` : "";
        return `<th class="${cls}" data-col="${c.key}"${tipAttr}>${c.label}<span class="sort-ind">${arrow}</span></th>`;
      })
      .join("")}</tr>`;

    thead.querySelectorAll("th.sortable").forEach((th) => {
      th.addEventListener("click", () => {
        const key = th.dataset.col;
        if (state.sortCol === key) {
          state.sortDir = state.sortDir === "desc" ? "asc" : "desc";
        } else {
          const def = cols.find((c) => c.key === key)?.defaultDir || "desc";
          state.sortCol = key;
          state.sortDir = def;
        }
        renderRankingsTable(bundle);
      });
    });

    const getSortVal = (t, key) => (key === "elo_change" ? getEloChange(t) : t[key]);
    const teams = [...(bundle.teams || [])].sort((a, b) => {
      const av = getSortVal(a, sortCol), bv = getSortVal(b, sortCol);
      if (typeof av === "string") return sortDir === "asc" ? av.localeCompare(bv) : bv.localeCompare(av);
      return sortDir === "asc" ? (av ?? -999) - (bv ?? -999) : (bv ?? -999) - (av ?? -999);
    });

    const ovrVals = teams.map((t) => t.ovr_disp);
    const minOvr = ovrVals.length ? Math.min(...ovrVals) : 95;
    const maxOvr = ovrVals.length ? Math.max(...ovrVals) : 105;

    const splitVals = teams.flatMap((t) => [t.off_disp, t.def_disp]).filter((v) => v != null && !Number.isNaN(v));
    const minSplit = splitVals.length ? Math.min(...splitVals) : 94;
    const maxSplit = splitVals.length ? Math.max(...splitVals) : 108;

    const showCutline = (sortCol === defaultSort && sortDir === "desc") || (sortCol === "rank" && sortDir === "asc");

    const tbody = document.getElementById("rankings-tbody");
    tbody.innerHTML = teams
      .map((t, idx) => {
        const isCut = showCutline && bundle.mode !== "playoffs" && idx === 7;
        const clickCls = hasDepth ? "clickable" : "";
        const hint = hasDepth ? `<span class="club-inspect-hint">Depth chart &rarr;</span>` : "";

        if (bundle.mode === "preseason") {
          const adjCls = t.roster_adj > 0.05 ? "delta-pos" : t.roster_adj < -0.05 ? "delta-neg" : "delta-flat";
          const eloChg = getEloChange(t);
          const eloChgCls = eloChg > 0.05 ? "delta-pos" : eloChg < -0.05 ? "delta-neg" : "delta-flat";
          const eloChgTip = eloChg != null
            ? `Change from end of ${bundle.season - 1}: ${fmtNum(eloChg, 1, true)} pts (${fmtNum(t.end_disp, 1)} → ${fmtNum(t.ovr_disp, 1)})`
            : "";
          const retPct = Math.max(0, Math.min(100, (t.continuity_pct ?? 0) * 100));
          const rawRetTxt = t.raw_continuity_pct != null ? fmtPct(t.raw_continuity_pct, 0) : fmtPct(t.continuity_pct, 0);
          const contTip = `Returning core: ${fmtPct(t.continuity_pct, 0)} (${rawRetTxt} of ${bundle.season - 1} minutes returning)`;
          const adjTip =
            t.anchor_disp != null && t.inc_disp != null
              ? `Roster adjustment: ${fmtNum(t.roster_adj, 1, true)} pts (Roster talent: ${fmtNum(t.anchor_disp, 1, true)} · Offseason additions: ${fmtNum(t.inc_disp, 1, true)})`
              : `Roster adjustment: ${fmtNum(t.roster_adj, 1, true)} pts`;
          return `
            <tr class="${clickCls} ${isCut ? "cutline-row" : ""}" data-club="${esc(t.team)}">
              <td class="col-left rank-cell">${idx + 1}</td>
              <td class="col-left"><div class="club-cell"><img class="club-logo" src="${esc(t.logo)}" alt="" loading="lazy" /><span>${esc(t.team)}</span>${hint}</div></td>
              <td class="mono">${fmtNum(t.end_disp, 1)}</td>
              <td class="mono" title="${esc(contTip)}"><span class="bar-cell"><span class="mini-bar-track"><span class="mini-bar-fill" style="width:${retPct.toFixed(0)}%"></span></span>${fmtPct(t.continuity_pct, 0)}</span></td>
              <td class="mono ${adjCls}" title="${esc(adjTip)}">${fmtNum(t.roster_adj, 1, true)}</td>
              <td class="heat-cell col-group-start" style="${scaleHeat(t.off_disp, minSplit, maxSplit, "blue-soft")}">${fmtNum(t.off_disp, 1)}</td>
              <td class="heat-cell" style="${scaleHeat(t.def_disp, minSplit, maxSplit, "blue-soft")}">${fmtNum(t.def_disp, 1)}</td>
              <td class="heat-cell heat-cell--hero col-group-start" style="${scaleHeat(t.ovr_disp, minOvr, maxOvr, "yellow")}">${fmtNum(t.ovr_disp, 1)}</td>
              <td class="mono ${eloChgCls}" title="${esc(eloChgTip)}">${fmtNum(eloChg, 1, true)}</td>
            </tr>`;
        }

        if (bundle.mode === "regular_season") {
          const chgCls = t.pts_change > 0.05 ? "delta-pos" : t.pts_change < -0.05 ? "delta-neg" : "delta-flat";
          return `
            <tr class="${clickCls} ${isCut ? "cutline-row" : ""}" data-club="${esc(t.team)}">
              <td class="col-left rank-cell">${idx + 1}</td>
              <td class="col-left"><div class="club-cell"><img class="club-logo" src="${esc(t.logo)}" alt="" loading="lazy" /><span>${esc(t.team)}</span></div></td>
              <td class="heat-cell col-group-start" style="${scaleHeat(t.off_disp, minSplit, maxSplit, "blue-soft")}">${fmtNum(t.off_disp, 1)}</td>
              <td class="heat-cell" style="${scaleHeat(t.def_disp, minSplit, maxSplit, "blue-soft")}">${fmtNum(t.def_disp, 1)}</td>
              <td class="mono col-group-start" style="font-weight:700">${fmtNum(t.points, 1)}</td>
              <td class="mono ${chgCls}">${fmtNum(t.pts_change, 1, true)}</td>
              <td class="mono">${fmtNum(t.avg_GD, 1, true)}</td>
              <td class="heat-cell col-group-start" style="${scaleHeat(t.playoff_prob, 0, 1, "prob-yellow")}">${fmtPct(t.playoff_prob, 1)}</td>
              <td class="heat-cell" style="${scaleHeat(t.home_field_prob, 0, 1, "prob-blue")}">${fmtPct(t.home_field_prob, 1)}</td>
              <td class="heat-cell" style="${scaleHeat(t.shield, 0, 1, "prob-blue")}">${fmtPct(t.shield, 1)}</td>
              <td class="heat-cell heat-cell--hero" style="${scaleHeat(t.champion, 0, 1, "prob-yellow")}">${fmtPct(t.champion, 1)}</td>
            </tr>`;
        }

        return `
          <tr class="${clickCls}" data-club="${esc(t.team)}">
            <td class="col-left rank-cell">#${t.seed}</td>
            <td class="col-left"><div class="club-cell"><img class="club-logo" src="${esc(t.logo)}" alt="" loading="lazy" /><span>${esc(t.team)}</span></div></td>
            <td class="heat-cell col-group-start" style="${scaleHeat(t.off_disp, minSplit, maxSplit, "blue-soft")}">${fmtNum(t.off_disp, 1)}</td>
            <td class="heat-cell" style="${scaleHeat(t.def_disp, minSplit, maxSplit, "blue-soft")}">${fmtNum(t.def_disp, 1)}</td>
            <td class="heat-cell col-group-start" style="${scaleHeat(t.semi_prob, 0, 1, "prob-blue")}">${fmtPct(t.semi_prob, 1)}</td>
            <td class="heat-cell" style="${scaleHeat(t.final_prob, 0, 1, "prob-blue")}">${fmtPct(t.final_prob, 1)}</td>
            <td class="heat-cell heat-cell--hero" style="${scaleHeat(t.champ_prob, 0, 1, "prob-yellow")}">${fmtPct(t.champ_prob, 1)}</td>
          </tr>`;
      })
      .join("");

    if (hasDepth) {
      tbody.querySelectorAll("tr.clickable").forEach((tr) => {
        tr.addEventListener("click", () => openClubDrawer(tr.dataset.club));
      });
    }

    const footnoteRight = isPrimary
      ? `<span class="mono" title="${esc(utcRaw ? `Exact model build: ${utcRaw}` : "")}">Updated ${esc(updatedLabel)}</span>`
      : `<span class="mono">Snapshot: ${esc(fmtHumanDate(bundle.as_of_date))}</span>`;

    document.getElementById("rankings-footnote").innerHTML =
      bundle.mode === "preseason"
        ? `<span>100.0 = league average. Blends ${bundle.season - 1} ratings with projected ${bundle.season} rosters and offseason moves.</span>${footnoteRight}`
        : `<span>100.0 = league average. Based on 10,000 season simulations from expected goals and match results.</span>${footnoteRight}`;
  }

  function renderMatchOddsAndSOS(bundle) {
    const oddsCard = document.getElementById("match-odds-card");
    const oddsGrid = document.getElementById("match-odds-grid");
    const odds = bundle.match_odds || [];

    if (odds.length > 0 && bundle.mode === "regular_season") {
      oddsCard.hidden = false;
      document.getElementById("match-odds-title").textContent = `Upcoming Match Odds (${odds.length})`;
      oddsGrid.innerHTML = odds
        .map((m) => {
          const hp = (m.Prob_Home * 100).toFixed(1);
          const dp = (m.Prob_Draw * 100).toFixed(1);
          const ap = (m.Prob_Away * 100).toFixed(1);
          return `
            <div class="match-card">
              <div class="match-card-meta">
                <span>Matchweek ${esc(m.matchday ?? "—")} · ${fmtHumanDate(m.game_date)}</span>
                <span>Proj. Goals</span>
              </div>
              <div class="match-teams-row">
                <div class="match-side"><img src="${esc(logoFor(m.Home))}" alt="" /><span>${esc(m.Home)}</span></div>
                <div class="match-xg-badge">${fmtNum(m.E_GH, 2)} – ${fmtNum(m.E_GA, 2)}</div>
                <div class="match-side away"><span>${esc(m.Away)}</span><img src="${esc(logoFor(m.Away))}" alt="" /></div>
              </div>
              <div class="prob-bar-3way" aria-label="Home ${hp}%, Draw ${dp}%, Away ${ap}%">
                <div class="prob-seg-home" style="width:${hp}%"></div>
                <div class="prob-seg-draw" style="width:${dp}%"></div>
                <div class="prob-seg-away" style="width:${ap}%"></div>
              </div>
              <div class="match-odds-nums">
                <span>H: <strong>${hp}%</strong> (${esc(m.ML_Home)})</span>
                <span>D: <strong>${dp}%</strong> (${esc(m.ML_Draw)})</span>
                <span>A: <strong>${ap}%</strong> (${esc(m.ML_Away)})</span>
              </div>
            </div>`;
        })
        .join("");
    } else {
      oddsCard.hidden = true;
    }

    const sosCard = document.getElementById("sos-card");
    const sosBody = document.getElementById("sos-tbody");
    const sos = bundle.sos || [];
    if (sos.length > 0) {
      sosCard.hidden = false;
      sosBody.innerHTML = sos
        .map(
          (s) => `
          <tr>
            <td class="col-left"><div class="club-cell"><img class="club-logo" src="${esc(logoFor(s.Team))}" alt="" loading="lazy" /><span>${esc(s.Team)}</span></div></td>
            <td class="mono">${s.games_played ?? "—"}</td>
            <td class="mono">${s.games_remaining ?? "—"}</td>
            <td class="mono">${fmtNum(s.avg_played, 2)}</td>
            <td class="mono">#${s.rank_played ?? "—"}</td>
            <td class="mono" style="font-weight:700">${fmtNum(s.avg_unplayed_all, 2)}</td>
            <td class="mono">#${s.rank_unplayed_all ?? "—"}</td>
            <td class="mono">${fmtNum(s.avg_unplayed_next5, 2)}</td>
          </tr>`
        )
        .join("");
    } else {
      sosCard.hidden = true;
    }
  }

  /* ---------- View 2: Interactive SVG Elo Landscape ---------- */

  function renderLandscape() {
    const bundle = currentBundle();
    const teams = bundle.teams || [];
    if (!teams.length) return;

    const svg = document.getElementById("landscape-svg");
    const W = 960, H = 560;
    const pad = { top: 34, right: 44, bottom: 54, left: 66 };
    const plotW = W - pad.left - pad.right;
    const plotH = H - pad.top - pad.bottom;

    const defs = teams.map((t) => t.def_disp);
    const offs = teams.map((t) => t.off_disp);
    const minX = Math.floor(Math.min(...defs, 96) - 1.2);
    const maxX = Math.ceil(Math.max(...defs, 104) + 1.2);
    const minY = Math.floor(Math.min(...offs, 94) - 1.2);
    const maxY = Math.ceil(Math.max(...offs, 106) + 1.2);

    const sx = (v) => pad.left + ((v - minX) / (maxX - minX)) * plotW;
    const sy = (v) => pad.top + (1 - (v - minY) / (maxY - minY)) * plotH;

    const avgX = 100.0, avgY = 100.0;
    const cxAvg = sx(avgX), cyAvg = sy(avgY);

    let html = "";

    // Subtle quadrant backgrounds
    html += `<rect x="${cxAvg}" y="${pad.top}" width="${pad.left + plotW - cxAvg}" height="${cyAvg - pad.top}" fill="#EEF4F9" />`;
    html += `<rect x="${pad.left}" y="${cyAvg}" width="${cxAvg - pad.left}" height="${pad.top + plotH - cyAvg}" fill="#FDF2F2" />`;

    // Gridlines
    for (let x = Math.ceil(minX); x <= Math.floor(maxX); x += 2) {
      const px = sx(x);
      html += `<line x1="${px}" y1="${pad.top}" x2="${px}" y2="${pad.top + plotH}" stroke="#ECE9E0" stroke-width="1" />`;
      html += `<text x="${px}" y="${pad.top + plotH + 20}" text-anchor="middle" font-family="IBM Plex Mono, monospace" font-size="11" fill="#656F7A">${x}</text>`;
    }
    for (let y = Math.ceil(minY); y <= Math.floor(maxY); y += 2) {
      const py = sy(y);
      html += `<line x1="${pad.left}" y1="${py}" x2="${pad.left + plotW}" y2="${py}" stroke="#ECE9E0" stroke-width="1" />`;
      html += `<text x="${pad.left - 12}" y="${py + 4}" text-anchor="end" font-family="IBM Plex Mono, monospace" font-size="11" fill="#656F7A">${y}</text>`;
    }

    // Plot border & dashed mean axes
    html += `<rect x="${pad.left}" y="${pad.top}" width="${plotW}" height="${plotH}" fill="none" stroke="#D5D0C5" stroke-width="1" />`;
    html += `<line x1="${cxAvg}" y1="${pad.top}" x2="${cxAvg}" y2="${pad.top + plotH}" stroke="#8C959F" stroke-width="1.3" stroke-dasharray="5,5" />`;
    html += `<line x1="${pad.left}" y1="${cyAvg}" x2="${pad.left + plotW}" y2="${cyAvg}" stroke="#8C959F" stroke-width="1.3" stroke-dasharray="5,5" />`;

    // Quadrant labels
    html += `<text x="${pad.left + plotW - 12}" y="${pad.top + 22}" text-anchor="end" font-family="IBM Plex Mono, monospace" font-size="11" font-weight="600" fill="#2B618C">ELITE (OFF + DEF)</text>`;
    html += `<text x="${pad.left + 12}" y="${pad.top + 22}" text-anchor="start" font-family="IBM Plex Mono, monospace" font-size="11" font-weight="600" fill="#656F7A">STRONG ATTACK</text>`;
    html += `<text x="${pad.left + plotW - 12}" y="${pad.top + plotH - 12}" text-anchor="end" font-family="IBM Plex Mono, monospace" font-size="11" font-weight="600" fill="#656F7A">STRONG DEFENSE</text>`;
    html += `<text x="${pad.left + 12}" y="${pad.top + plotH - 12}" text-anchor="start" font-family="IBM Plex Mono, monospace" font-size="11" font-weight="600" fill="#B42318">REBUILDING</text>`;

    // Axis titles
    html += `<text x="${pad.left + plotW / 2}" y="${H - 12}" text-anchor="middle" font-family="Plus Jakarta Sans, sans-serif" font-size="12.5" font-weight="600" fill="#3E4650">Defense Rating (Higher = Better)</text>`;
    html += `<text x="18" y="${pad.top + plotH / 2}" text-anchor="middle" font-family="Plus Jakarta Sans, sans-serif" font-size="12.5" font-weight="600" fill="#3E4650" transform="rotate(-90 18 ${pad.top + plotH / 2})">Offense Rating (Higher = Better)</text>`;

    // Club nodes with smart label offsets to prevent overlap
    const placed = [];
    const sorted = [...teams].sort((a, b) => b.ovr_disp - a.ovr_disp);
    const shortName = (n) => {
      if (n === "Bay FC") return "Bay FC";
      return n.replace(" FC", "").replace("NJ/NY ", "").replace("North Carolina ", "NC ").replace("Kansas City ", "KC ").replace("San Diego ", "SD ");
    };

    for (const t of sorted) {
      const cx = sx(t.def_disp);
      const cy = sy(t.off_disp);
      let dy = cy < pad.top + 56 ? 27 : -21;
      for (const p of placed) {
        if (Math.abs(p.x - cx) < 78 && Math.abs(p.y - (cy + dy)) < 17) {
          dy = dy < 0 ? 27 : -21;
        }
      }
      placed.push({ x: cx, y: cy + dy });

      html += `
        <g class="landscape-node" data-club="${esc(t.team)}" style="cursor:pointer">
          <circle cx="${cx}" cy="${cy}" r="16" fill="#FFFFFF" stroke="#C5C0B4" stroke-width="1.4" />
          <image href="${esc(t.logo)}" x="${cx - 12}" y="${cy - 12}" width="24" height="24" />
          <text x="${cx}" y="${cy + dy}" text-anchor="middle" font-family="Plus Jakarta Sans, sans-serif" font-size="11" font-weight="600" fill="#14171A" stroke="#FFFFFF" stroke-width="3" paint-order="stroke">${esc(shortName(t.team))}</text>
        </g>`;
    }

    svg.innerHTML = html;

    const tt = document.getElementById("landscape-tooltip");
    const hasDepth = bundle.depth_charts && Object.keys(bundle.depth_charts).length > 0;

    svg.querySelectorAll(".landscape-node").forEach((node) => {
      const clubName = node.dataset.club;
      const t = teams.find((x) => x.team === clubName);
      node.addEventListener("mouseenter", () => {
        tt.innerHTML = `
          <div class="tt-title">#${t.rank} ${esc(t.team)}</div>
          <div class="tt-grid">
            <span class="tt-k">Overall</span><span class="tt-v">${fmtNum(t.ovr_disp, 1)}</span>
            <span class="tt-k">Offense</span><span class="tt-v">${fmtNum(t.off_disp, 1)}</span>
            <span class="tt-k">Defense</span><span class="tt-v">${fmtNum(t.def_disp, 1)}</span>
            ${
              bundle.mode === "preseason"
                ? `<span class="tt-k">vs ${bundle.season - 1}</span><span class="tt-v">${fmtNum(getEloChange(t), 1, true)}</span>
                   <span class="tt-k">Continuity</span><span class="tt-v">${fmtPct(t.continuity_pct, 0)}</span>
                   <span class="tt-k">Roster Adj</span><span class="tt-v">${fmtNum(t.roster_adj, 1, true)}</span>`
                : `<span class="tt-k">Proj. Points</span><span class="tt-v">${fmtNum(t.points, 1)}</span>
                   <span class="tt-k">Title Odds</span><span class="tt-v">${fmtPct(t.champion, 1)}</span>`
            }
          </div>`;
        tt.classList.add("visible");
      });
      node.addEventListener("mousemove", (e) => {
        tt.style.left = `${Math.min(window.innerWidth - 220, e.clientX + 14)}px`;
        tt.style.top = `${Math.max(10, e.clientY - 24)}px`;
      });
      node.addEventListener("mouseleave", () => tt.classList.remove("visible"));
      if (hasDepth) {
        node.addEventListener("click", () => {
          tt.classList.remove("visible");
          openClubDrawer(clubName);
        });
      }
    });
  }

  /* ---------- View 3: Live Dixon-Coles Matchup Simulator ---------- */

  function populateSimulatorDropdowns() {
    const teams = [...(currentBundle().teams || [])].sort((a, b) => a.team.localeCompare(b.team));
    const selA = document.getElementById("sim-team-a");
    const selB = document.getElementById("sim-team-b");
    const prevA = selA.value;
    const prevB = selB.value;

    const opts = teams.map((t) => `<option value="${esc(t.team)}">${esc(t.team)} (${fmtNum(t.ovr_disp, 1)})</option>`).join("");
    selA.innerHTML = opts;
    selB.innerHTML = opts;

    const ranked = [...teams].sort((a, b) => b.b_Elo - a.b_Elo);
    selA.value = teams.some((t) => t.team === prevA) ? prevA : ranked[0]?.team || "";
    selB.value = teams.some((t) => t.team === prevB) ? prevB : ranked[1]?.team || "";
    renderSimulatorOutput();
  }

  function renderSimulatorOutput() {
    const teams = currentBundle().teams || [];
    const nameA = document.getElementById("sim-team-a").value;
    const nameB = document.getElementById("sim-team-b").value;
    const venue = document.getElementById("sim-venue").value;
    const format = document.getElementById("sim-format").value;

    const teamA = teams.find((t) => t.team === nameA);
    const teamB = teams.find((t) => t.team === nameB);
    if (!teamA || !teamB) return;

    const res = evaluateMatch(teamA, teamB, venue, state.data.model_params);
    const pA = (res.pA90 * 100).toFixed(1);
    const pD = (res.pD90 * 100).toFixed(1);
    const pB = (res.pB90 * 100).toFixed(1);

    // Build 5x5 exact scoreline grid (0..4 x 0..4) & find Top 3
    const cells = [];
    for (let i = 0; i <= 4; i++) {
      for (let j = 0; j <= 4; j++) {
        cells.push({ i, j, prob: res.mat90[i][j] });
      }
    }
    const top3Thresh = [...cells].sort((a, b) => b.prob - a.prob)[2].prob;
    const maxP = Math.max(...cells.map((c) => c.prob));

    let hmHtml = `<div class="hm-axis"></div>`;
    for (let j = 0; j <= 4; j++) hmHtml += `<div class="hm-axis">${j}</div>`;

    for (let i = 4; i >= 0; i--) {
      hmHtml += `<div class="hm-axis">${i}</div>`;
      for (let j = 0; j <= 4; j++) {
        const p = res.mat90[i][j];
        const isTop3 = p >= top3Thresh - 1e-9;
        const t = maxP > 0 ? p / maxP : 0;
        const bg = t < 0.5 ? lerpColor("#FAF9F6", "#F7C97E", t * 2) : lerpColor("#F7C97E", "#C85A17", (t - 0.5) * 2);
        const fg = t > 0.68 ? "#FFFFFF" : "#14171A";
        const tag = i === j && format === "knockout" ? " ET" : "";
        hmHtml += `
          <div class="hm-cell ${isTop3 ? "top3" : ""}" style="background:${bg};color:${fg}">
            <div class="hm-score">${i}–${j}${tag}</div>
            <div class="hm-prob">${(p * 100).toFixed(1)}%</div>
          </div>`;
      }
    }

    const venueTag =
      venue === "home_a" ? `${teamA.team} Home` : venue === "home_b" ? `${teamB.team} Home` : "Neutral Site";

    const knockoutHtml =
      format === "knockout"
        ? `
        <div class="knockout-panel">
          <div class="knockout-title">Odds to Advance (incl. ET &amp; PKs)</div>
          <div class="adv-grid">
            <div class="adv-box">
              <div class="adv-team">${esc(teamA.team)}</div>
              <div class="adv-num"><strong>${fmtPct(res.pAdvA, 1)}</strong><span>${probToAmerican(res.pAdvA)}</span></div>
            </div>
            <div class="adv-box">
              <div class="adv-team">${esc(teamB.team)}</div>
              <div class="adv-num"><strong>${fmtPct(res.pAdvB, 1)}</strong><span>${probToAmerican(res.pAdvB)}</span></div>
            </div>
          </div>
          <div class="et-pk-row">
            <span>Club A in ET: <strong>${fmtPct(res.pWinET_A, 1)}</strong></span>
            <span>Penalties: <strong>${fmtPct(res.pPK, 1)}</strong></span>
            <span>Club B in ET: <strong>${fmtPct(res.pWinET_B, 1)}</strong></span>
          </div>
        </div>`
        : "";

    document.getElementById("sim-body").innerHTML = `
      <div>
        <div class="sim-matchup-banner">
          <div class="sim-club-box">
            <img src="${esc(teamA.logo)}" alt="" />
            <div class="sim-club-name">${esc(teamA.team)}</div>
            <div class="sim-club-elo">Off ${fmtNum(teamA.off_disp, 1)} · Def ${fmtNum(teamA.def_disp, 1)}</div>
          </div>
          <div class="sim-xg-center">
            <div class="sim-xg-score">${fmtNum(res.eGa, 2)} – ${fmtNum(res.eGb, 2)}</div>
            <div class="sim-xg-sub">Projected Goals · ${esc(venueTag)}</div>
          </div>
          <div class="sim-club-box">
            <img src="${esc(teamB.logo)}" alt="" />
            <div class="sim-club-name">${esc(teamB.team)}</div>
            <div class="sim-club-elo">Off ${fmtNum(teamB.off_disp, 1)} · Def ${fmtNum(teamB.def_disp, 1)}</div>
          </div>
        </div>

        <div class="prob-bar-3way" style="height:12px;margin-bottom:14px;">
          <div class="prob-seg-home" style="width:${pA}%"></div>
          <div class="prob-seg-draw" style="width:${pD}%"></div>
          <div class="prob-seg-away" style="width:${pB}%"></div>
        </div>

        <div class="sim-outcome-cards">
          <div class="outcome-box home-accent">
            <div class="outcome-lbl">${esc(teamA.team)}${format === "knockout" ? " (90m)" : ""}</div>
            <div class="outcome-pct">${pA}%</div>
            <div class="outcome-ml">Odds ${probToAmerican(res.pA90)}</div>
          </div>
          <div class="outcome-box draw-accent">
            <div class="outcome-lbl">${format === "knockout" ? "Draw (To ET)" : "Draw"}</div>
            <div class="outcome-pct">${pD}%</div>
            <div class="outcome-ml">Odds ${probToAmerican(res.pD90)}</div>
          </div>
          <div class="outcome-box away-accent">
            <div class="outcome-lbl">${esc(teamB.team)}${format === "knockout" ? " (90m)" : ""}</div>
            <div class="outcome-pct">${pB}%</div>
            <div class="outcome-ml">Odds ${probToAmerican(res.pB90)}</div>
          </div>
        </div>

        ${knockoutHtml}
      </div>

      <div>
        <div class="heatmap-heading">
          <span>Likely Scorelines (90 min)</span>
          <span>Top 3 highlighted</span>
        </div>
        <div class="heatmap-grid">${hmHtml}</div>
        <div class="hm-axis-title">Rows: ${esc(teamA.team)} Goals · Columns: ${esc(teamB.team)} Goals</div>
      </div>
    `;
  }

  /* ---------- View 4: Offseason Moves Tracker ---------- */

  const MOVE_TYPE_ORDER = {
    NWSL_TRANSFER: 0,
    INTL_TRANSFER: 1,
    COLLEGE: 2,
    SEI_RETURN: 3,
    LOAN_IN: 4,
    ROLE_OVERRIDE: 5,
    LOAN_OUT: 6,
    SEI_OUT: 7,
    DEPARTURE: 8,
  };

  const MOVES_TABLE_COLS = [
    { key: "move_date", label: "Date", align: "left", defaultDir: "desc", tip: "Date of official announcement or roster update" },
    { key: "player_name", label: "Player", align: "left", defaultDir: "asc" },
    { key: "move_type", label: "Move", align: "left", defaultDir: "asc" },
    { key: "from_team", label: "From", align: "left", defaultDir: "asc" },
    { key: "to_team", label: "To", align: "left", defaultDir: "asc" },
    { key: "position", label: "Pos", align: "right", defaultDir: "asc" },
    { key: "asa_last_min", label: "2026 Min", align: "right", defaultDir: "desc" },
    { key: "asa_rating_g96", label: "g+/96", align: "right", defaultDir: "desc", tip: "Goals Added per 96 minutes (0.000 = league average)" },
    { key: null, label: "Notes", align: "left" },
  ];

  function getMoveSortValue(m, col) {
    if (col === "move_date") return extractMoveDate(m);
    if (col === "move_type") return MOVE_TYPE_ORDER[m.move_type] ?? (m.move_type ? 99 : null);
    if (col === "position") return (m.position || m.asa_pos || "").trim();
    if (col === "asa_last_min" || col === "asa_rating_g96") {
      const v = m[col];
      return v == null || v === "" || Number.isNaN(Number(v)) ? null : Number(v);
    }
    return String(m[col] ?? "").trim();
  }

  function isMissingMoveVal(val) {
    return val == null || val === "" || (typeof val === "number" && Number.isNaN(val));
  }

  function sortMoves(list, col, dir = "desc") {
    const mult = dir === "asc" ? 1 : -1;
    return [...list].sort((a, b) => {
      const av = getMoveSortValue(a, col);
      const bv = getMoveSortValue(b, col);
      const aMiss = isMissingMoveVal(av);
      const bMiss = isMissingMoveVal(bv);
      if (aMiss !== bMiss) return aMiss ? 1 : -1;

      let cmp = 0;
      if (!aMiss && !bMiss) {
        if (typeof av === "number" && typeof bv === "number") {
          cmp = (av - bv) * mult;
        } else {
          cmp = String(av).localeCompare(String(bv)) * mult;
        }
      }
      if (cmp !== 0) return cmp;

      const da = extractMoveDate(a);
      const db = extractMoveDate(b);
      if (da !== db) {
        if (!da) return 1;
        if (!db) return -1;
        return db.localeCompare(da);
      }
      if (col === "move_date") {
        const ta = MOVE_TYPE_ORDER[a.move_type] ?? 99;
        const tb = MOVE_TYPE_ORDER[b.move_type] ?? 99;
        if (ta !== tb) return ta - tb;
        const ca = a.to_team || a.from_team || "";
        const cb = b.to_team || b.from_team || "";
        const cc = ca.localeCompare(cb);
        if (cc !== 0) return cc;
      } else if (col === "move_type") {
        const ca = a.to_team || a.from_team || "";
        const cb = b.to_team || b.from_team || "";
        const cc = ca.localeCompare(cb);
        if (cc !== 0) return cc;
      }
      return String(a.player_name || "").localeCompare(String(b.player_name || ""));
    });
  }

  function moveBadge(mtype) {
    const map = {
      NWSL_TRANSFER: ["NWSL Transfer", "badge-transfer"],
      INTL_TRANSFER: ["Intl Signing", "badge-intl"],
      COLLEGE:       ["College / U-18", "badge-college"],
      SEI_RETURN:    ["SEI Return", "badge-sei-ret"],
      LOAN_IN:       ["Loan Return", "badge-loan-in"],
      DEPARTURE:     ["Departure", "badge-departure"],
      SEI_OUT:       ["SEI Out", "badge-sei-out"],
      LOAN_OUT:      ["Loan Out", "badge-loan-out"],
      ROLE_OVERRIDE: ["Role Override", "badge-pos"],
    };
    const [lbl, cls] = map[mtype] || [mtype, "badge-pos"];
    return `<span class="badge ${cls}">${esc(lbl)}</span>`;
  }

  function initMovesFilters() {
    const moves = primaryMovesBundle().moves || [];
    document.getElementById("moves-count-badge").textContent = moves.length;

    const clubSet = new Set();
    (primaryMovesBundle().teams || []).forEach((t) => clubSet.add(t.team));
    const clubSel = document.getElementById("moves-club-filter");
    clubSel.innerHTML = `<option value="ALL">All 16 Clubs</option>` +
      [...clubSet].sort().map((c) => `<option value="${esc(c)}">${esc(c)}</option>`).join("");

    const types = [
      ["ALL", "All"],
      ["NWSL_TRANSFER", "Transfers"],
      ["INTL_TRANSFER", "International"],
      ["COLLEGE", "College"],
      ["SEI_RETURN", "SEI Return"],
      ["SEI_OUT", "SEI Out"],
      ["LOAN", "Loans"],
      ["DEPARTURE", "Departures"],
    ];
    const pillWrap = document.getElementById("moves-type-pills");
    pillWrap.innerHTML = types
      .map(([k, lbl]) => `<button type="button" class="filter-pill ${state.movesFilter.type === k ? "active" : ""}" data-type="${k}">${lbl}</button>`)
      .join("");

    pillWrap.querySelectorAll(".filter-pill").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.movesFilter.type = btn.dataset.type;
        pillWrap.querySelectorAll(".filter-pill").forEach((b) => b.classList.toggle("active", b === btn));
        renderMovesTable();
      });
    });
  }

  function renderMovesTable() {
    const moves = primaryMovesBundle().moves || [];
    const { q, club, type } = state.movesFilter;

    const sortSel = document.getElementById("moves-sort-select");
    if (sortSel) {
      sortSel.querySelectorAll('option[data-custom="1"]').forEach((opt) => opt.remove());
      const val = `${state.movesSortCol}:${state.movesSortDir}`;
      if ([...sortSel.options].some((o) => o.value === val)) {
        sortSel.value = val;
      } else {
        const colMeta = MOVES_TABLE_COLS.find((c) => c.key === state.movesSortCol);
        const dirLbl = state.movesSortDir === "asc" ? "A–Z / Low–High" : "High–Low / Z–A";
        const opt = document.createElement("option");
        opt.value = val;
        opt.dataset.custom = "1";
        opt.textContent = `Sort: ${colMeta ? colMeta.label : state.movesSortCol} (${dirLbl})`;
        sortSel.appendChild(opt);
        sortSel.value = val;
      }
    }

    const thead = document.getElementById("moves-thead");
    thead.innerHTML = `<tr>${MOVES_TABLE_COLS.map((c) => {
      if (!c.key) {
        const cls = c.align === "left" ? "col-left" : "";
        return `<th class="${cls}">${esc(c.label)}</th>`;
      }
      const isSorted = c.key === state.movesSortCol;
      const arrow = isSorted ? (state.movesSortDir === "asc" ? "&#9650;" : "&#9660;") : "&#8597;";
      const cls = [
        "sortable",
        c.align === "left" ? "col-left" : "",
        isSorted ? "sorted" : "",
      ].filter(Boolean).join(" ");
      const tipAttr = c.tip ? ` title="${esc(c.tip)}"` : "";
      return `<th class="${cls}" data-col="${c.key}"${tipAttr}>${esc(c.label)}<span class="sort-ind">${arrow}</span></th>`;
    }).join("")}</tr>`;

    thead.querySelectorAll("th.sortable").forEach((th) => {
      th.addEventListener("click", () => {
        const key = th.dataset.col;
        if (state.movesSortCol === key) {
          state.movesSortDir = state.movesSortDir === "desc" ? "asc" : "desc";
        } else {
          const def = MOVES_TABLE_COLS.find((c) => c.key === key)?.defaultDir || "desc";
          state.movesSortCol = key;
          state.movesSortDir = def;
        }
        renderMovesTable();
      });
    });

    const filtered = moves.filter((m) => {
      if (club !== "ALL" && m.from_team !== club && m.to_team !== club) return false;
      if (type === "LOAN") {
        if (m.move_type !== "LOAN_IN" && m.move_type !== "LOAN_OUT") return false;
      } else if (type !== "ALL" && m.move_type !== type) {
        return false;
      }
      if (q) {
        const isoD = extractMoveDate(m);
        const hay = `${isoD} ${fmtShortDate(isoD)} ${m.player_name || ""} ${m.from_team || ""} ${m.to_team || ""} ${m.notes || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    const latestMoveDate = moves.reduce((best, m) => {
      const d = extractMoveDate(m);
      return d && d > best ? d : best;
    }, "");

    document.getElementById("moves-shown-count").textContent =
      `${filtered.length} of ${moves.length} moves${latestMoveDate ? ` · Latest ${fmtShortDate(latestMoveDate)}` : ""}`;

    const tbody = document.getElementById("moves-tbody");
    if (!filtered.length) {
      tbody.innerHTML = `<tr><td colspan="9" class="col-left" style="padding:24px;color:var(--ink-muted);">No tracked moves match the current filters.</td></tr>`;
      return;
    }

    const sorted = sortMoves(filtered, state.movesSortCol, state.movesSortDir);

    tbody.innerHTML = sorted
      .map((m) => {
        const isoDate = extractMoveDate(m);
        const cleanNotes = stripNoteDatePrefix(m.notes);
        const g96 = m.asa_rating_g96;
        const gCls = g96 > 0.01 ? "delta-pos" : g96 < -0.01 ? "delta-neg" : "delta-flat";
        return `
          <tr>
            <td class="col-left mono move-date-cell" title="${esc(isoDate || "Date not recorded")}">${esc(fmtShortDate(isoDate))}</td>
            <td class="col-left" style="font-weight:600">${esc(m.player_name)}</td>
            <td class="col-left">${moveBadge(m.move_type)}</td>
            <td class="col-left">${esc(m.from_team || "—")}</td>
            <td class="col-left">${esc(m.to_team || "—")}</td>
            <td><span class="badge badge-pos">${esc(m.position || m.asa_pos || "—")}</span></td>
            <td class="mono">${m.asa_last_min != null ? fmtInt(m.asa_last_min) : "—"}</td>
            <td class="mono ${gCls}">${g96 != null ? fmtNum(g96, 3, true) : "—"}</td>
            <td class="col-left notes-cell">${esc(cleanNotes)}</td>
          </tr>`;
      })
      .join("");
  }

  /* ---------- View 5: Methodology & Backtest ---------- */

  function renderMethodology() {
    const bt = state.data.backtest_summary;
    const mp = state.data.model_params;

    document.getElementById("cv-stat-grid").innerHTML = `
      <div class="cv-stat">
        <div class="cv-stat-k">Validation Scope</div>
        <div class="cv-stat-v">${bt.n_matches} matches</div>
        <div class="cv-stat-s">${esc(bt.seasons)} · Beats baseline in ${esc(bt.folds_beaten)}</div>
      </div>
      <div class="cv-stat">
        <div class="cv-stat-k">Scoreline NLL &amp; RPS</div>
        <div class="cv-stat-v">${bt.upgraded_nll.toFixed(4)} / ${bt.upgraded_rps.toFixed(4)}</div>
        <div class="cv-stat-s">Improved from ${bt.baseline_nll.toFixed(4)} / ${bt.baseline_rps.toFixed(4)} baseline</div>
      </div>
      <div class="cv-stat">
        <div class="cv-stat-k">Draw Rate Calibration</div>
        <div class="cv-stat-v">${fmtPct(bt.model_draw_pct, 1)} vs ${fmtPct(bt.actual_draw_pct, 1)}</div>
        <div class="cv-stat-s">Dixon-Coles (&rho; = +${mp.dc_rho.toFixed(2)}) matches NWSL draws</div>
      </div>
      <div class="cv-stat">
        <div class="cv-stat-k">Home / Away Scoring</div>
        <div class="cv-stat-v">${bt.model_home_g.toFixed(2)} / ${bt.model_away_g.toFixed(2)}</div>
        <div class="cv-stat-s">Actual 2022–2026: ${bt.actual_home_g.toFixed(2)} Home / ${bt.actual_away_g.toFixed(2)} Away</div>
      </div>
    `;

    const revO = mp.base_reversion_O ?? mp.season_reversion ?? 0.50;
    const revD = mp.base_reversion_D ?? mp.season_reversion ?? 0.30;
    const paramRows = [
      ["home_field", `${mp.home_field.toFixed(1)} (sym.)`, "Symmetric +15 Home / -15 Away Elo adjustment"],
      ["avg_goals", `${mp.avg_goals.toFixed(2)}`, "Baseline NWSL expected goals per club per match"],
      ["k_factor_xg / k_real", `${mp.k_factor_xg} / ${mp.k_factor_real}`, "Separate update speeds for xG vs. actual goals"],
      ["xg_weight / real_weight", `${(mp.xg_weight * 100).toFixed(0)}% / ${(mp.real_weight * 100).toFixed(0)}%`, "Blended rating composition"],
      ["resid_cap", `±${mp.resid_cap.toFixed(1)} goals`, "Winsorizes extreme blowout residuals"],
      ["dc_rho", `+${mp.dc_rho.toFixed(2)}`, "Dixon-Coles low-score correlation parameter"],
      ["base_reversion_O / D", `${(revO * 100).toFixed(0)}% / ${(revD * 100).toFixed(0)}% (slope ${(mp.cont_slope ?? 0.75).toFixed(2)})`, "Separate O/D reversion toward Talent-Anchor by Elo-aligned continuity"],
      ["anchor_O / D", `${(mp.anchor_O ?? 7.0).toFixed(1)} / ${(mp.anchor_D ?? 4.5).toFixed(1)}`, "Talent-Anchor prior Elo scale per centered Squad_O / Squad_D (convex blend)"],
      ["elo_per_inc_O / D", `${(mp.elo_per_inc_O ?? 2.5).toFixed(1)} / ${(mp.elo_per_inc_D ?? 1.5).toFixed(1)}`, "Counterfactual incremental g+ boost (new signings, SEI returns, increased min)"],
    ];

    document.getElementById("params-tbody").innerHTML = paramRows
      .map(
        ([k, v, desc]) => `
        <tr>
          <td class="col-left mono" style="font-weight:600;font-size:0.8rem">${esc(k)}</td>
          <td class="mono" style="font-weight:600">${esc(v)}</td>
          <td class="col-left" style="white-space:normal;font-size:0.82rem;color:var(--ink-secondary)">${esc(desc)}</td>
        </tr>`
      )
      .join("");
  }

  /* ---------- Club Depth Chart Slide-Over Drawer ---------- */

  function openClubDrawer(clubName) {
    const bundle = currentBundle();
    const club = (bundle.teams || []).find((t) => t.team === clubName);
    if (!club) return;

    state.drawerClub = clubName;
    state.drawerPosGroup = "ALL";

    document.getElementById("drawer-logo").src = club.logo;
    document.getElementById("drawer-club-name").textContent = club.team;
    const eloChg = bundle.mode === "preseason" ? getEloChange(club) : null;
    const chgNote = eloChg != null ? ` (${fmtNum(eloChg, 1, true)} vs ${bundle.season - 1})` : "";
    document.getElementById("drawer-club-sub").textContent =
      `#${club.rank} · Overall ${fmtNum(club.ovr_disp, 1)}${chgNote} · Off ${fmtNum(club.off_disp, 1)} / Def ${fmtNum(club.def_disp, 1)}`;

    renderDrawerBody(bundle, club);

    document.getElementById("drawer-backdrop").classList.add("open");
    document.getElementById("club-drawer").classList.add("open");
    document.getElementById("club-drawer").setAttribute("aria-hidden", "false");
  }

  function closeDrawer() {
    document.getElementById("drawer-backdrop").classList.remove("open");
    document.getElementById("club-drawer").classList.remove("open");
    document.getElementById("club-drawer").setAttribute("aria-hidden", "true");
    state.drawerClub = null;
  }

  function renderDrawerBody(bundle, club) {
    const dc = (bundle.depth_charts && bundle.depth_charts[club.team]) || [];
    const rawClubMoves = (bundle.moves || []).filter(
      (m) => m.from_team === club.team || m.to_team === club.team
    );
    const [dSortCol, dSortDir] =
      state.drawerMovesSort === "date_asc"
        ? ["move_date", "asc"]
        : state.drawerMovesSort === "type"
        ? ["move_type", "asc"]
        : ["move_date", "desc"];
    const clubMoves = sortMoves(rawClubMoves, dSortCol, dSortDir);

    const groups = ["ALL", "GK", "CB", "FB", "MID", "FWD"];
    const filteredDc = state.drawerPosGroup === "ALL" ? dc : dc.filter((p) => p.pos_group === state.drawerPosGroup);

    const adjCls = (club.roster_adj ?? 0) > 0.05 ? "delta-pos" : (club.roster_adj ?? 0) < -0.05 ? "delta-neg" : "delta-flat";

    const rawRetStr = club.raw_continuity_pct != null ? ` (${fmtPct(club.raw_continuity_pct, 0)} of total minutes)` : "";
    const contTip = `Share of key ${bundle.season - 1} talent returning${rawRetStr}`;
    const adjTip =
      club.anchor_disp != null && club.inc_disp != null
        ? `Roster talent: ${fmtNum(club.anchor_disp, 1, true)} · Offseason additions: ${fmtNum(club.inc_disp, 1, true)}`
        : "Rating impact from roster moves";
    const projTip = `Projected ${bundle.season} overall rating (100 = league average)`;

    const kpisHtml = `
      <div class="drawer-kpis">
        <div class="drawer-kpi"><div class="drawer-kpi-k">End ${bundle.season - 1}</div><div class="drawer-kpi-v">${fmtNum(club.end_disp, 1)}</div></div>
        <div class="drawer-kpi" title="${esc(contTip)}"><div class="drawer-kpi-k">Continuity</div><div class="drawer-kpi-v">${fmtPct(club.continuity_pct, 0)}</div></div>
        <div class="drawer-kpi" title="${esc(adjTip)}"><div class="drawer-kpi-k">Roster Adj</div><div class="drawer-kpi-v ${adjCls}">${fmtNum(club.roster_adj, 1, true)}</div></div>
        <div class="drawer-kpi" title="${esc(projTip)}"><div class="drawer-kpi-k">Proj ${bundle.season}</div><div class="drawer-kpi-v">${fmtNum(club.ovr_disp, 1)}</div></div>
      </div>`;

    const pillsHtml = `<div class="pos-pills">${groups
      .map((g) => `<button type="button" class="filter-pill ${state.drawerPosGroup === g ? "active" : ""}" data-pg="${g}">${g}</button>`)
      .join("")}</div>`;

    const dcRows = filteredDc
      .map((p) => {
        const gCls = p.rating_g96 > 0.01 ? "delta-pos" : p.rating_g96 < -0.01 ? "delta-neg" : "delta-flat";
        const statusBadge =
          p.rating_source === "Replacement"
            ? `<span class="badge badge-sei-out">Repl.</span>`
            : p.is_returning
            ? `<span class="badge badge-pos">Ret.</span>`
            : `<span class="badge badge-transfer">New</span>`;
        return `
          <tr>
            <td class="col-left" style="font-weight:600">${esc(p.player_name)}</td>
            <td><span class="badge badge-pos">${esc(p.position)}</span></td>
            <td>${statusBadge}</td>
            <td class="mono">${fmtInt(p.prior_team_min)}</td>
            <td class="mono" style="font-weight:700">${fmtInt(p.proj_min)}</td>
            <td class="mono ${gCls}">${fmtNum(p.rating_g96, 3, true)}</td>
          </tr>`;
      })
      .join("");

    const drawerSortHtml = clubMoves.length > 1
      ? `<div class="drawer-sort-group" role="group" aria-label="Sort club offseason moves">
           <button type="button" class="drawer-sort-btn ${state.drawerMovesSort === "date_desc" ? "active" : ""}" data-dsort="date_desc">Newest</button>
           <button type="button" class="drawer-sort-btn ${state.drawerMovesSort === "date_asc" ? "active" : ""}" data-dsort="date_asc">Oldest</button>
           <button type="button" class="drawer-sort-btn ${state.drawerMovesSort === "type" ? "active" : ""}" data-dsort="type">Type</button>
         </div>`
      : `<span>${clubMoves.length} total</span>`;

    const movesHtml = clubMoves.length
      ? `<div class="drawer-moves-list">${clubMoves
          .map((m) => {
            const isoDate = extractMoveDate(m);
            const cleanNotes = stripNoteDatePrefix(m.notes);
            return `
          <div class="drawer-move-item">
            <div class="drawer-move-top">
              <span>${esc(m.player_name)} <span class="badge badge-pos">${esc(m.position || m.asa_pos || "")}</span></span>
              <span class="drawer-move-badges">
                ${isoDate ? `<span class="drawer-move-date mono" title="${esc(isoDate)}">${esc(fmtShortDate(isoDate))}</span>` : ""}
                ${moveBadge(m.move_type)}
              </span>
            </div>
            <div class="drawer-move-note">
              ${m.from_team && m.to_team ? `${esc(m.from_team)} &rarr; ${esc(m.to_team)}${cleanNotes ? " · " : ""}` : ""}
              ${esc(cleanNotes)}
            </div>
          </div>`;
          })
          .join("")}</div>`
      : `<p style="font-size:0.84rem;color:var(--ink-muted)">No offseason moves recorded yet for ${esc(club.team)}.</p>`;

    const body = document.getElementById("drawer-body");
    body.innerHTML = `
      ${kpisHtml}
      <div class="drawer-section-title">
        <span>Projected ${bundle.season} Depth Chart</span>
        <span>${filteredDc.length} players</span>
      </div>
      ${pillsHtml}
      <div class="table-scroll" style="border:1px solid var(--border);border-radius:var(--radius-sm);">
        <table class="data-table">
          <thead>
            <tr>
              <th class="col-left">Player</th>
              <th>Pos</th>
              <th>Status</th>
              <th>2026 Min</th>
              <th>Proj Min</th>
              <th title="Goals Added per 96 minutes (0.000 = league average)">g+/96</th>
            </tr>
          </thead>
          <tbody>${dcRows}</tbody>
        </table>
      </div>
      <div class="drawer-section-title">
        <span>Offseason Moves (${clubMoves.length})</span>
        ${drawerSortHtml}
      </div>
      ${movesHtml}
    `;

    body.querySelectorAll(".pos-pills .filter-pill").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.drawerPosGroup = btn.dataset.pg;
        renderDrawerBody(bundle, club);
      });
    });

    body.querySelectorAll(".drawer-sort-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.drawerMovesSort = btn.dataset.dsort;
        renderDrawerBody(bundle, club);
      });
    });
  }

  /* ---------- Bootstrap ---------- */

  function renderAllActive() {
    const bundle = currentBundle();
    renderSummaryStrip(bundle);
    renderRankingsTable(bundle);
    renderMatchOddsAndSOS(bundle);
    populateSimulatorDropdowns();
    if (state.activeView === "landscape") renderLandscape();
  }

  async function init() {
    try {
      if (window.__EMBEDDED_MODEL_DATA__) {
        state.data = window.__EMBEDDED_MODEL_DATA__;
      } else {
        const resp = await fetch("data/model_data.json", { cache: "no-store" });
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        state.data = await resp.json();
      }

      bindGlobalEvents();
      updateSeasonButtons();
      renderAllActive();
      initMovesFilters();
      renderMovesTable();
      renderMethodology();

      const footerEl = document.getElementById("footer-updated");
      footerEl.textContent = state.data.generated_utc ? `Updated ${fmtUpdateTimestamp(state.data.generated_utc)}` : "";
      if (state.data.generated_utc) footerEl.title = fmtUtcRaw(state.data.generated_utc);
    } catch (err) {
      document.getElementById("as-of-meta").textContent = `Error loading model data: ${err.message}`;
    }
  }

  init();
})();
