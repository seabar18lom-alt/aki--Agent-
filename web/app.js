/* aki-agent v1.21.0 — 「PC 리모컨」 4탭 웹/PWA 리모컨 (PC 데크 · 에이전트 · 승인 · 설정)
 *
 * - 에이전트 이름·초상·강조색·탭 구성은 서버 블루프린트(GET /api/blueprint)로 주입받는다.
 * - PC 데크(볼륨·미디어·잠금·절전·버튼판·시스템 요약)는 에이전트와 독립적으로 동작한다.
 * - 채팅 로그는 localStorage에 보관해 뒤로가기·새로고침 뒤에도 유지한다.
 */
const STORAGE_KEY = "aki_remote_token_v1";
const CHAT_LOG_KEY = "aki_remote_chatlog_v1";
const APPROVAL_LOG_KEY = "aki_remote_approval_log_v1";
const MAX_CHAT_ENTRIES = 80;

const $ = (id) => document.getElementById(id);

const TABS = ["deck", "agent", "approvals", "settings"];

const DEFAULT_BLUEPRINT = {
  ok: true,
  schema_version: 1,
  blueprint_id: "aki-default",
  app_name: "PC 리모컨",
  agent: {
    name: "아키",
    avatar: "/aki-avatar.png",
    accent: "#5CE1E6",
    accent2: "#B692F6",
    endpoint: "/api/chat",
    greeting: "안녕! 폰에서 바로 말 걸거나 명령을 보내 줘. 피클을 거치지 않고 아키가 직접 응답할게.",
  },
  tabs: [
    { id: "deck", icon: "🖥️", label: "PC 데크" },
    { id: "agent", icon: "✨", label: "아키" },
    { id: "approvals", icon: "🛡️", label: "승인" },
    { id: "settings", icon: "⚙️", label: "설정" },
  ],
  features: { deck_power: true, live_capture: true, screen_look: true },
  deck: { power_enabled: true, default_board: [] },
  source: "default",
};

const state = {
  token: localStorage.getItem(STORAGE_KEY) || "",
  activeTab: "deck",
  status: null,
  system: null,
  blueprint: null,
  features: { deck_power: true, live_capture: true, screen_look: true },
  deck: null,
  boardDraft: [],
  approvals: [],
  approvalResults: {},
  deciding: new Set(),
  sending: false,
  chatAbort: null,
  lastApprovalId: "",
  chatEntries: [],
  lastAudioObjectUrl: null,
  lastCaptureObjectUrl: null,
  captureBusy: false,
  captureTimer: null,
  deferredInstallPrompt: null,
  recognition: null,
  listening: false,
  confirmResolver: null,
  toastTimer: null,
  // v1.19.2: 🔊 아키 목소리 크기 슬라이더 (voice.output_volume 0.0~1.5)
  voiceVolume: 1.0,
  voiceVolumeTimer: null,
  voiceVolumeSaving: false,
  // v1.20.0: 🎙 PC 마이크 수음(음소거) 상태
  mic: { muted: false, enabled: true, label: "" },
  micBusy: false,
  // v1.21.0: 🌙 밤 조용 모드(모니터 끄기/켜기 · 시스템 음소거) — GET/POST /api/quiet
  quiet: { supported: true, enabled: true, verified: false, muted: null, volume: null, quiet_on: false, last_monitor: null, errors: [] },
  quietBusy: false,
  quietError: "",
};

// Android APK WebView 안에서 실행 중이면 우하단 플로팅 칩과 겹치지 않도록 아래 여백을 늘린다.
if (/AkiRemoteAndroid/i.test(navigator.userAgent || "")) {
  document.documentElement.classList.add("apk");
}

function formatKstTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  try {
    return new Intl.DateTimeFormat("ko-KR", {
      timeZone: "Asia/Seoul",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hour12: false,
    }).format(d);
  } catch {
    return d.toLocaleString();
  }
}

function esc(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function hexToRgba(hex, alpha) {
  const m = /^#([0-9a-fA-F]{6})$/.exec(String(hex || ""));
  if (!m) return `rgba(92, 225, 230, ${alpha})`;
  const n = parseInt(m[1], 16);
  return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${alpha})`;
}

function showToast(text, ms = 2400) {
  const el = $("toast");
  if (!el) return;
  el.textContent = String(text ?? "");
  el.classList.remove("hidden");
  if (state.toastTimer) clearTimeout(state.toastTimer);
  state.toastTimer = setTimeout(() => el.classList.add("hidden"), ms);
}

function setConnBadge(text, cls = "") {
  const el = $("connBadge");
  if (!el) return;
  el.textContent = text;
  el.className = "conn-pill" + (cls ? ` ${cls}` : "");
}

/* =========================================================================
   탭 전환 (4탭 · 히스토리 연동으로 Android 뒤로가기 = 이전 탭)
   ========================================================================= */
function viewIdForTab(tab) {
  if (tab === "agent") return "agentView";
  if (tab === "approvals") return "approvalsView";
  if (tab === "settings") return "settingsView";
  return "deckView";
}

function buttonIdForTab(tab) {
  if (tab === "agent") return "tabAgentBtn";
  if (tab === "approvals") return "tabApprovalsBtn";
  if (tab === "settings") return "tabSettingsBtn";
  return "tabDeckBtn";
}

function switchTab(tab, { push = true, fromPop = false } = {}) {
  const target = TABS.includes(tab) ? tab : "deck";
  state.activeTab = target;
  TABS.forEach((t) => {
    $(viewIdForTab(t))?.classList.toggle("hidden", t !== target);
    const btn = $(buttonIdForTab(t));
    if (btn) {
      const on = t === target;
      btn.classList.toggle("active", on);
      btn.setAttribute("aria-selected", String(on));
    }
  });
  if (push && !fromPop) {
    try {
      history.pushState({ tab: target }, "", `#${target}`);
    } catch {
      /* WebView에서 history API가 막혀도 탭 전환은 계속한다 */
    }
  }
  if (target !== "agent") stopLiveCapture();
  else syncLiveCapture();

  if (state.token) {
    if (target === "deck") {
      fetchSystem();
      fetchQuiet();
    }
    if (target === "approvals") fetchApprovals();
    if (target === "settings") {
      fetchDeck();
      fetchVoiceVolume();
    }
  }
  if (target === "settings" && !state.token) {
    $("authCard")?.classList.remove("hidden");
  }
}

function openConnectionSettings() {
  switchTab("settings");
  const card = $("authCard");
  if (card) {
    try {
      card.scrollIntoView({ behavior: "smooth", block: "start" });
    } catch {
      card.scrollIntoView();
    }
  }
  $("tokenInput")?.focus?.();
}

/* =========================================================================
   API 공통
   ========================================================================= */
async function apiFetch(path, opts = {}) {
  const headers = { ...(opts.headers || {}) };
  if (state.token && !opts.skipAuth) {
    headers["Authorization"] = `Bearer ${state.token}`;
    headers["X-Aki-Token"] = state.token;
  }
  const res = await fetch(path, { ...opts, headers });
  let data = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }
  if (res.status === 401 && !opts.skipAuth) {
    setConnBadge("인증 실패", "err");
    $("authCard")?.classList.remove("hidden");
    openConnectionSettings();
    const err = new Error(data?.error || "인증 토큰이 올바르지 않습니다 (401).");
    err.status = 401;
    throw err;
  }
  if (!res.ok) {
    const err = new Error(data?.error || `HTTP ${res.status}`);
    err.status = res.status;
    err.payload = data;
    throw err;
  }
  return data;
}

/* =========================================================================
   블루프린트(에이전트 이름·초상·강조색·탭 주입)
   ========================================================================= */
function sourceLabel(source) {
  if (source === "agent-config") return "에이전트 설정";
  if (source === "agent-factory") return "Agent Factory";
  if (String(source || "").startsWith("file:")) return "블루프린트 파일";
  if (source === "injected") return "주입됨";
  return "기본";
}

