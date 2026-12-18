(() => {
  "use strict";

  const PRACTICE_KEY_PREFIX = "tekken8_leo_prep_done_v1::";
  const LEGEND_OPEN_KEY = "tekken8_leo_legend_open_v1";
  const DEFAULT_QUICK_OPPONENTS = ["Heihachi", "Leroy", "Armor King", "Jun"];

  const state = {
    activeTab: "prep",
    health: null,
    prep: {
      opponent: "Heihachi",
      limit: 10,
      category: "all",
      quickFilter: "all",
      keyword: "",
      hidePracticed: false,
      data: null,
      selectedWavuId: null,
      selectedCategory: null,
      editorTags: [],
      playbackRate: 1.0,
      videoRequestId: 0,
    },
    matchups: {
      loaded: false,
      data: null,
    },
    cheatsheet: {
      loaded: false,
      data: null,
      filter: "all",
      maxDiff: 5,
      keyword: "",
    },
    replay: {
      loaded: false,
      isDemo: true,
      opponentFilter: "",
      data: null,
    },
  };

  // ---------- Helpers ----------
  function escapeHtml(value) {
    return String(value ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  function formatInlineCode(text) {
    return escapeHtml(text).replace(/`([^`]+)`/g, "<code>$1</code>");
  }

  function frameClass(onBlock) {
    if (onBlock === null || onBlock === undefined) return "";
    if (onBlock >= 1) return "frame-pos";
    if (onBlock <= -10) return "frame-neg-punish";
    return "frame-neg-safe";
  }

  function cueBadgeClass(cueText) {
    if (cueText.includes("아머기") || cueText.includes("레이지")) return "badge-armor";
    if (cueText.includes("히트 발동") || cueText.includes("히트 버스트") || cueText.includes("히트 스매시")) {
      return "badge-heat";
    }
    if (cueText.includes("호밍")) return "badge-homing";
    if (cueText.includes("가드 브레이크")) return "badge-gb";
    if (cueText.includes("앉") || cueText.includes("자세") || cueText.includes("토네이도")) return "badge-crouch";
    return "badge-neutral";
  }

  function sidestepBadgeClass(source) {
    switch (source) {
      case "verified_user":
        return "badge-ss-verified";
      case "homing":
      case "wavu_notes":
      case "wavu_tracking":
        return "badge-ss-wavu";
      default:
        return "badge-ss-default";
    }
  }

  function sidestepBadgeTooltip(move) {
    const note = String(move?.evasion_note || "").trim();
    const source = move?.sidestep_source || "";
    let tip = "";
    switch (source) {
      case "verified_user":
        tip = note
          ? `내 실측 메모: ${note}`
          : "연습 모드에서 직접 기록한 실측 데이터입니다.";
        return tip;
      case "homing":
        tip = "Wavu Wiki 호밍 판정 기술입니다.";
        break;
      case "wavu_notes":
      case "wavu_tracking":
        tip = "Wavu Wiki 기술별 횡신/추적 데이터 기준입니다.";
        break;
      case "char_default":
        tip = "Wavu에 이 기술의 횡신 데이터가 없어 캐릭터 기본 약점을 표시합니다. 연습 모드에서 확인 후 우측에서 직접 기록할 수 있습니다.";
        break;
      default:
        tip = "기술별 및 캐릭터 기본 횡신 정보가 없습니다. 우측에서 직접 기록할 수 있습니다.";
        break;
    }
    return note ? `${tip}\n메모: ${note}` : tip;
  }

  function applyLegendOpen(isOpen, persist = false) {
    const panel = document.getElementById("notationLegendPanel");
    const btn = document.getElementById("legendToggleBtn");
    if (!panel || !btn) return;
    panel.classList.toggle("hidden", !isOpen);
    btn.setAttribute("aria-expanded", isOpen ? "true" : "false");
    if (persist) {
      try {
        localStorage.setItem(LEGEND_OPEN_KEY, isOpen ? "1" : "0");
      } catch {
        // Ignore storage errors
      }
    }
  }

  function initLegendDrawer() {
    let savedOpen = false;
    try {
      savedOpen = localStorage.getItem(LEGEND_OPEN_KEY) === "1";
    } catch {
      savedOpen = false;
    }
    applyLegendOpen(savedOpen, false);
  }

  function practiceStorageKey(slug, command) {
    return `${PRACTICE_KEY_PREFIX}${slug}::${command}`;
  }

  function isMovePracticed(slug, command) {
    try {
      return localStorage.getItem(practiceStorageKey(slug, command)) === "1";
    } catch {
      return false;
    }
  }

  function setMovePracticed(slug, command, checked) {
    try {
      if (checked) {
        localStorage.setItem(practiceStorageKey(slug, command), "1");
      } else {
        localStorage.removeItem(practiceStorageKey(slug, command));
      }
    } catch {
      // Ignore storage quota / privacy mode errors
    }
  }

  async function apiGetJson(url) {
    const resp = await fetch(url, { headers: { Accept: "application/json" } });
    const data = await resp.json();
    if (!resp.ok) {
      throw new Error(data.error || `HTTP ${resp.status}`);
    }
    return data;
  }

  // ---------- Tab Routing ----------
  function switchTab(tabName) {
    state.activeTab = tabName;
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.tab === tabName);
    });
    document.querySelectorAll(".tab-panel").forEach((panel) => {
      panel.classList.toggle("active", panel.id === `tab-${tabName}`);
    });

    if (tabName === "matchups" && !state.matchups.loaded) {
      loadMatchups();
    } else if (tabName === "cheatsheet" && !state.cheatsheet.loaded) {
      loadCheatsheet();
    } else if (tabName === "replay" && !state.replay.loaded) {
      loadReplayDemo();
    }
  }

  // ---------- Health & Quick Opponent Buttons ----------
  async function initHealthAndQuickOpponents() {
    try {
      const health = await apiGetJson("/api/health");
      state.health = health;
      const fidInput = document.getElementById("fightIdInput");
      if (health.fight_id && !fidInput.value) {
        fidInput.value = health.fight_id;
      }
      const sub = document.getElementById("headerSubtitle");
      const fidNote = health.fight_id ? ` · Fight ID: ${health.fight_id}` : "";
      sub.textContent = `로컬 파훼표 영상 플레이어 · DB: ${health.db_path}${fidNote}`;
    } catch {
      // Ignore non-fatal health error
    }

    // Try populating quick opponent buttons from stored weakest matchups
    let quickOpps = DEFAULT_QUICK_OPPONENTS.slice();
    let labelText = "빠른 상대 선택";
    try {
      const muParams = new URLSearchParams({
        char: "Leo",
        min_games: "3",
        top: "5",
        recent: "50",
      });
      const muResp = await apiGetJson(`/api/matchups?${muParams.toString()}`);
      state.matchups.data = muResp;
      state.matchups.loaded = true;
      if (muResp.has_data && muResp.summary && muResp.summary.weakest_matchups.length > 0) {
        quickOpps = muResp.summary.weakest_matchups.map((w) => w.p2_char);
        labelText = "내 취약 매치업";
        renderMatchupsDashboard(muResp);
      } else {
        renderMatchupsDashboard(muResp);
      }
    } catch {
      // Fallback to defaults silently
    }

    document.getElementById("quickOppLabel").textContent = labelText;
    renderQuickOpponentButtons(quickOpps);

    const firstOpp = quickOpps[0] || "Heihachi";
    state.prep.opponent = firstOpp;
    document.getElementById("oppInput").value = firstOpp;
    await loadPrep(firstOpp, { limit: state.prep.limit, refresh: false });
  }

  function renderQuickOpponentButtons(opponents) {
    const wrap = document.getElementById("quickOppButtons");
    wrap.innerHTML = opponents
      .map(
        (opp) =>
          `<button type="button" class="quick-opp-btn ${
            opp.toLowerCase() === state.prep.opponent.toLowerCase() ? "active" : ""
          }" data-opp="${escapeHtml(opp)}">${escapeHtml(opp)}</button>`
      )
      .join("");
  }

  // ---------- Tab 1: Matchup Prep & Video Player ----------
  function showPrepBanner(msg, isError = false) {
    const el = document.getElementById("prepStatusBanner");
    if (!msg) {
      el.classList.add("hidden");
      el.textContent = "";
      return;
    }
    el.textContent = msg;
    el.classList.toggle("error", isError);
    el.classList.remove("hidden");
  }

  async function loadPrep(opponent, { limit = state.prep.limit, refresh = false } = {}) {
    const targetOpp = (opponent || "").trim() || "Heihachi";
    state.prep.opponent = targetOpp;
    state.prep.limit = Number(limit);
    document.getElementById("oppInput").value = targetOpp;

    document.querySelectorAll(".quick-opp-btn").forEach((btn) => {
      btn.classList.toggle(
        "active",
        btn.dataset.opp.toLowerCase() === targetOpp.toLowerCase()
      );
    });

    showPrepBanner(`${targetOpp} 데이터를 불러오는 중입니다...`, false);
    try {
      const params = new URLSearchParams({
        opp: targetOpp,
        limit: String(state.prep.limit),
      });
      if (refresh) params.set("refresh", "1");
      const data = await apiGetJson(`/api/prep?${params.toString()}`);
      state.prep.data = data;
      showPrepBanner("");
      renderPrepMeta(data);
      updatePrepCategoryPills(data);
      renderPrepList();
    } catch (err) {
      showPrepBanner(`파훼표 조회 실패: ${err.message}`, true);
    }
  }

  function renderPrepMeta(data) {
    const bar = document.getElementById("prepMetaBar");
    const m = data.meta;
    const matchInfo = m.okizeme_available
      ? `Okizeme.gg 영상 매칭 ${m.matched_count}/${m.total_moves}개 (${m.match_rate.toFixed(1)}%)`
      : `Okizeme.gg 폴백 모드 (${m.okizeme_error || "오프라인"})`;
    const ssInfo = m.default_sidestep ? ` · 기본 약점 횡신: ${m.default_sidestep}` : "";
    const cacheTag = data.cached ? `<span class="badge badge-ok">캐시 HIT</span>` : `<span class="badge badge-neutral">실시간 동기화</span>`;

    bar.innerHTML = `
      <div>
        <strong>Leo vs ${escapeHtml(m.opponent)}</strong>
        <span class="meta-muted"> · ${escapeHtml(matchInfo)}${escapeHtml(ssInfo)}</span>
        ${cacheTag}
      </div>
      <div class="detail-ext-links">
        <a class="ext-link-btn" href="${escapeHtml(m.okizeme_db_url)}" target="_blank" rel="noopener noreferrer">Okizeme DB ↗</a>
        <a class="ext-link-btn" href="${escapeHtml(m.wavu_movelist_url)}" target="_blank" rel="noopener noreferrer">Wavu Movelist ↗</a>
      </div>
    `;
  }

  function updatePrepCategoryPills(data) {
    const counts = data.counts || {};
    const total = data.total_listed ?? Object.values(counts).reduce((a, b) => a + b, 0);
    const labelMap = {
      all: `전체 (${total})`,
      power_crush: `아머기 (${counts.power_crush || 0})`,
      heat_engager: `히트 발동 (${counts.heat_engager || 0})`,
      lows: `하단 (${counts.lows || 0})`,
      standing_punishable: `선자세 딜캐 (${counts.standing_punishable || 0})`,
      plus_on_block: `가드 이득(+) (${counts.plus_on_block || 0})`,
    };
    document.querySelectorAll("#prepCategoryPills .pill-btn").forEach((btn) => {
      const cat = btn.dataset.cat;
      if (labelMap[cat]) btn.textContent = labelMap[cat];
      btn.classList.toggle("active", cat === state.prep.category);
    });
  }

  function findMoveInPrep(wavuId, categoryKey) {
    const data = state.prep.data;
    if (!data) return null;
    const list = data.categories[categoryKey] || [];
    return list.find((m) => m.wavu_id === wavuId) || null;
  }

  function renderPrepList() {
    const container = document.getElementById("prepListContainer");
    const data = state.prep.data;
    if (!data) {
      container.innerHTML = "";
      return;
    }

    const kw = state.prep.keyword.trim().toLowerCase();
    const catFilter = state.prep.category;
    const quickFilter = state.prep.quickFilter || "all";
    const hideDone = state.prep.hidePracticed;

    const blocks = data.category_meta
      .filter((cm) => catFilter === "all" || cm.key === catFilter)
      .map((cm) => {
        const rawMoves = data.categories[cm.key] || [];
        const filtered = rawMoves.filter((mv) => {
          const done = isMovePracticed(mv.slug, mv.command);
          if (hideDone && done) return false;
          if (quickFilter === "verified" && mv.sidestep_source !== "verified_user") return false;
          if (quickFilter === "punishable" && !(mv.on_block !== null && mv.on_block !== undefined && mv.on_block <= -10)) {
            return false;
          }
          if (quickFilter === "plus" && !(mv.on_block !== null && mv.on_block !== undefined && mv.on_block >= 1)) {
            return false;
          }
          if (
            quickFilter === "low" &&
            mv.hit_level !== "low" &&
            !(mv.ko_hit_level || "").includes("하")
          ) {
            return false;
          }
          if (!kw) return true;
          const haystack = [
            mv.command,
            mv.name,
            mv.ko_hit_level,
            mv.leo_response,
            mv.sidestep_hint,
            mv.evasion_note,
            ...(mv.visual_cues || []),
          ]
            .join(" ")
            .toLowerCase();
          return haystack.includes(kw);
        });

        if (filtered.length === 0) {
          return `
            <div class="category-block">
              <div class="category-block-head">
                <h3>${escapeHtml(cm.title)}</h3>
                <span class="category-count">0 / ${rawMoves.length}</span>
              </div>
              <div style="padding:12px 14px;" class="meta-muted">현재 필터 조건에 해당하는 기술이 없습니다.</div>
            </div>
          `;
        }

        const rowsHtml = filtered
          .map((mv) => {
            const done = isMovePracticed(mv.slug, mv.command);
            const isSelected =
              state.prep.selectedWavuId === mv.wavu_id &&
              state.prep.selectedCategory === cm.key;
            const cuesHtml =
              (mv.visual_cues || []).length > 0
                ? mv.visual_cues
                    .map((c) => `<span class="badge ${cueBadgeClass(c)}">${escapeHtml(c)}</span>`)
                    .join("")
                : "";

            const ssCls = sidestepBadgeClass(mv.sidestep_source);
            const ssTip = sidestepBadgeTooltip(mv);
            const ssBadgeHtml = mv.sidestep_hint
              ? `<div class="ss-badge-wrap"><span class="badge ${ssCls}" title="${escapeHtml(ssTip)}">${escapeHtml(mv.sidestep_hint)}</span></div>`
              : "";
            const cueCellHtml = cuesHtml || ssBadgeHtml
              ? `<div class="cue-badges">${cuesHtml}</div>${ssBadgeHtml}`
              : `<span class="meta-muted">-</span>`;

            const blockCell = mv.block_hint
              ? `<span class="frame-tip" title="${escapeHtml(mv.block_hint)}">${escapeHtml(mv.block)}</span>`
              : escapeHtml(mv.block);
            const hitCell = mv.hit_hint
              ? `<span class="frame-tip" title="${escapeHtml(mv.hit_hint)}">${escapeHtml(mv.hit)}</span>`
              : escapeHtml(mv.hit);

            const vidChip = mv.is_okizeme_matched
              ? `<span class="vid-chip">▶ 영상 재생</span>`
              : `<span class="vid-chip fallback">Wavu 링크</span>`;

            return `
              <tr class="prep-row ${done ? "practiced" : ""} ${isSelected ? "selected" : ""}"
                  data-wavu-id="${escapeHtml(mv.wavu_id)}"
                  data-cat="${escapeHtml(cm.key)}">
                <td>
                  <input type="checkbox"
                         class="practice-checkbox"
                         data-slug="${escapeHtml(mv.slug)}"
                         data-cmd="${escapeHtml(mv.command)}"
                         ${done ? "checked" : ""}
                         aria-label="${escapeHtml(mv.command)} 연습 완료" />
                </td>
                <td class="cmd-cell">
                  ${escapeHtml(mv.command)}
                  <span class="move-subname">${escapeHtml(mv.name)}</span>
                </td>
                <td>${escapeHtml(mv.ko_hit_level)}</td>
                <td class="num">${escapeHtml(mv.startup)}</td>
                <td class="num ${frameClass(mv.on_block)}">${blockCell}</td>
                <td class="num">${hitCell}</td>
                <td>${cueCellHtml}</td>
                <td><div class="leo-counter-cell">${formatInlineCode(mv.leo_response)}</div></td>
                <td>${vidChip}</td>
              </tr>
            `;
          })
          .join("");

        return `
          <div class="category-block">
            <div class="category-block-head">
              <h3>${escapeHtml(cm.title)}</h3>
              <span class="category-count">${filtered.length}개 표시</span>
            </div>
            <div class="table-wrap">
              <table class="data-table">
                <thead>
                  <tr>
                    <th>완료</th>
                    <th>커맨드 / 기술명</th>
                    <th>판정/타수</th>
                    <th class="num">발동</th>
                    <th class="num">가드</th>
                    <th class="num">히트</th>
                    <th>시각 단서 · 횡신/횡보</th>
                    <th>레오 실전 대응</th>
                    <th>영상</th>
                  </tr>
                </thead>
                <tbody>${rowsHtml}</tbody>
              </table>
            </div>
          </div>
        `;
      })
      .join("");

    container.innerHTML = blocks;
  }

  function renderEvasionTagButtons() {
    const selected = new Set(state.prep.editorTags || []);
    document.querySelectorAll("#evasionTagButtons .tag-toggle-btn").forEach((btn) => {
      btn.classList.toggle("active", selected.has(btn.dataset.tag));
    });
  }

  function updatePrepDetailUI(move, categoryKey) {
    const catMeta = (state.prep.data?.category_meta || []).find((c) => c.key === categoryKey);
    document.getElementById("videoMoveBadge").textContent = catMeta ? catMeta.title : categoryKey;
    document.getElementById("videoMoveTitle").textContent =
      move.name && move.name !== "-" ? `${move.command} — ${move.name}` : move.command;

    document.getElementById("detailHitLevel").textContent = move.ko_hit_level;
    document.getElementById("detailStartup").textContent = move.startup;
    const detailBlock = document.getElementById("detailBlock");
    detailBlock.textContent = move.block;
    detailBlock.className = `mono ${frameClass(move.on_block)}`;
    detailBlock.title = move.block_hint || "";
    const detailHit = document.getElementById("detailHit");
    detailHit.textContent = move.hit;
    detailHit.title = move.hit_hint || "";

    document.getElementById("detailBlockHint").textContent = move.block_hint || "프레임 설명 없음";
    document.getElementById("detailHitHint").textContent = move.hit_hint || "프레임 설명 없음";

    const ssCls = sidestepBadgeClass(move.sidestep_source);
    const ssBadge = document.getElementById("detailSidestepBadge");
    ssBadge.className = `badge ${ssCls}`;
    ssBadge.textContent = move.sidestep_hint || "-";
    ssBadge.title = sidestepBadgeTooltip(move);

    const ssNoteEl = document.getElementById("detailSidestepNote");
    const evasionNote = String(move.evasion_note || "").trim();
    if (evasionNote) {
      ssNoteEl.textContent = `메모: ${evasionNote}`;
      ssNoteEl.classList.remove("hidden");
    } else {
      ssNoteEl.textContent = "";
      ssNoteEl.classList.add("hidden");
    }

    const cuesEl = document.getElementById("detailCues");
    cuesEl.innerHTML =
      (move.visual_cues || []).length > 0
        ? move.visual_cues
            .map((c) => `<span class="badge ${cueBadgeClass(c)}">${escapeHtml(c)}</span>`)
            .join("")
        : `<span class="meta-muted">특수 시각 단서 없음</span>`;

    document.getElementById("detailCounterText").innerHTML = formatInlineCode(move.leo_response);

    state.prep.editorTags =
      move.sidestep_source === "verified_user" ? [...(move.evasion_tags || [])] : [];
    renderEvasionTagButtons();
    document.getElementById("evasionNoteInput").value = move.evasion_note || "";
  }

  async function submitEvasionTag({ reset = false } = {}) {
    const move = findMoveInPrep(state.prep.selectedWavuId, state.prep.selectedCategory);
    if (!move) return;

    const statusEl = document.getElementById("evasionSaveStatus");
    const saveBtn = document.getElementById("saveEvasionTagBtn");
    const resetBtn = document.getElementById("resetEvasionTagBtn");
    saveBtn.disabled = true;
    resetBtn.disabled = true;
    statusEl.classList.remove("error");
    statusEl.textContent = reset ? "초기화 중..." : "저장 중...";

    const tagsToSend = reset ? [] : [...(state.prep.editorTags || [])];
    const noteToSend = reset ? "" : document.getElementById("evasionNoteInput").value.trim();

    try {
      const resp = await fetch("/api/evasion-tag", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          char_slug: move.slug,
          move_key: move.move_key || move.wavu_id || move.command,
          tags: tagsToSend,
          note: noteToSend,
        }),
      });
      const data = await resp.json();
      if (!resp.ok || !data.ok) {
        throw new Error(data.error || `HTTP ${resp.status}`);
      }

      const targetKey = move.move_key || move.wavu_id || move.command;
      const cats = state.prep.data?.categories || {};
      Object.values(cats).forEach((rows) => {
        (rows || []).forEach((r) => {
          const rKey = r.move_key || r.wavu_id || r.command;
          if (rKey === targetKey || (move.wavu_id && r.wavu_id === move.wavu_id)) {
            r.sidestep_hint = data.sidestep_hint;
            r.sidestep_source = data.sidestep_source;
            r.evasion_tags = [...(data.evasion_tags || [])];
            r.evasion_note = data.evasion_note || "";
          }
        });
      });

      const refreshedMove = findMoveInPrep(state.prep.selectedWavuId, state.prep.selectedCategory) || move;
      updatePrepDetailUI(refreshedMove, state.prep.selectedCategory);
      renderPrepList();
      statusEl.textContent = data.deleted ? "초기화됨 (자동 추론 복귀)" : "저장됨 (실측 반영)";
    } catch (err) {
      statusEl.classList.add("error");
      statusEl.textContent = `저장 실패: ${err.message}`;
    } finally {
      saveBtn.disabled = false;
      resetBtn.disabled = false;
    }
  }

  async function selectPrepMove(wavuId, categoryKey) {
    const move = findMoveInPrep(wavuId, categoryKey);
    if (!move) return;

    state.prep.selectedWavuId = wavuId;
    state.prep.selectedCategory = categoryKey;
    document.querySelectorAll(".prep-row").forEach((tr) => {
      tr.classList.toggle(
        "selected",
        tr.dataset.wavuId === wavuId && tr.dataset.cat === categoryKey
      );
    });

    // Update detail card & evasion tag editor
    document.getElementById("evasionSaveStatus").textContent = "";
    updatePrepDetailUI(move, categoryKey);

    const extLinksHtml = [];
    if (move.is_okizeme_matched && move.video_url) {
      extLinksHtml.push(
        `<a class="ext-link-btn" href="${escapeHtml(move.video_url)}" target="_blank" rel="noopener noreferrer">Okizeme 기술 페이지 ↗</a>`
      );
    } else if (move.okizeme_char_url) {
      extLinksHtml.push(
        `<a class="ext-link-btn" href="${escapeHtml(move.okizeme_char_url)}" target="_blank" rel="noopener noreferrer">Okizeme DB ↗</a>`
      );
    }
    if (move.wavu_url) {
      extLinksHtml.push(
        `<a class="ext-link-btn" href="${escapeHtml(move.wavu_url)}" target="_blank" rel="noopener noreferrer">Wavu Wiki ↗</a>`
      );
    }
    document.getElementById("videoExternalLinks").innerHTML = extLinksHtml.join("");
    document.getElementById("videoDetailBox").classList.remove("hidden");

    const videoEl = document.getElementById("moveVideoPlayer");
    const placeholder = document.getElementById("videoPlaceholder");
    const fallbackText = document.getElementById("videoFallbackText");
    const fallbackLinks = document.getElementById("videoFallbackLinks");

    if (!move.is_okizeme_matched || !move.okizeme_command) {
      videoEl.pause();
      videoEl.removeAttribute("src");
      videoEl.classList.add("hidden");
      fallbackText.textContent =
        "이 기술은 Okizeme.gg에 직접 매칭되는 영상이 없습니다. 아래 원본 링크로 확인하세요.";
      fallbackLinks.innerHTML = extLinksHtml.join("");
      placeholder.classList.remove("hidden");
      return;
    }

    const reqId = ++state.prep.videoRequestId;
    videoEl.classList.add("hidden");
    fallbackText.textContent = `${move.command} 영상 URL 조회 중...`;
    fallbackLinks.innerHTML = "";
    placeholder.classList.remove("hidden");

    try {
      const vp = new URLSearchParams({
        slug: move.slug,
        command: move.okizeme_command,
      });
      const vData = await apiGetJson(`/api/video?${vp.toString()}`);
      if (reqId !== state.prep.videoRequestId) return;

      if (vData.ok && vData.presignedUrl) {
        placeholder.classList.add("hidden");
        videoEl.src = vData.presignedUrl;
        videoEl.playbackRate = state.prep.playbackRate;
        videoEl.classList.remove("hidden");
        videoEl.play().catch(() => {
          // Browser autoplay may be muted/blocked; controls stay ready
        });
      } else {
        videoEl.pause();
        videoEl.removeAttribute("src");
        videoEl.classList.add("hidden");
        fallbackText.textContent = vData.error || "영상 URL을 불러오지 못했습니다. 원본 링크를 이용해 주세요.";
        fallbackLinks.innerHTML = extLinksHtml.join("");
        placeholder.classList.remove("hidden");
      }
    } catch (err) {
      if (reqId !== state.prep.videoRequestId) return;
      videoEl.pause();
      videoEl.removeAttribute("src");
      videoEl.classList.add("hidden");
      fallbackText.textContent = `영상 조회 오류: ${err.message}`;
      fallbackLinks.innerHTML = extLinksHtml.join("");
      placeholder.classList.remove("hidden");
    }
  }

  // ---------- Tab 2: My Matchups & Rating Trends ----------
  async function loadMatchups() {
    const fid = document.getElementById("fightIdInput").value.trim();
    const charVal = document.getElementById("matchupCharSelect").value;
    const statusEl = document.getElementById("syncStatusText");
    statusEl.textContent = "DB 조회 중...";

    try {
      const params = new URLSearchParams({
        char: charVal,
        min_games: "3",
        top: "5",
        recent: "50",
      });
      if (fid) params.set("fight_id", fid);
      const resp = await apiGetJson(`/api/matchups?${params.toString()}`);
      state.matchups.loaded = true;
      state.matchups.data = resp;
      statusEl.textContent = resp.has_data
        ? `DB 조회 완료 (Fight ID: ${resp.fight_id || "-"})`
        : "저장된 전적 없음";
      renderMatchupsDashboard(resp);
    } catch (err) {
      statusEl.textContent = `조회 실패: ${err.message}`;
    }
  }

  async function syncWankFromUI(event) {
    event.preventDefault();
    const fid = document.getElementById("fightIdInput").value.trim();
    const statusEl = document.getElementById("syncStatusText");
    if (!fid) {
      statusEl.textContent = "Fight ID를 입력해 주세요 (예: 3NJA-AGe2-fn68)";
      return;
    }
    const syncBtn = document.getElementById("syncWankBtn");
    syncBtn.disabled = true;
    statusEl.textContent = "Wavu Wank 동기화 중...";

    try {
      const resp = await fetch("/api/sync-wank", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          fight_id: fid,
          char: document.getElementById("matchupCharSelect").value || "Leo",
          min_games: 3,
          top: 5,
          recent: 50,
        }),
      });
      const data = await resp.json();
      if (!resp.ok || !data.ok) {
        throw new Error(data.error || `HTTP ${resp.status}`);
      }
      statusEl.textContent = `동기화 완료: ${data.player_name} (${data.fetched_games}전 수집, 총 ${data.total_stored}전 저장)`;
      state.matchups.loaded = true;
      state.matchups.data = data;
      renderMatchupsDashboard(data);

      if (data.summary && data.summary.weakest_matchups.length > 0) {
        const opps = data.summary.weakest_matchups.map((w) => w.p2_char);
        document.getElementById("quickOppLabel").textContent = "내 취약 매치업";
        renderQuickOpponentButtons(opps);
      }
    } catch (err) {
      statusEl.textContent = `동기화 오류: ${err.message}`;
    } finally {
      syncBtn.disabled = false;
    }
  }

  function renderMatchupsDashboard(resp) {
    const emptyCard = document.getElementById("matchupsEmptyState");
    const dash = document.getElementById("matchupsDashboard");

    if (!resp || !resp.has_data || !resp.summary) {
      emptyCard.classList.remove("hidden");
      dash.classList.add("hidden");
      document.getElementById("matchupsEmptyMsg").textContent =
        (resp && resp.message) || "Wavu Wank 동기화를 먼저 실행해 주세요.";
      return;
    }

    emptyCard.classList.add("hidden");
    dash.classList.remove("hidden");

    const s = resp.summary;
    const ov = s.overall;
    const rs = s.rating_summary;
    const cl = s.clutch_stats;

    const muDeltaStr =
      rs.actual_rating_change !== null && rs.actual_rating_change !== undefined
        ? `${rs.actual_rating_change >= 0 ? "+" : ""}${rs.actual_rating_change.toFixed(1)}`
        : "-";
    const muDeltaCls =
      rs.actual_rating_change > 0
        ? "frame-pos"
        : rs.actual_rating_change < 0
        ? "frame-neg-punish"
        : "";

    document.getElementById("matchupsKpiGrid").innerHTML = `
      <div class="kpi-card">
        <div class="kpi-label">전체 승률 (${ov.total_games}전)</div>
        <div class="kpi-value">${ov.win_rate.toFixed(1)}%</div>
        <div class="kpi-sub">${ov.wins}승 ${ov.losses}패 · 라운드 ${ov.round_diff >= 0 ? "+" : ""}${ov.round_diff}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">현재 μ &amp; 실제 변동</div>
        <div class="kpi-value">${rs.current_mu !== null ? rs.current_mu.toFixed(1) : "-"}</div>
        <div class="kpi-sub">실제 변동 <span class="mono ${muDeltaCls}">${muDeltaStr}</span> (시작 ${rs.start_rating ?? "-"})</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">최고 μ (Peak)</div>
        <div class="kpi-value">${rs.peak_mu !== null ? rs.peak_mu.toFixed(1) : "-"}</div>
        <div class="kpi-sub">레이팅 측정 ${rs.rated_games}전 기준</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">풀세트(3:2 / 2:3) 클러치</div>
        <div class="kpi-value">${cl.win_rate.toFixed(1)}%</div>
        <div class="kpi-sub">${cl.wins}승 ${cl.losses}패 (총 ${cl.games}전, ${cl.share_of_total_pct.toFixed(1)}%)</div>
      </div>
    `;

    // Weakest matchups table with direct "파훼표 열기" button
    const weakRows = s.weakest_matchups || [];
    document.getElementById("weakestMatchupsBody").innerHTML =
      weakRows.length > 0
        ? weakRows
            .map((w) => {
              const rankText = w.is_tied ? `${w.rank} (공동)` : String(w.rank);
              return `
                <tr>
                  <td class="mono">${escapeHtml(rankText)}</td>
                  <td><strong>${escapeHtml(w.p2_char)}</strong></td>
                  <td class="num">${w.games}</td>
                  <td class="num">${w.wins} / ${w.losses}</td>
                  <td class="num frame-neg-punish">${w.win_rate.toFixed(1)}%</td>
                  <td class="num">${w.round_diff >= 0 ? "+" : ""}${w.round_diff}</td>
                  <td>
                    <button type="button" class="btn btn-primary btn-sm open-prep-btn" data-opp="${escapeHtml(w.p2_char)}">
                      파훼표 열기
                    </button>
                  </td>
                </tr>
              `;
            })
            .join("")
        : `<tr><td colspan="7" class="meta-muted">최소 판수(${s.min_games}전) 이상 조건을 충족하는 매치업이 없습니다.</td></tr>`;

    // Rating brackets table
    const brackets = (s.rating_brackets && s.rating_brackets.brackets) || [];
    document.getElementById("ratingBracketsBody").innerHTML = brackets
      .map((b) => {
        const net = b.net_rating_delta;
        const netCls = net > 0 ? "frame-pos" : net < 0 ? "frame-neg-punish" : "";
        return `
          <tr>
            <td>${escapeHtml(b.label)}</td>
            <td class="num">${b.games}</td>
            <td class="num">${b.games ? b.win_rate.toFixed(1) + "%" : "-"}</td>
            <td class="num">${b.avg_win_delta !== null ? (b.avg_win_delta >= 0 ? "+" : "") + b.avg_win_delta.toFixed(1) : "-"}</td>
            <td class="num">${b.avg_loss_delta !== null ? (b.avg_loss_delta >= 0 ? "+" : "") + b.avg_loss_delta.toFixed(1) : "-"}</td>
            <td class="num ${netCls}">${net >= 0 ? "+" : ""}${net.toFixed(1)}</td>
          </tr>
        `;
      })
      .join("");

    // Recent N vs Overall + Set progression
    const ta = s.trend_analysis;
    const rowsTrend = [
      { label: "전체", d: ta.overall },
      { label: `최근 ${ta.recent_n}전`, d: ta.recent },
    ];
    document.getElementById("recentVsOverallBody").innerHTML = rowsTrend
      .map(({ label, d }) => {
        const chg = d.actual_rating_change;
        const chgStr = chg !== null && chg !== undefined ? `${chg >= 0 ? "+" : ""}${chg.toFixed(1)}` : "-";
        return `
          <tr>
            <td><strong>${escapeHtml(label)}</strong></td>
            <td class="num">${d.games}</td>
            <td class="num">${d.wins} / ${d.losses}</td>
            <td class="num">${d.win_rate.toFixed(1)}%</td>
            <td class="num">${d.round_diff >= 0 ? "+" : ""}${d.round_diff}</td>
            <td class="num">${chgStr}</td>
            <td class="num">${d.max_win_streak}연승 / ${d.max_loss_streak}연패</td>
          </tr>
        `;
      })
      .join("");

    const sp = s.set_progression;
    document.getElementById("setProgMeta").textContent =
      `총 ${sp.total_sets}세트 (연전 ${sp.rematch_sets}세트)`;
    document.getElementById("setProgressionChips").innerHTML = `
      <div class="set-chip">1판차: <strong>${sp.game_1.win_rate.toFixed(1)}%</strong> (${sp.game_1.games}전)</div>
      <div class="set-chip">2판차: <strong>${sp.game_2.win_rate.toFixed(1)}%</strong> (${sp.game_2.games}전)</div>
      <div class="set-chip">3판차+: <strong>${sp.game_3_plus.win_rate.toFixed(1)}%</strong> (${sp.game_3_plus.games}전)</div>
    `;

    // Period chunks table + SVG line chart
    const chunks = ta.period_chunks || [];
    document.getElementById("periodChunksBody").innerHTML = chunks
      .map((c) => {
        const chg = c.actual_rating_change;
        const chgStr = chg !== null && chg !== undefined ? `${chg >= 0 ? "+" : ""}${chg.toFixed(1)}` : "-";
        const chgCls = chg > 0 ? "frame-pos" : chg < 0 ? "frame-neg-punish" : "";
        return `
          <tr>
            <td class="mono">${escapeHtml(c.range_label)}</td>
            <td class="mono">${escapeHtml(c.start_date)} ~ ${escapeHtml(c.end_date)}</td>
            <td class="num">${c.games}</td>
            <td class="num">${c.win_rate.toFixed(1)}%</td>
            <td class="num">${c.start_rating !== null ? c.start_rating.toFixed(1) : "-"}</td>
            <td class="num">${c.end_rating !== null ? c.end_rating.toFixed(1) : "-"}</td>
            <td class="num ${chgCls}">${chgStr}</td>
          </tr>
        `;
      })
      .join("");

    renderMuSvgChart(chunks);
  }

  function renderMuSvgChart(chunks) {
    const wrap = document.getElementById("muChartWrap");
    const points = [];
    chunks.forEach((c, idx) => {
      if (idx === 0 && c.start_rating !== null) {
        points.push({ label: "시작", mu: c.start_rating });
      }
      if (c.end_rating !== null) {
        points.push({ label: c.range_label, mu: c.end_rating });
      }
    });

    if (points.length < 2) {
      wrap.innerHTML = `<span class="meta-muted">차트를 그릴 레이팅 구간 데이터가 부족합니다.</span>`;
      return;
    }

    const w = 520;
    const h = 210;
    const padL = 48;
    const padR = 20;
    const padT = 22;
    const padB = 34;
    const plotW = w - padL - padR;
    const plotH = h - padT - padB;

    const vals = points.map((p) => p.mu);
    const minVal = Math.min(...vals);
    const maxVal = Math.max(...vals);
    const span = Math.max(20, maxVal - minVal);
    const yMin = minVal - span * 0.12;
    const yMax = maxVal + span * 0.12;

    const coords = points.map((p, i) => {
      const x = padL + (i / (points.length - 1)) * plotW;
      const y = padT + (1 - (p.mu - yMin) / (yMax - yMin)) * plotH;
      return { ...p, x, y };
    });

    const polyPoints = coords.map((c) => `${c.x.toFixed(1)},${c.y.toFixed(1)}`).join(" ");
    const gridLines = [0, 0.5, 1].map((t) => {
      const y = padT + t * plotH;
      const val = yMax - t * (yMax - yMin);
      return `
        <line x1="${padL}" y1="${y.toFixed(1)}" x2="${w - padR}" y2="${y.toFixed(1)}" stroke="rgba(255,255,255,0.08)" stroke-dasharray="3,3" />
        <text x="${padL - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" fill="#8b97aa" font-size="10.5" font-family="monospace">${Math.round(val)}</text>
      `;
    });

    const dots = coords
      .map(
        (c) => `
          <circle cx="${c.x.toFixed(1)}" cy="${c.y.toFixed(1)}" r="4.2" fill="#e5a93c" stroke="#0e1116" stroke-width="1.5" />
          <text x="${c.x.toFixed(1)}" y="${(c.y - 9).toFixed(1)}" text-anchor="middle" fill="#eef2f6" font-size="10.5" font-family="monospace">${Math.round(c.mu)}</text>
          <text x="${c.x.toFixed(1)}" y="${h - 10}" text-anchor="middle" fill="#8b97aa" font-size="10.5">${escapeHtml(c.label)}</text>
        `
      )
      .join("");

    wrap.innerHTML = `
      <svg viewBox="0 0 ${w} ${h}" role="img" aria-label="시간순 레이팅 μ 변화 그래프">
        ${gridLines.join("")}
        <polyline fill="none" stroke="#e5a93c" stroke-width="2.4" points="${polyPoints}" />
        ${dots}
      </svg>
    `;
  }

  // ---------- Tab 3: Leo Cheatsheet ----------
  async function loadCheatsheet() {
    try {
      const data = await apiGetJson("/api/leo-cheatsheet");
      state.cheatsheet.loaded = true;
      state.cheatsheet.data = data;
      renderCheatsheet(data);
    } catch (err) {
      document.getElementById("leoMetaSpan").textContent = `로딩 실패: ${err.message}`;
    }
  }

  function renderCheatsheet(data) {
    const meta = data.meta || {};
    document.getElementById("leoMetaSpan").textContent =
      `출처: ${meta.source_name || "Wavu Wiki"} · 패치 ${meta.patch_version || "-"} · 총 ${data.total_moves}기술`;
    const headingEl = document.getElementById("leoAllMovesHeading");
    if (headingEl) {
      headingEl.textContent = `레오 주력기 ${data.total_moves}종 전체 프레임 DB`;
    }
    const allCountBtn = document.getElementById("leoAllCountBtn");
    if (allCountBtn) {
      allCountBtn.textContent = `전체 (${data.total_moves})`;
    }

    document.getElementById("standingPunishersBody").innerHTML = (data.standing_punishers || [])
      .map(
        (m) => `
          <tr>
            <td class="num">${m.startup}F</td>
            <td class="cmd-cell">${escapeHtml(m.command)}</td>
            <td>${escapeHtml(m.name)}</td>
            <td>${escapeHtml(m.first_hit_level)}</td>
            <td class="num">${m.max_reach !== null ? m.max_reach.toFixed(2) : "-"}</td>
            <td class="num frame-pos">${m.on_hit >= 0 ? "+" : ""}${m.on_hit}</td>
          </tr>
        `
      )
      .join("");

    document.getElementById("wsPunishersBody").innerHTML = (data.ws_punishers || [])
      .map(
        (m) => `
          <tr>
            <td class="num">${m.startup}F</td>
            <td class="cmd-cell">${escapeHtml(m.command)}</td>
            <td>${escapeHtml(m.name)}</td>
            <td>${escapeHtml(m.first_hit_level)}</td>
            <td class="num">${m.max_reach !== null ? m.max_reach.toFixed(2) : "-"}</td>
            <td class="num">${m.on_block} / +${m.on_hit}</td>
          </tr>
        `
      )
      .join("");

    renderLeoAllMovesTable();
  }

  function renderLeoAllMovesTable() {
    const data = state.cheatsheet.data;
    if (!data) return;

    const filter = state.cheatsheet.filter;
    const maxDiff = Number(state.cheatsheet.maxDiff);
    const kw = state.cheatsheet.keyword.trim().toLowerCase();

    const filtered = (data.moves || []).filter((m) => {
      if (m.execution_difficulty > maxDiff) return false;
      if (filter === "standing" && m.stance !== "standing") return false;
      if (filter === "ws" && m.stance !== "ws" && m.stance !== "crouching") return false;
      if (filter === "punish" && !m.can_punish) return false;
      if (filter === "tracking" && !(m.tracks_cw || m.tracks_ccw || m.is_homing)) return false;
      if (filter === "low" && m.hit_level !== "low") return false;
      if (!kw) return true;
      return [m.command, m.name, m.remarks, m.notes].join(" ").toLowerCase().includes(kw);
    });

    const bodyEl = document.getElementById("leoAllMovesBody");
    if (filtered.length === 0) {
      bodyEl.innerHTML = `<tr><td colspan="10" class="meta-muted">선택한 필터 조건에 해당하는 기술이 없습니다.</td></tr>`;
      return;
    }

    bodyEl.innerHTML = filtered
      .map((m) => {
        const trackStr = m.is_homing
          ? `<span class="badge badge-homing">호밍 (양쪽)</span>`
          : m.tracks_cw && m.tracks_ccw
          ? "CW + CCW"
          : m.tracks_cw
          ? "CW (시계/SSL)"
          : m.tracks_ccw
          ? "CCW (반시계/SSR)"
          : "-";

        const hitCh = `${m.on_hit >= 0 ? "+" : ""}${m.on_hit} / CH ${m.on_ch >= 0 ? "+" : ""}${m.on_ch}`;
        return `
          <tr>
            <td class="cmd-cell">${escapeHtml(m.command)}</td>
            <td>${escapeHtml(m.name)}</td>
            <td>${escapeHtml(m.stance)}</td>
            <td class="num">${m.startup}F</td>
            <td>${escapeHtml(m.first_hit_level)}</td>
            <td class="num ${frameClass(m.on_block)}">${m.on_block >= 0 ? "+" : ""}${m.on_block}</td>
            <td class="num">${hitCh}</td>
            <td class="num">${m.max_reach !== null ? m.max_reach.toFixed(2) : "-"}</td>
            <td>${trackStr}</td>
            <td>${escapeHtml(m.remarks || "-")}</td>
          </tr>
        `;
      })
      .join("");
  }

  // ---------- Tab 4: Replay Demo / Phase 2 ----------
  async function loadReplayDemo() {
    try {
      const qs = new URLSearchParams();
      if (state.replay.opponentFilter) {
        qs.set("opponent", state.replay.opponentFilter);
      }
      const querySuffix = qs.toString() ? `?${qs.toString()}` : "";
      const data = await apiGetJson(`/api/replay/analyze${querySuffix}`);
      state.replay.loaded = true;
      state.replay.isDemo = Boolean(data.is_demo);
      state.replay.data = data;
      renderReplayDemo(data);
    } catch (err) {
      document.getElementById("replayBanner").textContent = `데모 데이터 로딩 실패: ${err.message}`;
    }
  }

  async function refreshReplayUsageOnly() {
    const qs = new URLSearchParams({
      demo: state.replay.isDemo ? "1" : "0",
    });
    if (state.replay.opponentFilter) {
      qs.set("opponent", state.replay.opponentFilter);
    }
    const resp = await apiGetJson(`/api/move-usage?${qs.toString()}`);
    if (state.replay.data) {
      state.replay.data.move_usage = resp.move_usage;
      state.replay.data.opponent_usage = resp.opponent_usage;
      state.replay.data.custom_mappings = resp.custom_mappings;
      state.replay.data.opponent_custom_mappings = resp.opponent_custom_mappings;
    } else {
      state.replay.data = resp;
    }
    renderReplayMoveUsage(resp.move_usage, resp.custom_mappings);
    renderReplayOpponentUsage(
      resp.opponent_usage || (resp.move_usage && resp.move_usage.opponent_usage),
      resp.opponent_custom_mappings || []
    );
  }

  function renderReplayMoveUsage(usage, customMappings) {
    const metaEl = document.getElementById("replayUsageMeta");
    const filterEl = document.getElementById("replayOpponentFilter");
    const usageBody = document.getElementById("replayMoveUsageBody");
    const unkCountEl = document.getElementById("replayUnknownCount");
    const unkBody = document.getElementById("replayUnknownMovesBody");
    const customSection = document.getElementById("replayCustomMappingsSection");
    const customBody = document.getElementById("replayCustomMappingsBody");
    if (!usage || !usageBody || !unkBody) return;

    const opps = usage.available_opponents || [];
    const currentOpp = state.replay.opponentFilter || "";
    if (filterEl) {
      filterEl.innerHTML = [
        `<option value="">전체 상대</option>`,
        ...opps.map(
          (opp) =>
            `<option value="${escapeHtml(opp)}" ${
              opp.toLowerCase() === currentOpp.toLowerCase() ? "selected" : ""
            }>vs ${escapeHtml(opp)}</option>`
        ),
      ].join("");
    }

    if (metaEl) {
      metaEl.textContent = `총 ${usage.total_activations}회 (등록 ${usage.known_activation_count} / 미등록 ${usage.unknown_activation_count})`;
    }

    const known = (usage.known_moves || []).slice(0, 10);
    if (known.length === 0) {
      usageBody.innerHTML = `<p class="meta-muted">선택한 조건에서 집계된 등록 기술 발동 기록이 없습니다.</p>`;
    } else {
      usageBody.innerHTML = known
        .map((m, idx) => {
          const widthPct = Math.min(100, Math.max(2, Number(m.share_pct || 0)));
          const isCustom = m.mapping_source === "custom";
          const srcBadge = isCustom
            ? `<span class="badge badge-custom">사용자 매핑</span>`
            : `<span class="badge badge-neutral">레오 DB</span>`;
          const dmgCls =
            m.avg_net_damage > 0
              ? "frame-pos"
              : m.avg_net_damage < 0
              ? "frame-neg-punish"
              : "";
          return `
            <div class="usage-row">
              <div class="usage-row-top">
                <div class="usage-title-group">
                  <span class="mono meta-muted">#${idx + 1}</span>
                  <span class="cmd-cell">${escapeHtml(m.command)}</span>
                  <span>${escapeHtml(m.name || "-")}</span>
                  ${srcBadge}
                </div>
                <span class="mono"><strong>${m.count}회</strong></span>
              </div>
              <div class="usage-bar-wrap">
                <div class="usage-bar-track">
                  <div class="usage-bar-fill ${isCustom ? "custom-fill" : ""}" style="width:${widthPct.toFixed(1)}%"></div>
                </div>
                <span class="usage-pct-label mono">${m.share_pct.toFixed(1)}%</span>
              </div>
              <div class="usage-metrics-row">
                <span>적중 ${m.hit_count} · 가드 ${m.block_count} · 헛침 ${m.whiff_count} · 피격 ${m.punished_count}</span>
                <span>평균 ΔHP <strong class="mono ${dmgCls}">${m.avg_net_damage >= 0 ? "+" : ""}${m.avg_net_damage.toFixed(1)}</strong></span>
                <span>유리/불리 <strong class="mono">${m.in_advantage_count}/${m.in_disadvantage_count}</strong></span>
              </div>
            </div>
          `;
        })
        .join("");
    }

    const unknowns = usage.unknown_moves || [];
    if (unkCountEl) {
      unkCountEl.textContent =
        unknowns.length > 0
          ? `${unknowns.length}종 (${usage.unknown_activation_count}회) 미등록`
          : "모두 매핑 완료";
    }
    if (unknowns.length === 0) {
      unkBody.innerHTML = `<p class="meta-muted">감지된 미등록 move_id가 없습니다.</p>`;
    } else {
      unkBody.innerHTML = unknowns
        .map((unk) => {
          const sampleText = (unk.sample_frames || [])
            .slice(0, 3)
            .map((s) => `${s.match_id}#F${s.frame}`)
            .join(", ");
          return `
            <div class="unknown-move-row" data-move-id="${unk.move_id}" data-character="Leo">
              <div class="unknown-move-head">
                <div>
                  <span class="cmd-cell mono">move_id #${unk.move_id}</span>
                  <span class="badge badge-warn">${unk.count}회 (${unk.share_pct.toFixed(1)}%)</span>
                </div>
                <span class="meta-muted mono">${escapeHtml(sampleText || "-")}</span>
              </div>
              <div class="usage-metrics-row">
                <span>매치: ${escapeHtml((unk.match_ids || []).join(", ") || "-")}</span>
                <span>적중 ${unk.hit_count} · 가드 ${unk.block_count} · 헛침 ${unk.whiff_count}</span>
              </div>
              <div class="mapping-inline-form">
                <input type="text" class="mapping-input mapping-cmd-input" placeholder="커맨드 (예: b+4,1+2)" aria-label="move_id ${unk.move_id} 커맨드" />
                <input type="text" class="mapping-input mapping-name-input" placeholder="기술명 (선택)" aria-label="move_id ${unk.move_id} 기술명" />
                <button type="button" class="btn btn-primary btn-sm save-mapping-btn" data-move-id="${unk.move_id}" data-character="Leo">매핑 저장</button>
              </div>
            </div>
          `;
        })
        .join("");
    }

    const savedMaps = customMappings || [];
    if (customSection && customBody) {
      if (savedMaps.length === 0) {
        customSection.classList.add("hidden");
        customBody.innerHTML = "";
      } else {
        customSection.classList.remove("hidden");
        customBody.innerHTML = savedMaps
          .map(
            (cm) => `
              <div class="custom-mapping-row" data-move-id="${cm.move_id}" data-character="${escapeHtml(cm.character || "Leo")}">
                <div class="mapping-inline-form">
                  <span class="cmd-cell mono">#${cm.move_id}</span>
                  <input type="text" class="mapping-input mapping-cmd-input" value="${escapeHtml(cm.command)}" aria-label="커스텀 매핑 #${cm.move_id} 커맨드" />
                  <input type="text" class="mapping-input mapping-name-input" value="${escapeHtml(cm.name || "")}" placeholder="기술명" aria-label="커스텀 매핑 #${cm.move_id} 기술명" />
                  <button type="button" class="btn btn-secondary btn-sm update-mapping-btn" data-move-id="${cm.move_id}" data-character="${escapeHtml(cm.character || "Leo")}">수정</button>
                  <button type="button" class="btn btn-danger-ghost btn-sm delete-mapping-btn" data-move-id="${cm.move_id}" data-character="${escapeHtml(cm.character || "Leo")}">삭제</button>
                </div>
              </div>
            `
          )
          .join("");
      }
    }
  }

  function renderReplayOpponentUsage(oppUsage, oppCustomMappings) {
    const headingEl = document.getElementById("replayOppUsageHeading");
    const metaEl = document.getElementById("replayOppUsageMeta");
    const usageBody = document.getElementById("replayOppUsageBody");
    const unkHeadingEl = document.getElementById("replayOppUnknownHeading");
    const unkCountEl = document.getElementById("replayOppUnknownCount");
    const unkBody = document.getElementById("replayOppUnknownMovesBody");
    const customSection = document.getElementById("replayOppCustomMappingsSection");
    const customBody = document.getElementById("replayOppCustomMappingsBody");
    if (!usageBody || !unkBody) return;

    const oppChar = (oppUsage && oppUsage.character) || state.replay.opponentFilter || "상대";
    if (headingEl) headingEl.textContent = `P2(상대: ${oppChar}) 기술 사용 빈도 TOP`;
    if (unkHeadingEl) unkHeadingEl.textContent = `P2(${oppChar}) 미등록 move_id 매핑`;

    if (!oppUsage || Number(oppUsage.total_activations || 0) === 0) {
      if (metaEl) metaEl.textContent = "발동 기록 없음";
      usageBody.innerHTML = `<p class="meta-muted">집계된 P2(${escapeHtml(oppChar)}) 유효 기술 발동 기록이 없습니다.</p>`;
      if (unkCountEl) unkCountEl.textContent = "0종";
      unkBody.innerHTML = `<p class="meta-muted">감지된 P2 미등록 move_id가 없습니다.</p>`;
    } else {
      if (metaEl) {
        metaEl.textContent = `총 ${oppUsage.total_activations}회 (등록 ${oppUsage.known_activation_count} / 미등록 ${oppUsage.unknown_activation_count})`;
      }
      const known = (oppUsage.known_moves || []).slice(0, 10);
      if (known.length === 0) {
        usageBody.innerHTML = `<p class="meta-muted">등록된 P2(${escapeHtml(oppChar)}) 기술이 아직 없습니다. 우측에서 미등록 ID를 매핑하거나 <code>calibrate-opponent</code>를 실행하세요.</p>`;
      } else {
        usageBody.innerHTML = known
          .map((m, idx) => {
            const widthPct = Math.min(100, Math.max(2, Number(m.share_pct || 0)));
            const isCustom = m.mapping_source === "custom";
            const srcBadge = isCustom
              ? `<span class="badge badge-custom">사용자 매핑</span>`
              : `<span class="badge badge-neutral">${escapeHtml(oppChar)} DB</span>`;
            return `
              <div class="usage-row">
                <div class="usage-row-top">
                  <div class="usage-title-group">
                    <span class="mono meta-muted">#${idx + 1}</span>
                    <span class="cmd-cell">${escapeHtml(m.command)}</span>
                    <span>${escapeHtml(m.name || "-")}</span>
                    ${srcBadge}
                  </div>
                  <span class="mono"><strong>${m.count}회</strong></span>
                </div>
                <div class="usage-bar-wrap">
                  <div class="usage-bar-track">
                    <div class="usage-bar-fill ${isCustom ? "custom-fill" : ""}" style="width:${widthPct.toFixed(1)}%"></div>
                  </div>
                  <span class="usage-pct-label mono">${m.share_pct.toFixed(1)}%</span>
                </div>
              </div>
            `;
          })
          .join("");
      }

      const unknowns = oppUsage.unknown_moves || [];
      if (unkCountEl) {
        unkCountEl.textContent =
          unknowns.length > 0
            ? `${unknowns.length}종 (${oppUsage.unknown_activation_count}회) 미등록`
            : "모두 매핑 완료";
      }
      if (unknowns.length === 0) {
        unkBody.innerHTML = `<p class="meta-muted">감지된 P2(${escapeHtml(oppChar)}) 미등록 move_id가 없습니다.</p>`;
      } else {
        unkBody.innerHTML = unknowns
          .slice(0, 10)
          .map((unk) => {
            const sampleText = (unk.sample_frames || [])
              .slice(0, 3)
              .map((s) => `${s.match_id}#F${s.frame}`)
              .join(", ");
            return `
              <div class="unknown-move-row" data-move-id="${unk.move_id}" data-character="${escapeHtml(oppChar)}">
                <div class="unknown-move-head">
                  <div>
                    <span class="cmd-cell mono">p2_move_id #${unk.move_id}</span>
                    <span class="badge badge-warn">${unk.count}회 (${unk.share_pct.toFixed(1)}%)</span>
                  </div>
                  <span class="meta-muted mono">${escapeHtml(sampleText || "-")}</span>
                </div>
                <div class="mapping-inline-form">
                  <input type="text" class="mapping-input mapping-cmd-input" placeholder="커맨드 (예: d+2)" aria-label="P2 move_id ${unk.move_id} 커맨드" />
                  <input type="text" class="mapping-input mapping-name-input" placeholder="기술명 (선택)" aria-label="P2 move_id ${unk.move_id} 기술명" />
                  <button type="button" class="btn btn-primary btn-sm save-opp-mapping-btn" data-move-id="${unk.move_id}" data-character="${escapeHtml(oppChar)}">매핑 저장</button>
                </div>
              </div>
            `;
          })
          .join("");
      }
    }

    const savedMaps = oppCustomMappings || [];
    if (customSection && customBody) {
      if (savedMaps.length === 0) {
        customSection.classList.add("hidden");
        customBody.innerHTML = "";
      } else {
        customSection.classList.remove("hidden");
        customBody.innerHTML = savedMaps
          .map(
            (cm) => `
              <div class="custom-mapping-row" data-move-id="${cm.move_id}" data-character="${escapeHtml(cm.character || oppChar)}">
                <div class="mapping-inline-form">
                  <span class="cmd-cell mono">#${cm.move_id}</span>
                  <input type="text" class="mapping-input mapping-cmd-input" value="${escapeHtml(cm.command)}" aria-label="P2 커스텀 매핑 #${cm.move_id} 커맨드" />
                  <input type="text" class="mapping-input mapping-name-input" value="${escapeHtml(cm.name || "")}" placeholder="기술명" aria-label="P2 커스텀 매핑 #${cm.move_id} 기술명" />
                  <button type="button" class="btn btn-secondary btn-sm update-opp-mapping-btn" data-move-id="${cm.move_id}" data-character="${escapeHtml(cm.character || oppChar)}">수정</button>
                  <button type="button" class="btn btn-danger-ghost btn-sm delete-opp-mapping-btn" data-move-id="${cm.move_id}" data-character="${escapeHtml(cm.character || oppChar)}">삭제</button>
                </div>
              </div>
            `
          )
          .join("");
      }
    }
  }

  async function submitMoveMapping(
    moveId,
    command,
    name,
    character = "Leo",
    statusElId = "replayMappingStatus"
  ) {
    const statusEl = document.getElementById(statusElId);
    if (statusEl) {
      statusEl.classList.remove("error");
      statusEl.textContent = command ? "매핑 저장 중..." : "매핑 삭제 중...";
    }
    try {
      const resp = await fetch("/api/move-mapping", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          character: character || "Leo",
          move_id: Number(moveId),
          command: command || "",
          name: name || "",
          note: "",
        }),
      });
      const data = await resp.json();
      if (!resp.ok || !data.ok) {
        throw new Error(data.error || `HTTP ${resp.status}`);
      }
      await refreshReplayUsageOnly();
      if (statusEl) {
        statusEl.textContent = data.deleted
          ? `[${character}] #${moveId} 매핑 삭제됨`
          : `[${character}] #${moveId} → ${command} 저장됨`;
      }
    } catch (err) {
      if (statusEl) {
        statusEl.classList.add("error");
        statusEl.textContent = `오류: ${err.message}`;
      }
    }
  }

  function renderReplayDemo(data) {
    document.getElementById("replayBanner").textContent = data.banner_message;
    const ov = data.overview;
    const vc = ov.verdict_counts || {};

    document.getElementById("replayOverviewGrid").innerHTML = `
      <div class="kpi-card">
        <div class="kpi-label">분석 매치 (${data.is_demo ? "시뮬레이션" : "실전 DB"})</div>
        <div class="kpi-value">${ov.match_count}판</div>
        <div class="kpi-sub">총 교전 ${ov.turn_count}턴</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">누적 순대미지</div>
        <div class="kpi-value frame-pos">${ov.total_net_damage >= 0 ? "+" : ""}${ov.total_net_damage}</div>
        <div class="kpi-sub">분석 매치 기준</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">정당 판단 / 의도적 도박</div>
        <div class="kpi-value">${vc.valid_read || 0} / ${vc.calculated_gamble || 0}</div>
        <div class="kpi-sub">파워 크러시·회피기 오탐 차단</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">교정 필요 경고</div>
        <div class="kpi-value frame-neg-punish">${(vc.unjustified_risk || 0) + (vc.autopilot_repeat || 0) + (vc.string_risk || 0)}건</div>
        <div class="kpi-sub">무근거 ${vc.unjustified_risk || 0} · 연타 ${vc.autopilot_repeat || 0} · 연계손실 ${vc.string_risk || 0}</div>
      </div>
    `;

    renderReplayMoveUsage(data.move_usage, data.custom_mappings);
    renderReplayOpponentUsage(
      data.opponent_usage || (data.move_usage && data.move_usage.opponent_usage),
      data.opponent_custom_mappings || []
    );

    document.getElementById("replayEvBody").innerHTML = (data.advantage_ev || [])
      .map(
        (r) => `
          <tr>
            <td>${escapeHtml(r.label)}</td>
            <td class="num">${r.count}</td>
            <td class="num">${r.pick_rate.toFixed(1)}%</td>
            <td class="num">${r.success_rate.toFixed(1)}%</td>
            <td class="num">${r.edmg.toFixed(2)}</td>
          </tr>
        `
      )
      .join("");

    const pa = data.punish_analysis;
    document.getElementById("replayPunishExcluded").textContent =
      `사거리 경계 ${pa.borderline_excluded_count}건 / 원거리 가드백 불가 ${pa.pushback_safe_excluded_count}건 제외`;
    document.getElementById("replayPunishBody").innerHTML = (pa.confirmed_misses || [])
      .map((m) => {
        const oppDisplay = m.opponent_move_label
          ? `${escapeHtml(m.opponent_move_label)}`
          : `${m.opp_last_block_adv}F`;
        const recs =
          m.recommended_leo_punish && m.recommended_leo_punish.length > 0
            ? m.recommended_leo_punish
            : m.top_recommendations || [];
        return `
          <tr>
            <td class="mono">${escapeHtml(m.match_id)} #${m.start_frame}</td>
            <td>${escapeHtml(m.guard_stance_label)}</td>
            <td class="frame-neg-punish">${oppDisplay}</td>
            <td>${escapeHtml(m.used_move_label)}</td>
            <td>${recs.map((c) => `<code>${escapeHtml(c)}</code>`).join(", ")}</td>
          </tr>
        `;
      })
      .join("");

    document.getElementById("replayVerdictDist").textContent =
      `valid_read ${vc.valid_read || 0} / calculated_gamble ${vc.calculated_gamble || 0}`;
    document.getElementById("replayReasoningBody").innerHTML = (data.reasoning_warnings || [])
      .map(
        (w) => `
          <tr>
            <td class="mono">${escapeHtml(w.match_id)} #${w.start_frame}</td>
            <td class="num">${w.frame_adv >= 0 ? "+" : ""}${w.frame_adv}F</td>
            <td class="cmd-cell">${escapeHtml(w.move_label)}</td>
            <td><span class="badge badge-warn">${escapeHtml(w.reasoning_verdict)}</span></td>
            <td class="mono">${escapeHtml(w.inferred_intent)}</td>
          </tr>
        `
      )
      .join("");

    const ad = data.adaptation;
    document.getElementById("replayAdaptationMeta").textContent =
      `초반 ${ad.early_match_count}판 vs 후반 ${ad.late_match_count}판`;
    document.getElementById("replayAdaptationBody").innerHTML = (ad.rows || [])
      .map(
        (r) => `
          <tr>
            <td>${escapeHtml(r.label)}</td>
            <td class="num">${r.early_success_rate.toFixed(1)}% (${r.early_count})</td>
            <td class="num">${r.late_success_rate.toFixed(1)}% (${r.late_count})</td>
            <td class="num">${r.delta_pp !== null ? (r.delta_pp >= 0 ? "+" : "") + r.delta_pp.toFixed(1) + "%p" : "N/A"}</td>
            <td><span class="badge ${r.stagnated ? "badge-warn" : "badge-ok"}">${r.stagnated ? "고착/파훼 위험" : "유지/안정"}</span></td>
          </tr>
        `
      )
      .join("");

    const ca = data.counter_adjustment;
    document.getElementById("replayCounterStrategy").textContent =
      `${ca.strategy || "-"} (${ca.dominant_rate.toFixed(1)}%)`;
    document.getElementById("replayCounterReason").textContent = ca.reason || "";
    document.getElementById("replayCounterBody").innerHTML = (ca.recommended_moves || [])
      .map(
        (m) => `
          <tr>
            <td class="cmd-cell">${escapeHtml(m.command)}</td>
            <td>${escapeHtml(m.name)}</td>
            <td class="num">${m.startup}F</td>
            <td>${escapeHtml(m.hit_level)}</td>
            <td class="num">${m.on_block >= 0 ? "+" : ""}${m.on_block}</td>
            <td class="num">${m.on_hit >= 0 ? "+" : ""}${m.on_hit}</td>
            <td>${escapeHtml(m.remarks || "-")}</td>
          </tr>
        `
      )
      .join("");
  }

  // ---------- Event Binding ----------
  function bindEvents() {
    const legendBtn = document.getElementById("legendToggleBtn");
    if (legendBtn) {
      legendBtn.addEventListener("click", () => {
        const panel = document.getElementById("notationLegendPanel");
        const currentlyHidden = panel ? panel.classList.contains("hidden") : true;
        applyLegendOpen(currentlyHidden, true);
      });
    }

    const evasionBtnRow = document.getElementById("evasionTagButtons");
    if (evasionBtnRow) {
      evasionBtnRow.addEventListener("click", (e) => {
        const btn = e.target.closest(".tag-toggle-btn");
        if (!btn) return;
        const tag = btn.dataset.tag;
        if (!tag) return;

        let current = [...(state.prep.editorTags || [])];
        if (tag === "TRACKS_BOTH") {
          current = current.includes("TRACKS_BOTH") ? [] : ["TRACKS_BOTH"];
        } else {
          current = current.filter((t) => t !== "TRACKS_BOTH");
          if (current.includes(tag)) {
            current = current.filter((t) => t !== tag);
          } else {
            current.push(tag);
          }
        }
        state.prep.editorTags = current;
        renderEvasionTagButtons();
      });
    }

    const saveEvasionBtn = document.getElementById("saveEvasionTagBtn");
    if (saveEvasionBtn) {
      saveEvasionBtn.addEventListener("click", () => submitEvasionTag({ reset: false }));
    }
    const resetEvasionBtn = document.getElementById("resetEvasionTagBtn");
    if (resetEvasionBtn) {
      resetEvasionBtn.addEventListener("click", () => submitEvasionTag({ reset: true }));
    }

    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });

    // Quick opponent buttons (delegated)
    document.getElementById("quickOppButtons").addEventListener("click", (e) => {
      const btn = e.target.closest(".quick-opp-btn");
      if (!btn) return;
      loadPrep(btn.dataset.opp, { limit: state.prep.limit, refresh: false });
    });

    document.getElementById("oppSearchForm").addEventListener("submit", (e) => {
      e.preventDefault();
      const val = document.getElementById("oppInput").value.trim();
      if (val) loadPrep(val, { limit: state.prep.limit, refresh: false });
    });

    document.getElementById("prepRefreshBtn").addEventListener("click", () => {
      loadPrep(state.prep.opponent, { limit: state.prep.limit, refresh: true });
    });

    document.getElementById("prepCategoryPills").addEventListener("click", (e) => {
      const btn = e.target.closest(".pill-btn");
      if (!btn) return;
      state.prep.category = btn.dataset.cat;
      document.querySelectorAll("#prepCategoryPills .pill-btn").forEach((b) => {
        b.classList.toggle("active", b === btn);
      });
      renderPrepList();
    });

    const quickFilterChips = document.getElementById("prepQuickFilterChips");
    if (quickFilterChips) {
      quickFilterChips.addEventListener("click", (e) => {
        const btn = e.target.closest(".pill-btn");
        if (!btn) return;
        state.prep.quickFilter = btn.dataset.quick || "all";
        quickFilterChips.querySelectorAll(".pill-btn").forEach((b) => {
          b.classList.toggle("active", b === btn);
        });
        renderPrepList();
      });
    }

    document.getElementById("prepKeywordInput").addEventListener("input", (e) => {
      state.prep.keyword = e.target.value;
      renderPrepList();
    });

    document.getElementById("prepLimitSelect").addEventListener("change", (e) => {
      const newLimit = Number(e.target.value);
      loadPrep(state.prep.opponent, { limit: newLimit, refresh: false });
    });

    document.getElementById("hidePracticedToggle").addEventListener("change", (e) => {
      state.prep.hidePracticed = e.target.checked;
      renderPrepList();
    });

    // Prep list row click & practice checkbox
    document.getElementById("prepListContainer").addEventListener("click", (e) => {
      const checkbox = e.target.closest(".practice-checkbox");
      if (checkbox) {
        e.stopPropagation();
        setMovePracticed(checkbox.dataset.slug, checkbox.dataset.cmd, checkbox.checked);
        renderPrepList();
        return;
      }
      const row = e.target.closest(".prep-row");
      if (row) {
        selectPrepMove(row.dataset.wavuId, row.dataset.cat);
      }
    });

    // Video speed buttons
    document.querySelectorAll(".speed-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const rate = Number(btn.dataset.rate);
        state.prep.playbackRate = rate;
        document.querySelectorAll(".speed-btn").forEach((b) => {
          b.classList.toggle("active", b === btn);
        });
        const videoEl = document.getElementById("moveVideoPlayer");
        videoEl.playbackRate = rate;
      });
    });

    const videoEl = document.getElementById("moveVideoPlayer");
    videoEl.addEventListener("loadedmetadata", () => {
      videoEl.playbackRate = state.prep.playbackRate;
    });
    videoEl.addEventListener("error", () => {
      if (!videoEl.getAttribute("src")) return;
      videoEl.classList.add("hidden");
      document.getElementById("videoFallbackText").textContent =
        "브라우저에서 MP4 스트림을 직접 재생하지 못했습니다. 아래 Okizeme/Wavu 원본 링크로 확인하세요.";
      document.getElementById("videoFallbackLinks").innerHTML =
        document.getElementById("videoExternalLinks").innerHTML;
      document.getElementById("videoPlaceholder").classList.remove("hidden");
    });

    // Tab 2: Sync & Load & Open Prep button
    document.getElementById("syncWankForm").addEventListener("submit", syncWankFromUI);
    document.getElementById("loadMatchupsBtn").addEventListener("click", loadMatchups);
    document.getElementById("weakestMatchupsBody").addEventListener("click", (e) => {
      const btn = e.target.closest(".open-prep-btn");
      if (!btn) return;
      const opp = btn.dataset.opp;
      switchTab("prep");
      loadPrep(opp, { limit: state.prep.limit, refresh: false });
    });

    // Tab 3: Leo Cheatsheet filters
    document.getElementById("leoStanceFilter").addEventListener("click", (e) => {
      const btn = e.target.closest(".pill-btn");
      if (!btn) return;
      state.cheatsheet.filter = btn.dataset.filter;
      document.querySelectorAll("#leoStanceFilter .pill-btn").forEach((b) => {
        b.classList.toggle("active", b === btn);
      });
      renderLeoAllMovesTable();
    });
    document.getElementById("leoDiffSelect").addEventListener("change", (e) => {
      state.cheatsheet.maxDiff = Number(e.target.value);
      renderLeoAllMovesTable();
    });
    document.getElementById("leoSearchInput").addEventListener("input", (e) => {
      state.cheatsheet.keyword = e.target.value;
      renderLeoAllMovesTable();
    });

    // Tab 4: Replay Opponent filter & Unknown/Custom move_id mapping handlers
    const replayOppFilter = document.getElementById("replayOpponentFilter");
    if (replayOppFilter) {
      replayOppFilter.addEventListener("change", (e) => {
        state.replay.opponentFilter = e.target.value;
        refreshReplayUsageOnly().catch((err) => {
          const st = document.getElementById("replayMappingStatus");
          if (st) {
            st.classList.add("error");
            st.textContent = `필터 오류: ${err.message}`;
          }
        });
      });
    }

    const replayUnknownBody = document.getElementById("replayUnknownMovesBody");
    if (replayUnknownBody) {
      replayUnknownBody.addEventListener("click", (e) => {
        const btn = e.target.closest(".save-mapping-btn");
        if (!btn) return;
        const row = btn.closest(".unknown-move-row");
        if (!row) return;
        const cmd = row.querySelector(".mapping-cmd-input")?.value.trim() || "";
        const name = row.querySelector(".mapping-name-input")?.value.trim() || "";
        if (!cmd) {
          const statusEl = document.getElementById("replayMappingStatus");
          if (statusEl) {
            statusEl.classList.add("error");
            statusEl.textContent = "커맨드를 입력해 주세요.";
          }
          return;
        }
        submitMoveMapping(
          btn.dataset.moveId,
          cmd,
          name,
          btn.dataset.character || "Leo",
          "replayMappingStatus"
        );
      });
    }

    const replayCustomBody = document.getElementById("replayCustomMappingsBody");
    if (replayCustomBody) {
      replayCustomBody.addEventListener("click", (e) => {
        const updBtn = e.target.closest(".update-mapping-btn");
        if (updBtn) {
          const row = updBtn.closest(".custom-mapping-row");
          if (!row) return;
          const cmd = row.querySelector(".mapping-cmd-input")?.value.trim() || "";
          const name = row.querySelector(".mapping-name-input")?.value.trim() || "";
          submitMoveMapping(
            updBtn.dataset.moveId,
            cmd,
            name,
            updBtn.dataset.character || "Leo",
            "replayMappingStatus"
          );
          return;
        }
        const delBtn = e.target.closest(".delete-mapping-btn");
        if (delBtn) {
          submitMoveMapping(
            delBtn.dataset.moveId,
            "",
            "",
            delBtn.dataset.character || "Leo",
            "replayMappingStatus"
          );
        }
      });
    }

    const replayOppUnknownBody = document.getElementById("replayOppUnknownMovesBody");
    if (replayOppUnknownBody) {
      replayOppUnknownBody.addEventListener("click", (e) => {
        const btn = e.target.closest(".save-opp-mapping-btn");
        if (!btn) return;
        const row = btn.closest(".unknown-move-row");
        if (!row) return;
        const cmd = row.querySelector(".mapping-cmd-input")?.value.trim() || "";
        const name = row.querySelector(".mapping-name-input")?.value.trim() || "";
        if (!cmd) {
          const statusEl = document.getElementById("replayOppMappingStatus");
          if (statusEl) {
            statusEl.classList.add("error");
            statusEl.textContent = "커맨드를 입력해 주세요.";
          }
          return;
        }
        submitMoveMapping(
          btn.dataset.moveId,
          cmd,
          name,
          btn.dataset.character || state.replay.opponentFilter || "Jin",
          "replayOppMappingStatus"
        );
      });
    }

    const replayOppCustomBody = document.getElementById("replayOppCustomMappingsBody");
    if (replayOppCustomBody) {
      replayOppCustomBody.addEventListener("click", (e) => {
        const updBtn = e.target.closest(".update-opp-mapping-btn");
        if (updBtn) {
          const row = updBtn.closest(".custom-mapping-row");
          if (!row) return;
          const cmd = row.querySelector(".mapping-cmd-input")?.value.trim() || "";
          const name = row.querySelector(".mapping-name-input")?.value.trim() || "";
          submitMoveMapping(
            updBtn.dataset.moveId,
            cmd,
            name,
            updBtn.dataset.character || state.replay.opponentFilter || "Jin",
            "replayOppMappingStatus"
          );
          return;
        }
        const delBtn = e.target.closest(".delete-opp-mapping-btn");
        if (delBtn) {
          submitMoveMapping(
            delBtn.dataset.moveId,
            "",
            "",
            delBtn.dataset.character || state.replay.opponentFilter || "Jin",
            "replayOppMappingStatus"
          );
        }
      });
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    initLegendDrawer();
    bindEvents();
    initHealthAndQuickOpponents();
  });
})();