function applyBlueprint(bp) {
  if (!bp || typeof bp !== "object") bp = DEFAULT_BLUEPRINT;
  state.blueprint = bp;
  const appName = bp.app_name || "PC 리모컨";
  const agent = bp.agent || {};
  const agentName = agent.name || "아키";
  const accent = /^#[0-9A-Fa-f]{6}$/.test(agent.accent || "") ? agent.accent : "#5CE1E6";
  const accent2 = /^#[0-9A-Fa-f]{6}$/.test(agent.accent2 || "") ? agent.accent2 : "#B692F6";

  document.documentElement.style.setProperty("--accent", accent);
  document.documentElement.style.setProperty("--accent2", accent2);
  document.documentElement.style.setProperty("--accent-soft", hexToRgba(accent, 0.16));
  document.documentElement.style.setProperty("--accent-border", hexToRgba(accent, 0.42));
  document.documentElement.style.setProperty("--accent-glow", hexToRgba(accent, 0.32));

  if ($("appTitle")) $("appTitle").textContent = appName;
  document.title = `${appName} · ${agentName}`;
  if ($("agentName")) $("agentName").textContent = agentName;
  if ($("tabAgentLabel")) $("tabAgentLabel").textContent = agentName;
  if ($("commandTitle")) $("commandTitle").textContent = `🎙️ ${agentName}에게 직접 명령`;
  if ($("agentAvatarImg") && agent.avatar) {
    $("agentAvatarImg").src = agent.avatar;
    $("agentAvatarImg").alt = `${agentName} 초상`;
  }
  if ($("chatInput")) $("chatInput").placeholder = `${agentName}에게 바로 말하거나 명령 입력...`;
  if ($("blueprintSourceTag")) $("blueprintSourceTag").textContent = sourceLabel(bp.source);

  state.features = { deck_power: true, live_capture: true, screen_look: true, ...(bp.features || {}) };
  $("cardPower")?.classList.toggle("hidden", state.features.deck_power === false);
  $("btnAskScreen")?.classList.toggle("hidden", state.features.screen_look === false);
  $("captureLiveToggle")?.closest(".live-toggle")?.classList.toggle("hidden", state.features.live_capture === false);

  applyBlueprintTabs(bp.tabs);
  renderChatLog();
}

function applyBlueprintTabs(tabs) {
  const bar = document.querySelector(".tabbar");
  if (!bar || !Array.isArray(tabs) || !tabs.length) return;
  const byId = {};
  document.querySelectorAll(".tab-btn").forEach((b) => {
    byId[b.dataset.tab] = b;
  });
  const enabled = [];
  tabs.forEach((t) => {
    const id = typeof t === "string" ? t : t && t.id;
    if (!id || !TABS.includes(id) || enabled.includes(id)) return;
    enabled.push(id);
  });
  if (!enabled.includes("deck")) enabled.unshift("deck");
  TABS.forEach((id) => {
    const btn = byId[id];
    if (!btn) return;
    btn.classList.toggle("hidden", !enabled.includes(id));
  });
  // 블루프린트가 정한 순서대로 버튼을 재배치한다.
  enabled.forEach((id) => {
    if (byId[id]) bar.appendChild(byId[id]);
  });
  if (!enabled.includes(state.activeTab)) switchTab("deck", { push: false });
}

async function loadBlueprint() {
  if (!state.token) return;
  try {
    const bp = await apiFetch("/api/blueprint");
    if (bp && bp.ok) applyBlueprint(bp);
  } catch {
    /* 블루프린트를 못 받아도 기본값으로 UI는 동작한다 */
  }
}

function defaultBoardFromBlueprint() {
  const d = state.blueprint?.deck;
  return d && Array.isArray(d.default_board) ? d.default_board : [];
}

/* =========================================================================
   PC 데크 — 시스템 요약 · 볼륨/미디어 · 전원 · 버튼판
   ========================================================================= */
function setGauge(valId, barId, pct, labelText) {
  const valEl = $(valId);
  const barEl = $(barId);
  if (valEl) valEl.textContent = labelText;
  if (barEl) {
    const clamped = typeof pct === "number" && Number.isFinite(pct) ? Math.max(0, Math.min(100, pct)) : 0;
    barEl.style.width = `${clamped}%`;
  }
}

function renderSystem(data) {
  state.system = data;
  const st = data.stats || {};
  const cpuPct = st.cpu_percent;
  setGauge("valCpu", "barCpu", cpuPct, typeof cpuPct === "number" ? `${Math.round(cpuPct)}%` : "—");

  const ramPct = st.ram_percent;
  const ramText =
    typeof st.ram_used_gb === "number" && typeof st.ram_total_gb === "number"
      ? `${st.ram_used_gb.toFixed(1)}/${st.ram_total_gb.toFixed(0)}GB`
      : typeof ramPct === "number"
      ? `${Math.round(ramPct)}%`
      : "—";
  setGauge("valRam", "barRam", ramPct, ramText);

  const vramPct = st.vram_percent;
  const vramText =
    typeof st.vram_used_mb === "number" && typeof st.vram_total_mb === "number"
      ? `${(st.vram_used_mb / 1024).toFixed(1)}/${(st.vram_total_mb / 1024).toFixed(0)}GB`
      : "—";
  setGauge("valVram", "barVram", vramPct, vramText);

  const gpuPct = st.gpu_percent;
  setGauge("valGpu", "barGpu", gpuPct, typeof gpuPct === "number" ? `${Math.round(gpuPct)}%` : "—");

  if ($("gpuNameLine")) {
    $("gpuNameLine").textContent = st.gpu_name
      ? `GPU · ${st.gpu_name}`
      : st.gpu_error
      ? `GPU 미감지 (${st.gpu_error})`
      : "GPU 정보 없음";
  }

  const disk = data.disk;
  if (disk && typeof disk.percent === "number") {
    const diskText = `${Number(disk.used_gb || 0).toFixed(0)}/${Number(disk.total_gb || 0).toFixed(0)}GB`;
    setGauge("valDisk", "barDisk", disk.percent, diskText);
    if ($("diskLine")) {
      $("diskLine").textContent = `디스크 ${disk.drive || ""} · 여유 ${Number(disk.free_gb || 0).toFixed(0)}GB (${Math.round(disk.percent)}% 사용)`;
    }
  } else {
    setGauge("valDisk", "barDisk", 0, "—");
    if ($("diskLine")) $("diskLine").textContent = "디스크 정보 없음";
  }
}

async function fetchSystem() {
  if (!state.token) return;
  try {
    const data = await apiFetch("/api/system");
    renderSystem(data);
  } catch (err) {
    if (err && err.status !== 401) {
      if ($("pcHostMeta")) $("pcHostMeta").textContent = "연결 오류";
      if ($("gpuNameLine")) $("gpuNameLine").textContent = `시스템 정보 오류: ${err.message}`;
    }
  }
}

async function deckAction(body, pendingMsg = "실행 중...") {
  if (!state.token) {
    openConnectionSettings();
    return;
  }
  const fb = $("deckFeedback");
  if (fb) fb.textContent = pendingMsg;
  try {
    const res = await apiFetch("/api/deck/action", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const msg = res.message || "완료";
    if (fb) fb.textContent = msg;
    showToast(msg);
  } catch (err) {
    if (fb) fb.textContent = `오류: ${err.message}`;
    showToast(`❌ ${err.message}`, 3200);
  }
}

function renderBoard() {
  const grid = $("boardGrid");
  const empty = $("boardEmpty");
  if (!grid) return;
  const items = Array.isArray(state.deck?.board) ? state.deck.board : [];
  grid.innerHTML = "";
  empty?.classList.toggle("hidden", items.length > 0);
  items.forEach((item) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "board-item";
    btn.dataset.kind = item.kind || "url";
    btn.title = item.kind === "app" ? `PC에서 ${item.target} 실행` : item.target;
    const ico = document.createElement("span");
    ico.className = "deck-ico";
    ico.setAttribute("aria-hidden", "true");
    ico.textContent = item.icon || "▶";
    const lbl = document.createElement("span");
    lbl.className = "deck-lbl";
    lbl.textContent = item.label || item.target;
    btn.appendChild(ico);
    btn.appendChild(lbl);
    btn.onclick = () => {
      const body =
        item.kind === "app"
          ? { action: "open_app", alias: item.target }
          : { action: "open_url", url: item.target };
      deckAction(body, `${item.label} 여는 중...`);
    };
    grid.appendChild(btn);
  });
}

async function fetchDeck() {
  if (!state.token) return;
  try {
    const d = await apiFetch("/api/deck");
    state.deck = d;
    if (!Array.isArray(d.board) || !d.board.length) {
      // 저장된 버튼판이 비어 있고 서버가 준 게 없으면 블루프린트 기본 버튼판을 보여 준다.
      if (!Array.isArray(d.board)) d.board = defaultBoardFromBlueprint();
    }
    if (d.power_enabled === false) $("cardPower")?.classList.add("hidden");
    renderBoard();
    state.boardDraft = (d.board || []).map((x) => ({ ...x }));
    renderBoardEditor();
    renderAllowedApps();
  } catch (err) {
    if (err && err.status !== 401) {
      if ($("deckFeedback")) $("deckFeedback").textContent = `버튼판 불러오기 실패: ${err.message}`;
    }
  }
}

/* ----- 확인 모달 (화면 잠금 · 절전 · 긴급 정지) ----- */
function confirmAction({ title, body, okText = "확인", danger = false }) {
  return new Promise((resolve) => {
    const modal = $("confirmModal");
    if (!modal) {
      resolve(false);
      return;
    }
    if ($("confirmTitle")) $("confirmTitle").textContent = title || "확인";
    if ($("confirmBody")) $("confirmBody").textContent = body || "";
    const okBtn = $("confirmOkBtn");
    if (okBtn) {
      okBtn.textContent = okText;
      okBtn.classList.toggle("danger", Boolean(danger));
      okBtn.classList.toggle("primary", !danger);
    }
    state.confirmResolver = resolve;
    modal.classList.remove("hidden");
    okBtn?.focus?.();
  });
}

function closeConfirm(result) {
  $("confirmModal")?.classList.add("hidden");
  const resolve = state.confirmResolver;
  state.confirmResolver = null;
  if (typeof resolve === "function") resolve(Boolean(result));
}

async function requestPowerAction(action) {
  if (!state.token) {
    openConnectionSettings();
    return;
  }
  const isLock = action === "lock";
  const ok = await confirmAction({
    title: isLock ? "🔒 PC 화면을 잠글까요?" : "🌙 PC를 절전 모드로 보낼까요?",
    body: isLock
      ? "PC가 즉시 잠금 화면으로 전환돼요. 원격 연결은 그대로 유지됩니다."
      : "PC가 절전에 들어가면 원격 연결이 끊기고, 켜져 있던 작업이 멈출 수 있어요.",
    okText: isLock ? "화면 잠금" : "절전",
    danger: !isLock,
  });
  if (!ok) return;
  await deckAction({ action, confirm: true }, isLock ? "화면을 잠그는 중..." : "절전 모드로 전환 중...");
}

/* =========================================================================
   v1.21.0 🌙 밤 조용 모드 — PC 데크(모니터 끄기/켜기 · 시스템 음소거)
   ========================================================================= */
function quietPercent(vol) {
  const n = Number(vol);
  if (!Number.isFinite(n)) return null;
  return Math.max(0, Math.min(100, Math.round(n * 100)));
}

function renderQuietState(q) {
  const data = q && typeof q === "object" ? q : {};
  const enabled = data.enabled !== false;
  const supported = data.supported !== false;
  const verified = Boolean(data.verified) && data.ok !== false;
  const muted = verified && typeof data.muted === "boolean" ? data.muted : null;
  const volume = verified && typeof data.volume === "number" ? data.volume : null;
  const lastMonitor = data.last_monitor && typeof data.last_monitor === "object" ? data.last_monitor : null;
  state.quiet = {
    enabled,
    supported,
    verified,
    muted,
    volume,
    quiet_on: Boolean(data.quiet_on),
    last_monitor: lastMonitor,
    errors: Array.isArray(data.errors) ? data.errors : [],
  };

  const tag = $("quietStateTag");
  if (tag) {
    if (!supported) tag.textContent = "지원 안 함";
    else if (!enabled) tag.textContent = "설정에서 꺼짐";
    else if (!verified) tag.textContent = "확인 불가";
    else if (state.quiet.quiet_on) tag.textContent = "🌙 켜짐";
    else if (muted === true) tag.textContent = "🔇 음소거됨";
    else tag.textContent = "꺼짐";
  }
  if ($("quietMuteChip")) {
    $("quietMuteChip").textContent = muted === true ? "🔇 음소거됨" : muted === false ? "🔊 소리 켜짐" : "🔇 상태 확인 불가";
  }
  if ($("quietVolumeChip")) {
    const pct = quietPercent(volume);
    $("quietVolumeChip").textContent = pct !== null ? `🔉 볼륨 ${pct}%` : "🔉 볼륨 —";
  }
  if ($("quietMonitorChip")) {
    if (lastMonitor && lastMonitor.action) {
      const word = lastMonitor.action === "off" ? "끄기" : "켜기";
      $("quietMonitorChip").textContent = `🖥️ 화면 ${word} 요청함(확인 불가)`;
    } else {
      $("quietMonitorChip").textContent = "🖥️ 화면 요청 기록 없음";
    }
  }
  const muteBtn = $("btnQuietMuteToggle");
  if (muteBtn) {
    const on = muted === true;
    muteBtn.classList.toggle("on", on);
    muteBtn.classList.toggle("muted", on);
    muteBtn.classList.toggle("off", !on);
    muteBtn.setAttribute("aria-pressed", String(on));
    muteBtn.disabled = state.quietBusy || !enabled || !supported;
  }
  if ($("quietMuteToggleText")) {
    $("quietMuteToggleText").textContent = muted === true ? "음소거 켜짐" : muted === false ? "소리 켜짐" : "음소거";
  }
  if ($("quietMuteHint")) {
    if (!supported) $("quietMuteHint").textContent = "Windows PC에서만 동작해요";
    else if (!enabled) $("quietMuteHint").textContent = "설정에서 원격 제어가 꺼져 있어요";
    else if (!verified) $("quietMuteHint").textContent = "PC 소리 상태를 읽지 못했어요";
    else if (muted === true) $("quietMuteHint").textContent = "PC 소리 꺼짐 · 눌러서 켜기";
    else $("quietMuteHint").textContent = "PC 소리 켜짐 · 눌러서 음소거";
  }
  ["btnQuietOn", "btnQuietOff", "btnMonitorOff", "btnMonitorOn"].forEach((id) => {
    const b = $(id);
    if (b) b.disabled = state.quietBusy || !enabled || !supported;
  });
  if ($("quietHint")) {
    const errs = state.quiet.errors.filter(Boolean);
    if (state.quietError) {
      $("quietHint").textContent = `❌ ${state.quietError}`;
    } else if (!enabled) {
      $("quietHint").textContent = "설정(remote_api.deck_allow_quiet=false)에서 조용 모드 원격 제어가 꺼져 있어요.";
    } else if (!supported) {
      $("quietHint").textContent = "밤 조용 모드는 Windows PC에서만 동작해요.";
    } else if (!verified && errs.length) {
      $("quietHint").textContent = `소리 상태를 읽지 못했어요: ${errs.join("; ")}`;
    } else if (data.note) {
      $("quietHint").textContent = String(data.note);
    } else {
      $("quietHint").textContent = "화면이 실제로 꺼졌는지는 원격에서 확인할 수 없어요 — 마지막 요청 결과만 보여 줍니다.";
    }
  }
}

function setQuietButtonsDisabled(disabled) {
  ["btnQuietOn", "btnQuietOff", "btnMonitorOff", "btnMonitorOn", "btnQuietMuteToggle"].forEach((id) => {
    const b = $(id);
    if (b) b.disabled = disabled;
  });
}

async function fetchQuiet() {
  if (!state.token) return;
  try {
    const data = await apiFetch("/api/quiet");
    renderQuietState(data);
  } catch (err) {
    if (err && err.status !== 401) {
      if ($("quietStateTag")) $("quietStateTag").textContent = "연결 오류";
      if ($("quietHint")) $("quietHint").textContent = `조용 모드 상태를 읽지 못했어요: ${err.message}`;
    }
  }
}

async function quietAction(body, pendingMsg = "조용 모드 적용 중...") {
  if (!state.token) {
    openConnectionSettings();
    return;
  }
  if (state.quietBusy) return;
  state.quietBusy = true;
  state.quietError = "";
  setQuietButtonsDisabled(true);
  if ($("quietHint")) $("quietHint").textContent = pendingMsg;
  try {
    const res = await apiFetch("/api/quiet", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    state.quietBusy = false;
    state.quietError = "";
    renderQuietState(res);
    showToast(res.message || "조용 모드 적용됨", 2800);
  } catch (err) {
    state.quietBusy = false;
    // 실패 이유는 상태를 다시 읽은 뒤에도 카드 힌트에 남긴다(다음 성공 때 지워진다).
    state.quietError = err.message || "알 수 없는 오류";
    setQuietButtonsDisabled(!state.quiet.enabled || !state.quiet.supported);
    if ($("quietHint")) $("quietHint").textContent = `❌ ${state.quietError}`;
    showToast(`❌ ${state.quietError}`, 3400);
    fetchQuiet();
  }
}

function toggleQuietMute() {
  if (!state.token) {
    openConnectionSettings();
    return;
  }
  // 상태를 모르는 토글은 하지 않는다 — 현재 음소거 상태를 읽은 뒤에만 반대값을 명시적으로 보낸다.
  if (state.quiet.muted === null || state.quiet.muted === undefined) {
    showToast("PC 소리 상태를 아직 알 수 없어요 — 잠시 뒤 다시 눌러 주세요.", 2600);
    return;
  }
  const next = !state.quiet.muted;
  quietAction({ monitor: "keep", mute: next }, next ? "음소거하는 중..." : "음소거 해제 중...");
}

/* =========================================================================
   상태(/api/status) — 에이전트 상태 · 모델 · 디코 · 승인 건수
   ========================================================================= */
function renderStatus(data) {
  state.status = data;
  if (data.version && $("verBadge")) $("verBadge").textContent = `v${data.version}`;
  setConnBadge("연결됨", "ok");

  const aki = data.aki_state || { base: "idle", label: "대기" };
  const base = ["idle", "working", "talking"].includes(aki.base) ? aki.base : "idle";
  const halo = $("avatarHalo");
  if (halo) halo.className = `avatar-halo state-${base}`;
  const badge = $("akiStateBadge");
  if (badge) {
    badge.className = `state-badge state-${base}`;
    badge.textContent = `● ${aki.label || "대기"}`;
  }

  const pilot = data.pilot || {};
  if ($("heroSubtitle")) {
    $("heroSubtitle").textContent = `${data.bind_host}:${data.bind_port} · 파일럿 ${pilot.state_label || "대기"}`;
  }
  if ($("pcHostMeta")) {
    $("pcHostMeta").textContent = `${data.bind_host}:${data.bind_port}`;
  }

  const model = data.model || {};
  const tier = model.tier || "7b";
  const curModel = model.current || "qwen2.5:7b";
  $("btnModel7b")?.classList.toggle("active", tier !== "14b");
  $("btnModel14b")?.classList.toggle("active", tier === "14b");
  if ($("modelHint")) $("modelHint").textContent = curModel;
  if ($("modelMetaPill")) $("modelMetaPill").textContent = `🧠 ${curModel}`;

  renderDiscordState(data.discord_proxy || {});
  renderMicState(data.mic || {});
  updateApprovalCounts(Number(data.approvals_count || 0));

  if ($("statusBox")) {
    $("statusBox").textContent = `Tailscale/로컬 안전 연결 중 (${data.bind_host}:${data.bind_port})`;
  }
  if (data.tailscale_guide && $("tailscaleGuide")) {
    $("tailscaleGuide").textContent = data.tailscale_guide;
  }
}

function renderDiscordState(dp) {
  const enabled = Boolean(dp && dp.enabled);
  const label = (dp && dp.state_label) || (enabled ? "대기" : "꺼짐");
  const btn = $("btnDiscordToggle");
  if (btn) {
    btn.classList.toggle("on", enabled);
    btn.classList.toggle("off", !enabled);
    btn.setAttribute("aria-pressed", String(enabled));
  }
  if ($("discordToggleText")) $("discordToggleText").textContent = `${enabled ? "ON" : "OFF"} · ${label}`;
  if ($("discordHint")) $("discordHint").textContent = (dp && dp.hint) || "호출어 대화 전용 샌드박스";
  if ($("discordMetaPill")) $("discordMetaPill").textContent = `🎧 디코 ${label}`;
}

function updateApprovalCounts(count) {
  const badge = $("approvalCountBadge");
  if (badge) {
    badge.textContent = String(count);
    badge.classList.toggle("has-items", count > 0);
  }
  $("tabApprovalsBtn")?.classList.toggle("attention", count > 0);
}

/* v1.20.0: PC 마이크 수음 상태(음소거) 표시 + 토글 — 에이전트 탭 히어로 카드 */
function renderMicState(mic) {
  const muted = Boolean(mic && mic.muted);
  const enabled = mic && typeof mic.enabled === "boolean" ? mic.enabled : true;
  state.mic = { muted, enabled, label: (mic && mic.label) || "" };
  const btn = $("btnMicToggle");
  if (btn) {
    btn.classList.toggle("muted", muted);
    btn.classList.remove("on");
    btn.classList.toggle("off", !muted);
    btn.setAttribute("aria-pressed", String(muted));
    btn.disabled = state.micBusy;
  }
  if ($("micToggleText")) $("micToggleText").textContent = muted ? "수음 중지" : "듣는 중";
  if ($("micHint")) {
    if (muted) $("micHint").textContent = "PC 마이크가 꺼져 있어요 · 호출어도 듣지 않습니다";
    else if (!enabled) $("micHint").textContent = "설정에서 음성 호출이 꺼져 있어요";
    else $("micHint").textContent = "눌러서 끄면 호출어 '아키야'도 듣지 않습니다";
  }
}

async function toggleMicMute() {
  if (!state.token) {
    openConnectionSettings();
    return;
  }
  const next = !Boolean(state.mic && state.mic.muted);
  state.micBusy = true;
  const btn = $("btnMicToggle");
  if (btn) btn.disabled = true;
  if ($("micHint")) $("micHint").textContent = next ? "수음을 멈추는 중..." : "수음을 다시 켜는 중...";
  try {
    const res = await apiFetch("/api/mic", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ muted: next }),
    });
    state.micBusy = false;
    renderMicState(res || { muted: next });
    showToast(res.message || (next ? "🔇 마이크 수음을 멈췄어요." : "🎙 마이크 수음을 다시 켰어요."), 2600);
  } catch (err) {
    state.micBusy = false;
    showToast(`❌ ${err.message}`, 3200);
    fetchStatus();
  }
}

async function fetchStatus() {
  if (!state.token) {
    setConnBadge("인증 필요", "");
    return;
  }
  try {
    const data = await apiFetch("/api/status");
    renderStatus(data);
  } catch (err) {
    if (err && err.status !== 401) {
      setConnBadge("연결 끊김", "err");
      if ($("statusBox")) $("statusBox").textContent = `연결 오류: ${err.message}`;
    }
  }
}

/* =========================================================================
   승인 — 대기 목록 · 실행 결과 로그 · 긴급 정지
   ========================================================================= */
function loadApprovalResults() {
  try {
    const raw = JSON.parse(localStorage.getItem(APPROVAL_LOG_KEY) || "{}");
    if (raw && typeof raw === "object" && !Array.isArray(raw)) state.approvalResults = raw;
  } catch {
    state.approvalResults = {};
  }
}

function saveApprovalResults() {
  try {
    const entries = Object.values(state.approvalResults || {})
      .sort((a, b) => (b.ts || 0) - (a.ts || 0))
      .slice(0, 20);
    const obj = {};
    entries.forEach((e) => {
      if (e && e.action_id) obj[e.action_id] = e;
    });
    state.approvalResults = obj;
    localStorage.setItem(APPROVAL_LOG_KEY, JSON.stringify(obj));
  } catch {
    /* 저장 실패해도 화면 표시는 유지 */
  }
}

function renderApprovalsList(items) {
  state.approvals = Array.isArray(items) ? items : [];
  updateApprovalCounts(state.approvals.length);
  const host = $("approvalsList");
  if (!host) return;
  if (!state.approvals.length) {
    host.innerHTML = `<div class="empty-state"><span>✨</span><p>현재 승인 대기 중인 요청이 없습니다.</p></div>`;
    return;
  }
  host.innerHTML = state.approvals
    .map((item) => {
      const rawId = String(item.id || item.action_id || "");
      const id = esc(rawId);
      const kind = esc(item.kind_label || item.kind || item.action_type || "작업 승인");
      const summary = esc(item.summary || item.reason || "세부 설명 없음");
      const detail = esc(item.detail || item.command || item.target || "");
      const busy = state.deciding.has(rawId);
      const dis = busy ? " disabled" : "";
      const high =
        String(item.risk || "").toLowerCase() === "high" ||
        String(item.kind || "").startsWith("shell.") ||
        String(item.kind || "").startsWith("file_delete");
      return (
        `<article class="approval-item ${high ? "risk-high" : ""}" data-action-id="${id}">` +
        `<div class="approval-top">` +
        `<span class="approval-kind">⚡ ${kind}</span>` +
        `<span class="approval-id">${id}</span>` +
        `</div>` +
        `<div class="approval-summary">${summary}</div>` +
        (detail ? `<div class="approval-detail">${detail}</div>` : "") +
        `<div class="approval-actions">` +
        `<button class="btn-approve" type="button" data-decide="approve" data-id="${id}"${dis}>${busy ? "처리 중…" : "✅ 허용"}</button>` +
        `<button class="btn-reject" type="button" data-decide="reject" data-id="${id}"${dis}>❌ 거부</button>` +
        `</div>` +
        `</article>`
      );
    })
    .join("");

  host.querySelectorAll("button[data-decide]").forEach((btn) => {
    btn.onclick = () => decideApproval(btn.dataset.id, btn.dataset.decide, btn);
  });
}

function renderApprovalResults() {
  const host = $("approvalResults");
  if (!host) return;
  const cards = Object.values(state.approvalResults || {}).sort((a, b) => (b.ts || 0) - (a.ts || 0));
  if (!cards.length) {
    host.innerHTML = `<div class="empty-hint">아직 실행 결과 로그가 없습니다.</div>`;
    return;
  }
  host.innerHTML = cards
    .map((c) => {
      const cls = c.blocked ? "blocked" : c.ok ? "ok" : "warn";
      const icon = c.blocked ? "⛔" : c.ok ? "✅" : "⚠️";
      const out = c.output_excerpt ? String(c.output_excerpt) : "";
      const when = c.ts ? formatKstTime(new Date(c.ts).toISOString()) : "";
      return (
        `<article class="approval-result-card ${cls}" data-action-id="${esc(c.action_id)}">` +
        `<div class="approval-top">` +
        `<span class="approval-kind">${icon} ${esc(c.kind_label || "작업")}</span>` +
        `<span class="approval-id">${esc(c.action_id)}</span>` +
        `</div>` +
        `<div class="approval-summary">${esc(c.chat_message || "")}</div>` +
        (when ? `<div class="meta">${esc(when)}</div>` : "") +
        (out
          ? `<details class="bubble-detail"><summary>출력 보기</summary><pre class="bubble-pre">${esc(out)}</pre>` +
            `<button class="copy-btn" type="button" data-copy="${esc(c.action_id)}">출력 복사</button></details>`
          : "") +
        `</article>`
      );
    })
    .join("");
  host.querySelectorAll("button[data-copy]").forEach((btn) => {
    btn.onclick = () => {
      const c = state.approvalResults[btn.dataset.copy];
      copyText(c?.output_excerpt || "");
      btn.textContent = "복사됨";
      setTimeout(() => (btn.textContent = "출력 복사"), 1500);
    };
  });
}

function copyText(text) {
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(String(text || "")).catch(() => {});
      return;
    }
  } catch {}
  try {
    const ta = document.createElement("textarea");
    ta.value = String(text || "");
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    document.body.removeChild(ta);
  } catch {}
}

async function fetchApprovals() {
  if (!state.token) return;
  try {
    const data = await apiFetch("/api/approvals");
    renderApprovalsList(data.items || []);
    if (data.list_error && $("approvalFeedback")) $("approvalFeedback").textContent = `승인 목록 오류: ${data.list_error}`;
  } catch (err) {
    if ($("approvalFeedback")) $("approvalFeedback").textContent = `승인 목록 조회 실패: ${err.message}`;
  }
}

function handleApprovalResult(actionId, decision, res) {
  const ok = Boolean(res.success);
  const blocked = Boolean(res.blocked);
  const text = res.chat_message || res.result_text || res.error || "처리 완료되었습니다.";
  const kindLabel = res.kind_label || res.kind || "작업";
  const meta = `승인 결과 · ${kindLabel} · ${actionId}`;
  appendBubble("aki", text, meta, res.output_excerpt || "");
  state.approvalResults[actionId] = {
    action_id: actionId,
    kind_label: kindLabel,
    decision,
    ok,
    blocked,
    chat_message: text,
    output_excerpt: res.output_excerpt || res.result_text || "",
    ts: Date.now(),
  };
  saveApprovalResults();
  renderApprovalResults();
  if (res.audio_url) playAuthenticatedAudio(res.audio_url);
}

async function decideApproval(actionId, decision, btnEl) {
  if (!actionId || !state.token) return;
  if (state.deciding.has(actionId)) return;
  state.deciding.add(actionId);
  if (btnEl) btnEl.disabled = true;
  renderApprovalsList(state.approvals);
  if ($("approvalFeedback")) {
    $("approvalFeedback").textContent = `${decision === "approve" ? "허용" : "거부"} 처리 중...`;
  }
  let outcome = null;
  try {
    const res = await apiFetch("/api/approvals/decide", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action_id: actionId, decision }),
    });
    outcome = res;
    if ($("approvalFeedback")) {
      $("approvalFeedback").textContent = res.chat_message || res.result_text || res.message || "처리 완료되었습니다.";
    }
  } catch (err) {
    const payload = err.payload || {};
    const blocked = err.status === 403 || Boolean(payload.blocked);
    if (payload.action_id || payload.chat_message || payload.result_text || blocked) {
      outcome = { ...payload, ok: false, success: false, blocked };
    }
    if ($("approvalFeedback")) {
      $("approvalFeedback").textContent = blocked
        ? `⛔ 안전 차단됨: ${payload.chat_message || err.message}`
        : `처리 실패: ${err.message}`;
    }
  }
  if (outcome) handleApprovalResult(actionId, decision, outcome);
  state.deciding.delete(actionId);
  await fetchApprovals();
  await fetchStatus();
}

async function triggerEmergencyStop() {
  if (!state.token) {
    openConnectionSettings();
    return;
  }
  const ok = await confirmAction({
    title: "🛑 긴급 정지를 실행할까요?",
    body: "진행 중인 대화·도구 실행·파일럿·화면 제어·음성 재생을 즉시 멈춰요. 되돌릴 수 없으니 확인 후 눌러 주세요.",
    okText: "🛑 긴급 정지",
    danger: true,
  });
  if (!ok) return;
  const fb = $("emergencyFeedback");
  if (fb) fb.textContent = "긴급 정지 중...";
  try {
    const res = await apiFetch("/api/emergency-stop", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ reason: "mobile_remote_stop" }),
    });
    const msg = res.message || "긴급 정지를 실행했습니다.";
    if (fb) fb.textContent = `🛑 ${msg}`;
    showToast("🛑 긴급 정지 완료");
    appendBubble("agent", msg, "긴급 정지");
    await fetchStatus();
  } catch (err) {
    if (fb) fb.textContent = `오류: ${err.message}`;
    showToast(`❌ ${err.message}`, 3200);
  }
}

/* =========================================================================
   에이전트 — 상태 · 화면 캡처(실시간) · 채팅(취소/로그 유지)
   ========================================================================= */
async function captureScreen({ silent = false } = {}) {
  if (!state.token) {
    openConnectionSettings();
    return;
  }
  if (state.captureBusy) return;
  state.captureBusy = true;
  const btn = $("btnCapture");
  if (btn && !silent) btn.disabled = true;
  if (!silent && $("captureMeta")) $("captureMeta").textContent = "PC 화면을 캡처하는 중...";
  try {
    const res = await apiFetch("/api/capture", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    });
    const imgUrl = res.image_url || "/api/screenshot/latest";
    const imgResp = await fetch(imgUrl, {
      headers: { Authorization: `Bearer ${state.token}`, "X-Aki-Token": state.token },
    });
    if (!imgResp.ok) throw new Error(`스크린샷 수신 실패 (${imgResp.status})`);
    const blob = await imgResp.blob();
    if (state.lastCaptureObjectUrl) URL.revokeObjectURL(state.lastCaptureObjectUrl);
    state.lastCaptureObjectUrl = URL.createObjectURL(blob);

    const img = $("captureImg");
    if (img) {
      img.src = state.lastCaptureObjectUrl;
      img.classList.remove("hidden");
    }
    $("capturePlaceholder")?.classList.add("hidden");
    $("captureFrame")?.classList.remove("empty");
    $("captureFrame")?.classList.add("loaded");
    const dim = res.width && res.height ? `${res.width}×${res.height}` : "캡처 완료";
    if ($("captureMeta")) {
      $("captureMeta").textContent = `${dim} · ${res.source || "screen"} · ${formatKstTime(res.captured_at) || res.captured_at || ""}`;
    }
  } catch (err) {
    if (!silent && $("captureMeta")) $("captureMeta").textContent = `캡처 실패: ${err.message}`;
    if (silent && (err?.status === 401 || err?.status === 503)) stopLiveCapture(true);
  } finally {
    state.captureBusy = false;
    if (btn) btn.disabled = false;
  }
}

function stopLiveCapture(forceOff = false) {
  if (state.captureTimer) {
    clearInterval(state.captureTimer);
    state.captureTimer = null;
  }
  if (forceOff) {
    const toggle = $("captureLiveToggle");
    if (toggle) toggle.checked = false;
  }
}

function syncLiveCapture() {
  const toggle = $("captureLiveToggle");
  const want = Boolean(toggle && toggle.checked && state.features.live_capture !== false);
  if (!want || state.activeTab !== "agent" || !state.token || document.hidden) {
    if (state.captureTimer) {
      clearInterval(state.captureTimer);
      state.captureTimer = null;
    }
    return;
  }
  if (state.captureTimer) return;
  captureScreen({ silent: true });
  state.captureTimer = setInterval(() => {
    if (state.activeTab === "agent" && !document.hidden) captureScreen({ silent: true });
  }, 3000);
}

function openLightbox(src) {
  const lb = $("lightbox");
  const img = $("lightboxImg");
  if (!lb || !img || !src) return;
  img.src = src;
  lb.classList.remove("hidden");
}

function closeLightbox() {
  $("lightbox")?.classList.add("hidden");
}

/* ----- 채팅 로그(로컬 보관 · 뒤로가기/새로고침 유지) ----- */
function loadChatLog() {
  try {
    const raw = JSON.parse(localStorage.getItem(CHAT_LOG_KEY) || "[]");
    if (Array.isArray(raw)) {
      state.chatEntries = raw.filter((e) => e && (e.role === "user" || e.role === "agent")).slice(-MAX_CHAT_ENTRIES);
    }
  } catch {
    state.chatEntries = [];
  }
}

function saveChatLog() {
  try {
    state.chatEntries = state.chatEntries.slice(-MAX_CHAT_ENTRIES);
    localStorage.setItem(CHAT_LOG_KEY, JSON.stringify(state.chatEntries));
  } catch {
    /* 저장 공간이 꽉 차도 표시는 유지 */
  }
}

function buildBubbleEl(entry) {
  const div = document.createElement("div");
  div.className = `bubble ${entry.role === "user" ? "user" : "aki"}`;
  const text = document.createElement("div");
  text.className = "bubble-text";
  text.textContent = String(entry.text || "");
  div.appendChild(text);
  if (entry.detail) {
    const details = document.createElement("details");
    details.className = "bubble-detail";
    const summary = document.createElement("summary");
    summary.textContent = "출력 보기 (접기/펼치기)";
    const pre = document.createElement("pre");
    pre.className = "bubble-pre";
    pre.textContent = String(entry.detail);
    const copyBtn = document.createElement("button");
    copyBtn.type = "button";
    copyBtn.className = "copy-btn";
    copyBtn.textContent = "출력 복사";
    copyBtn.onclick = () => {
      copyText(entry.detail);
      copyBtn.textContent = "복사됨";
      setTimeout(() => (copyBtn.textContent = "출력 복사"), 1500);
    };
    details.appendChild(summary);
    details.appendChild(pre);
    details.appendChild(copyBtn);
    div.appendChild(details);
  }
  if (entry.meta) {
    const m = document.createElement("div");
    m.className = "meta";
    m.textContent = String(entry.meta);
    div.appendChild(m);
  }
  return div;
}

function renderChatLog() {
  const box = $("chatLog");
  if (!box) return;
  box.innerHTML = "";
  if (!state.chatEntries.length) {
    const greeting = state.blueprint?.agent?.greeting || DEFAULT_BLUEPRINT.agent.greeting;
    const agentName = state.blueprint?.agent?.name || "아키";
    box.appendChild(buildBubbleEl({ role: "agent", text: greeting, meta: `${agentName} 직결 · /api/chat` }));
  } else {
    state.chatEntries.forEach((entry) => box.appendChild(buildBubbleEl(entry)));
  }
  box.scrollTop = box.scrollHeight;
}

function appendBubble(role, text, meta = "", detail = "", { persist = true } = {}) {
  const entry = { role: role === "user" ? "user" : "agent", text: String(text ?? ""), meta: String(meta || ""), detail: String(detail || ""), ts: Date.now() };
  if (persist) {
    state.chatEntries.push(entry);
    saveChatLog();
  }
  const box = $("chatLog");
  if (!box) return;
  box.appendChild(buildBubbleEl(entry));
  box.scrollTop = box.scrollHeight;
}

async function playAuthenticatedAudio(audioUrl) {
  if (!audioUrl) return;
  try {
    const res = await fetch(audioUrl, {
      headers: { Authorization: `Bearer ${state.token}`, "X-Aki-Token": state.token },
    });
    if (!res.ok) return;
    const blob = await res.blob();
    if (state.lastAudioObjectUrl) URL.revokeObjectURL(state.lastAudioObjectUrl);
    state.lastAudioObjectUrl = URL.createObjectURL(blob);
    const audio = $("replyAudio");
    if (audio) {
      audio.src = state.lastAudioObjectUrl;
      $("audioBar")?.classList.remove("hidden");
      audio.play().catch(() => {});
    }
  } catch {}
}

function setSendingUI(sending) {
  state.sending = sending;
  $("sendChatBtn")?.classList.toggle("hidden", sending);
  $("cancelChatBtn")?.classList.toggle("hidden", !sending);
  if ($("sendChatBtn")) $("sendChatBtn").disabled = sending;
}

async function sendChat(presetText) {
  if (state.sending) return;
  const input = $("chatInput");
  const hasPreset = typeof presetText === "string";
  const msg = (hasPreset ? presetText : input?.value || "").trim();
  if (!msg) return;
  if (!state.token) {
    openConnectionSettings();
    if ($("chatStatus")) $("chatStatus").textContent = "먼저 ⚙️ 설정에서 토큰 또는 PIN으로 연결하세요.";
    return;
  }
  setSendingUI(true);
  if (!hasPreset && input) input.value = "";
  appendBubble("user", msg);
  if ($("chatStatus")) $("chatStatus").textContent = "전송 중... ⏹ 취소 버튼으로 멈출 수 있어요.";

  const controller = new AbortController();
  state.chatAbort = controller;
  try {
    const endpoint = state.blueprint?.agent?.endpoint || "/api/chat";
    const res = await apiFetch(endpoint, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: msg, speak: Boolean($("speakToggle")?.checked) }),
      signal: controller.signal,
    });
    const meta = [res.provider, res.model, res.voice_status].filter(Boolean).join(" · ");
    appendBubble("agent", res.reply || "(응답 없음)", meta, res.tool_loop_error || "");
    if (res.approval_required) {
      state.lastApprovalId = res.approval_id || "";
      if ($("chatStatus")) {
        $("chatStatus").textContent = `승인이 필요해요 — 🛡️ 승인 탭에서 허용해 주세요${res.approval_id ? ` (승인 번호: ${res.approval_id})` : ""}`;
      }
      $("tabApprovalsBtn")?.classList.add("attention");
      fetchApprovals();
      fetchStatus();
    } else {
      $("tabApprovalsBtn")?.classList.remove("attention");
      if ($("chatStatus")) $("chatStatus").textContent = res.audio_url ? "음성 응답 수신 완료" : "응답 완료";
    }
    if (res.audio_url) await playAuthenticatedAudio(res.audio_url);
  } catch (err) {
    if (controller.signal.aborted || err?.name === "AbortError") {
      appendBubble("agent", "⏹ 요청을 취소했어요.", "취소됨");
      if ($("chatStatus")) $("chatStatus").textContent = "요청을 취소했어요.";
    } else {
      if ($("chatStatus")) $("chatStatus").textContent = `전송 오류: ${err.message}`;
      appendBubble("agent", `전송 오류: ${err.message}`, "오류", "", { persist: false });
    }
  } finally {
    state.chatAbort = null;
    setSendingUI(false);
  }
}

async function cancelChat() {
  if (!state.sending) return;
  if ($("chatStatus")) $("chatStatus").textContent = "취소 신호를 보내는 중...";
  try {
    state.chatAbort?.abort();
  } catch {}
  if (!state.token) return;
  try {
    await apiFetch("/api/chat/cancel", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ reason: "mobile_cancel_button" }),
    });
  } catch {
    /* 클라이언트 중단(AbortController)만으로도 화면은 멈춘다 */
  }
}

function toggleVoiceMic() {
  const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  const micBtn = $("voiceMicBtn");
  if (!SpeechRecognition) {
    if ($("chatStatus")) {
      $("chatStatus").textContent = "이 브라우저는 음성 인식을 지원하지 않아 텍스트 입력을 사용해 주세요.";
    }
    return;
  }
  if (state.listening && state.recognition) {
    state.recognition.stop();
    return;
  }
  const rec = new SpeechRecognition();
  rec.lang = "ko-KR";
  rec.interimResults = false;
  rec.maxAlternatives = 1;
  state.recognition = rec;
  state.listening = true;
  micBtn?.classList.add("listening");
  if ($("chatStatus")) $("chatStatus").textContent = "🎙️ 듣고 있어요... 말씀해 주세요.";

  rec.onresult = (evt) => {
    const transcript = evt.results?.[0]?.[0]?.transcript || "";
    if (transcript && $("chatInput")) {
      $("chatInput").value = transcript.trim();
      sendChat();
    }
  };
  rec.onerror = (evt) => {
    if ($("chatStatus")) $("chatStatus").textContent = `음성 입력 오류: ${evt.error || "알 수 없음"}`;
  };
  rec.onend = () => {
    state.listening = false;
    micBtn?.classList.remove("listening");
  };
  rec.start();
}

/* =========================================================================
   설정 — 모델 전환 · 디코 토글 · 버튼판 편집
   ========================================================================= */
/* =========================================================================
   설정 — 🔒 아키 목소리 크기 슬라이더 (v1.19.2)
   ========================================================================= */
function voiceVolumePct(vol) {
  const num = Number(vol);
  if (!Number.isFinite(num)) return 100;
  const clamped = Math.max(0, Math.min(150, num * 100));
  return Math.max(0, Math.min(150, Math.round(clamped / 5) * 5));
}

function applyVoiceVolume(vol, { fromServer = false } = {}) {
  const pct = voiceVolumePct(vol);
  state.voiceVolume = pct / 100;
  const slider = $("voiceVolumeSlider");
  const label = $("voiceVolumeValue");
  if (slider && !state.voiceVolumeSaving) slider.value = String(pct);
  if (label) label.textContent = `${pct}%`;
  if (fromServer && state.voiceVolumeTimer) {
    clearTimeout(state.voiceVolumeTimer);
    state.voiceVolumeTimer = null;
  }
}

async function fetchVoiceVolume() {
  if (!state.token) return;
  try {
    const res = await apiFetch("/api/voice/volume");
    applyVoiceVolume(res.output_volume, { fromServer: true });
  } catch {
    /* 401은 apiFetch가 처리한다 — 일시 오류면 마지막으로 보여 준 값을 유지한다 */
  }
}

async function saveVoiceVolume(pct) {
  if (!state.token) {
    openConnectionSettings();
    return;
  }
  const safePct = Math.max(0, Math.min(150, Math.round(Number(pct) / 5) * 5));
  state.voiceVolumeSaving = true;
  try {
    const res = await apiFetch("/api/voice/volume", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ output_volume: Math.round(safePct) / 100 }),
    });
    state.voiceVolumeSaving = false;
    if ($("voiceVolumeSlider")) $("voiceVolumeSlider").value = String(safePct);
    applyVoiceVolume(res.output_volume ?? safePct / 100, { fromServer: true });
    showToast(res.message || `🔊 아키 목소리 크기 ${res.percent ?? safePct}% 저장됨`);
  } catch (err) {
    state.voiceVolumeSaving = false;
    showToast(`❌ ${err.message}`, 3200);
    fetchVoiceVolume();
  }
}

function onVoiceVolumeInput() {
  const slider = $("voiceVolumeSlider");
  if (!slider) return;
  const pct = voiceVolumePct(Number(slider.value) / 100);
  if ($("voiceVolumeValue")) $("voiceVolumeValue").textContent = `${pct}%`;
  // 드래그 중에는 350ms 디두스로 저장을 미루고, 손을 떨면 change에서 바로 저장한다.
  if (state.voiceVolumeTimer) clearTimeout(state.voiceVolumeTimer);
  state.voiceVolumeTimer = setTimeout(() => {
    state.voiceVolumeTimer = null;
    saveVoiceVolume(pct);
  }, 350);
}

function onVoiceVolumeChange() {
  const slider = $("voiceVolumeSlider");
  if (!slider) return;
  if (state.voiceVolumeTimer) {
    clearTimeout(state.voiceVolumeTimer);
    state.voiceVolumeTimer = null;
  }
  const pct = voiceVolumePct(Number(slider.value) / 100);
  saveVoiceVolume(pct);
}

async function switchModel(tier) {
  if (!state.token) {
    openConnectionSettings();
    return;
  }
  if ($("toggleFeedback")) $("toggleFeedback").textContent = `${tier} 전환 중...`;
  try {
    const res = await apiFetch("/api/model/switch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ target: tier }),
    });
    if ($("toggleFeedback")) $("toggleFeedback").textContent = `${res.tier || tier} 적용됨`;
    if ($("modelHint")) $("modelHint").textContent = res.message || res.model || tier;
    showToast(`${res.tier || tier} 모델로 전환됨`);
    await fetchStatus();
  } catch (err) {
    if ($("toggleFeedback")) $("toggleFeedback").textContent = "전환 실패";
    if ($("modelHint")) $("modelHint").textContent = err.message;
    showToast(`❌ ${err.message}`, 3200);
  }
}

async function toggleDiscord() {
  if (!state.token) {
    openConnectionSettings();
    return;
  }
  const currentlyOn = Boolean(state.status?.discord_proxy?.enabled);
  const next = !currentlyOn;
  if ($("toggleFeedback")) $("toggleFeedback").textContent = `디코 ${next ? "켜는 중" : "끄는 중"}...`;
  try {
    const res = await apiFetch("/api/discord/toggle", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled: next }),
    });
    renderDiscordState(res.discord_proxy || { enabled: next });
    if ($("toggleFeedback")) $("toggleFeedback").textContent = next ? "디코 ON" : "디코 OFF";
    await fetchStatus();
  } catch (err) {
    if ($("toggleFeedback")) $("toggleFeedback").textContent = "토글 실패";
    if ($("discordHint")) $("discordHint").textContent = err.message;
    showToast(`❌ ${err.message}`, 3200);
  }
}

function renderAllowedApps() {
  const el = $("boardAllowedApps");
  if (!el) return;
  const apps = Array.isArray(state.deck?.allowed_apps) ? state.deck.allowed_apps : [];
  el.textContent = apps.length
    ? `허용 앱 별칭: ${apps.join(", ")}`
    : "허용 앱 별칭 없음 — 앱 버튼은 PC 설정 remote_jobs.allowed_apps에 등록한 별칭만 실행돼요.";
}

function renderBoardEditor() {
  const host = $("boardEditorList");
  if (!host) return;
  if (!state.boardDraft.length) {
    host.innerHTML = `<div class="empty-hint">버튼이 없습니다. 아래에서 추가하거나 💾 저장을 누르면 빈 버튼판이 저장됩니다.</div>`;
    return;
  }
  host.innerHTML = "";
  state.boardDraft.forEach((item, idx) => {
    const row = document.createElement("div");
    row.className = "board-editor-row";

    const iconSpan = document.createElement("span");
    iconSpan.className = "board-editor-ico";
    iconSpan.textContent = item.icon || "▶";

    const info = document.createElement("div");
    info.className = "board-editor-info";
    const label = document.createElement("div");
    label.className = "board-editor-label";
    label.textContent = item.label || "(이름 없음)";
    const target = document.createElement("div");
    target.className = "board-editor-target";
    target.textContent = `${item.kind === "app" ? "앱" : "URL"} · ${item.target}`;
    info.appendChild(label);
    info.appendChild(target);

    const controls = document.createElement("div");
    controls.className = "board-editor-ctrls";
    const up = document.createElement("button");
    up.type = "button";
    up.className = "icon-btn";
    up.textContent = "↑";
    up.setAttribute("aria-label", "위로");
    up.disabled = idx === 0;
    up.onclick = () => {
      if (idx <= 0) return;
      const tmp = state.boardDraft[idx - 1];
      state.boardDraft[idx - 1] = state.boardDraft[idx];
      state.boardDraft[idx] = tmp;
      renderBoardEditor();
    };
    const down = document.createElement("button");
    down.type = "button";
    down.className = "icon-btn";
    down.textContent = "↓";
    down.setAttribute("aria-label", "아래로");
    down.disabled = idx === state.boardDraft.length - 1;
    down.onclick = () => {
      if (idx >= state.boardDraft.length - 1) return;
      const tmp = state.boardDraft[idx + 1];
      state.boardDraft[idx + 1] = state.boardDraft[idx];
      state.boardDraft[idx] = tmp;
      renderBoardEditor();
    };
    const del = document.createElement("button");
    del.type = "button";
    del.className = "icon-btn danger";
    del.textContent = "✕";
    del.setAttribute("aria-label", "삭제");
    del.onclick = () => {
      state.boardDraft.splice(idx, 1);
      renderBoardEditor();
    };
    controls.appendChild(up);
    controls.appendChild(down);
    controls.appendChild(del);

    row.appendChild(iconSpan);
    row.appendChild(info);
    row.appendChild(controls);
    host.appendChild(row);
  });
}

function addBoardItem() {
  const label = ($("boardLabelInput")?.value || "").trim();
  const icon = ($("boardIconInput")?.value || "").trim();
  const kind = $("boardKindSelect")?.value === "app" ? "app" : "url";
  const target = ($("boardTargetInput")?.value || "").trim();
  if (!label) {
    showToast("버튼 이름을 입력해 주세요.");
    $("boardLabelInput")?.focus?.();
    return;
  }
  if (!target) {
    showToast(kind === "app" ? "허용 앱 별칭을 입력해 주세요." : "https:// 주소를 입력해 주세요.");
    $("boardTargetInput")?.focus?.();
    return;
  }
  if (kind === "url" && !/^https?:\/\//i.test(target)) {
    showToast("URL은 http:// 또는 https://로 시작해야 해요.");
    $("boardTargetInput")?.focus?.();
    return;
  }
  if (state.boardDraft.length >= 16) {
    showToast("버튼판은 최대 16개까지 넣을 수 있어요.");
    return;
  }
  state.boardDraft.push({
    id: `item-${Date.now().toString(36)}`,
    label: label.slice(0, 24),
    icon: (icon || "▶").slice(0, 8),
    kind,
    target: target.slice(0, 2048),
  });
  if ($("boardLabelInput")) $("boardLabelInput").value = "";
  if ($("boardIconInput")) $("boardIconInput").value = "";
  if ($("boardTargetInput")) $("boardTargetInput").value = "";
  if ($("boardHint")) $("boardHint").textContent = "수정됨 · 저장 필요";
  renderBoardEditor();
}

async function saveBoard() {
  if (!state.token) {
    openConnectionSettings();
    return;
  }
  if ($("boardHint")) $("boardHint").textContent = "저장 중...";
  try {
    const res = await apiFetch("/api/board", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ items: state.boardDraft }),
    });
    if (state.deck) state.deck.board = res.board || [];
    state.boardDraft = (res.board || []).map((x) => ({ ...x }));
    renderBoard();
    renderBoardEditor();
    if ($("boardHint")) $("boardHint").textContent = `${res.count ?? state.boardDraft.length}개 저장됨`;
    showToast("💾 버튼판을 저장했어요.");
  } catch (err) {
    if ($("boardHint")) $("boardHint").textContent = `저장 실패: ${err.message}`;
    showToast(`❌ ${err.message}`, 3200);
  }
}

function reloadBoardDraft() {
  state.boardDraft = (state.deck?.board || []).map((x) => ({ ...x }));
  if ($("boardHint")) $("boardHint").textContent = "되돌림";
  renderBoardEditor();
}

/* =========================================================================
   인증 · 페어링 · 전체 갱신
   ========================================================================= */
async function pairWithPin() {
  const pin = ($("pinInput")?.value || "").trim();
  if (!pin) return;
  if ($("statusBox")) $("statusBox").textContent = "페어링 PIN 확인 중...";
  try {
    const res = await apiFetch("/api/pair", {
      method: "POST",
      skipAuth: true,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pin }),
    });
    if (res.token) {
      state.token = res.token;
      localStorage.setItem(STORAGE_KEY, state.token);
      if ($("tokenInput")) $("tokenInput").value = state.token;
      if ($("pinInput")) $("pinInput").value = "";
      await refreshAll();
      switchTab("deck");
    }
  } catch (err) {
    setConnBadge("PIN 오류", "err");
    if ($("statusBox")) $("statusBox").textContent = `페어링 실패: ${err.message}`;
  }
}

async function refreshAll() {
  if (!state.token) {
    setConnBadge("인증 필요", "");
    return;
  }
  await fetchStatus();
  await loadBlueprint();
  await fetchDeck();
  await fetchSystem();
  await fetchQuiet();
  await fetchApprovals();
  await fetchVoiceVolume();
}

/* =========================================================================
   이벤트 바인딩 · 초기화
   ========================================================================= */
function bindEvents() {
  if ($("tokenInput")) $("tokenInput").value = state.token;

  $("pairToggleBtn").onclick = openConnectionSettings;
  $("tabDeckBtn").onclick = () => switchTab("deck");
  $("tabAgentBtn").onclick = () => switchTab("agent");
  $("tabApprovalsBtn").onclick = () => switchTab("approvals");
  $("tabSettingsBtn").onclick = () => switchTab("settings");

  $("saveTokenBtn").onclick = async () => {
    state.token = ($("tokenInput")?.value || "").trim();
    localStorage.setItem(STORAGE_KEY, state.token);
    await refreshAll();
    if (state.token) switchTab("deck");
  };
  $("pairPinBtn").onclick = pairWithPin;
  $("refreshBtn").onclick = refreshAll;
  $("reloadApprovalsBtn").onclick = fetchApprovals;

  // PC 데크 — 볼륨/미디어
  $("btnVolDown").onclick = () => deckAction({ action: "volume_down", steps: 2 }, "볼륨 내리는 중...");
  $("btnVolUp").onclick = () => deckAction({ action: "volume_up", steps: 2 }, "볼륨 올리는 중...");
  $("btnMute").onclick = () => deckAction({ action: "mute" }, "음소거 전환 중...");
  $("btnMediaPrev").onclick = () => deckAction({ action: "media_prev" }, "이전 트랙...");
  $("btnMediaPlayPause").onclick = () => deckAction({ action: "media_play_pause" }, "재생/일시정지...");
  $("btnMediaNext").onclick = () => deckAction({ action: "media_next" }, "다음 트랙...");
  $("btnMediaStop").onclick = () => deckAction({ action: "media_stop" }, "재생 정지...");
  // PC 데크 — 전원(확인창)
  $("btnLockPc").onclick = () => requestPowerAction("lock");
  $("btnSleepPc").onclick = () => requestPowerAction("sleep");
  // PC 데크 — v1.21.0 🌙 밤 조용 모드(모니터 끄기/켜기 + 시스템 음소거)
  $("btnQuietOn").onclick = () => quietAction({ monitor: "off", mute: true }, "조용 모드 켜는 중...");
  $("btnQuietOff").onclick = () => quietAction({ monitor: "on", mute: false }, "조용 모드 끄는 중...");
  $("btnMonitorOff").onclick = () => quietAction({ monitor: "off", mute: "keep" }, "모니터 끄는 중...");
  $("btnMonitorOn").onclick = () => quietAction({ monitor: "on", mute: "keep" }, "모니터 켜는 중...");
  $("btnQuietMuteToggle").onclick = toggleQuietMute;

  // 에이전트 탭
  $("btnCapture").onclick = () => captureScreen();
  $("btnAskScreen").onclick = () => sendChat("지금 내 PC 화면에 뭐가 보이는지 봐줘.");
  // v1.20.0: PC 마이크 수음 중지/재개 토글
  $("btnMicToggle").onclick = toggleMicMute;
  $("captureLiveToggle").onchange = () => syncLiveCapture();
  $("captureImg")?.addEventListener("click", () => openLightbox(state.lastCaptureObjectUrl || $("captureImg")?.src));
  $("lightbox")?.addEventListener("click", closeLightbox);
  $("lightboxClose")?.addEventListener("click", (e) => {
    e.stopPropagation();
    closeLightbox();
  });
  $("voiceMicBtn").onclick = toggleVoiceMic;
  $("sendChatBtn").onclick = () => sendChat();
  $("cancelChatBtn").onclick = cancelChat;
  $("chatInput")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendChat();
    }
  });

  // 승인 탭
  $("btnEmergencyStop").onclick = triggerEmergencyStop;

  // 설정 탭
  $("btnModel7b").onclick = () => switchModel("7b");
  $("btnModel14b").onclick = () => switchModel("14b");
  $("btnDiscordToggle").onclick = toggleDiscord;
  // v1.19.2: 🔊 아키 목소리 크기 슬라이더 — 드래그 중 디봐운스 저장 · 릴리스(change) 즉시 저장
  $("voiceVolumeSlider")?.addEventListener("input", onVoiceVolumeInput);
  $("voiceVolumeSlider")?.addEventListener("change", onVoiceVolumeChange);
  $("boardAddBtn").onclick = addBoardItem;
  $("boardSaveBtn").onclick = saveBoard;
  $("boardReloadBtn").onclick = reloadBoardDraft;
  $("boardKindSelect")?.addEventListener("change", () => {
    const kind = $("boardKindSelect")?.value;
    if ($("boardTargetInput")) {
      $("boardTargetInput").placeholder = kind === "app" ? "허용 앱 별칭 (예: notepad)" : "https://...";
    }
  });

  // 확인 모달
  $("confirmOkBtn").onclick = () => closeConfirm(true);
  $("confirmCancelBtn").onclick = () => closeConfirm(false);
  $("confirmModal")?.addEventListener("click", (e) => {
    if (e.target === $("confirmModal")) closeConfirm(false);
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      closeLightbox();
      if (!$("confirmModal")?.classList.contains("hidden")) closeConfirm(false);
    }
  });

  $("installPwaBtn").onclick = async () => {
    if (!state.deferredInstallPrompt) return;
    state.deferredInstallPrompt.prompt();
    try {
      await state.deferredInstallPrompt.userChoice;
    } catch {}
    state.deferredInstallPrompt = null;
    $("installPwaBtn")?.classList.add("hidden");
  };

  window.addEventListener("popstate", (e) => {
    const tab = (e.state && e.state.tab) || "deck";
    switchTab(tab, { push: false, fromPop: true });
  });
  document.addEventListener("visibilitychange", () => syncLiveCapture());
}

window.addEventListener("beforeinstallprompt", (e) => {
  e.preventDefault();
  state.deferredInstallPrompt = e;
  $("installPwaBtn")?.classList.remove("hidden");
});

if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js").catch(() => {});
}

loadApprovalResults();
loadChatLog();
bindEvents();
applyBlueprint(DEFAULT_BLUEPRINT);
renderApprovalResults();

const initialHash = (window.location.hash || "").replace("#", "");
const initialTab = TABS.includes(initialHash) ? initialHash : "deck";
try {
  history.replaceState({ tab: initialTab }, "", `#${initialTab}`);
} catch {}
switchTab(initialTab, { push: false, fromPop: true });

if (state.token) {
  refreshAll();
}

// 5초마다: 현재 탭에 맞는 가벼운 조회(PC 데크 시스템 요약 · 승인 목록)
setInterval(() => {
  if (!state.token || document.hidden) return;
  if (state.activeTab === "deck") fetchSystem();
  if (state.activeTab === "approvals") fetchApprovals();
}, 5000);

// 15초마다: 에이전트 상태·모델·승인 건수 (+ PC 데크에선 조용 모드 음소거 상태)
setInterval(() => {
  if (!state.token || document.hidden) return;
  fetchStatus();
  if (state.activeTab === "deck") fetchQuiet();
}, 15000);
