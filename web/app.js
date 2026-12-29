const STORAGE_KEY = "aki_remote_token_v1";
const $ = (id) => document.getElementById(id);

const state = {
  token: localStorage.getItem(STORAGE_KEY) || "",
  activeTab: "home",
  status: null,
  approvals: [],
  approvalResults: {},
  deciding: new Set(),
  sending: false,
  lastApprovalId: "",
  lastAudioObjectUrl: null,
  lastCaptureObjectUrl: null,
  deferredInstallPrompt: null,
  recognition: null,
  listening: false,
  pollTimer: null,
};

// Android APK WebView 안에서 실행 중이면 우하단 플로팅 칩(⟳/⚙)과 겹치지 않도록 아래 여백을 늘린다.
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

function setConnBadge(text, cls = "") {
  const el = $("connBadge");
  if (!el) return;
  el.textContent = text;
  el.className = "conn-pill" + (cls ? ` ${cls}` : "");
}

function switchTab(tab) {
  state.activeTab = tab === "approvals" ? "approvals" : "home";
  const isHome = state.activeTab === "home";
  $("homeView")?.classList.toggle("hidden", !isHome);
  $("approvalsView")?.classList.toggle("hidden", isHome);
  $("tabHomeBtn")?.classList.toggle("active", isHome);
  $("tabApprovalsBtn")?.classList.toggle("active", !isHome);
  if (!isHome && state.token) {
    fetchApprovals();
  }
}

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
    const card = $("authCard");
    if (card) {
      card.classList.remove("hidden");
      try {
        card.scrollIntoView({ behavior: "smooth", block: "start" });
      } catch {
        card.scrollIntoView();
      }
    }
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

function setGauge(valId, barId, pct, labelText) {
  const valEl = $(valId);
  const barEl = $(barId);
  if (valEl) valEl.textContent = labelText;
  if (barEl) {
    const clamped = typeof pct === "number" && Number.isFinite(pct) ? Math.max(0, Math.min(100, pct)) : 0;
    barEl.style.width = `${clamped}%`;
  }
}

function renderStatus(data) {
  state.status = data;
  if (data.version && $("verBadge")) {
    $("verBadge").textContent = `v${data.version}`;
  }
  setConnBadge("연결됨", "ok");

  // 1) 아키 상태 배지(대기/작업/대화) + 홀로 링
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
  const sub = $("heroSubtitle");
  if (sub) {
    const pilotLbl = pilot.state_label || "대기";
    sub.textContent = `${data.bind_host}:${data.bind_port} · 파일럿 ${pilotLbl}`;
  }

  // 2) CPU / RAM / VRAM / GPU 게이지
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

  const gpuLine = $("gpuNameLine");
  if (gpuLine) {
    gpuLine.textContent = st.gpu_name
      ? `GPU · ${st.gpu_name}`
      : st.gpu_error
      ? `GPU 미감지 (${st.gpu_error})`
      : "GPU 정보 없음";
  }

  // 3) 모델 스위치 (7b ↔ 14b)
  const model = data.model || {};
  const tier = model.tier || "7b";
  const curModel = model.current || "qwen2.5:7b";
  $("btnModel7b")?.classList.toggle("active", tier !== "14b");
  $("btnModel14b")?.classList.toggle("active", tier === "14b");
  if ($("modelHint")) $("modelHint").textContent = curModel;
  if ($("modelMetaPill")) $("modelMetaPill").textContent = `🧠 ${curModel}`;

  // 4) 디코 대리 모드 ON/OFF
  const dp = data.discord_proxy || {};
  renderDiscordState(dp);

  // 5) 승인 대기 건수 동기화
  updateApprovalCounts(Number(data.approvals_count || 0));

  if ($("statusBox")) {
    $("statusBox").textContent = `Tailscale/로컬 안전 연결 중 (${data.bind_host}:${data.bind_port})`;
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
  if ($("discordToggleText")) {
    $("discordToggleText").textContent = `${enabled ? "ON" : "OFF"} · ${label}`;
  }
  if ($("discordHint")) {
    $("discordHint").textContent = (dp && dp.hint) || "호출어 대화 전용 샌드박스";
  }
  if ($("discordMetaPill")) {
    $("discordMetaPill").textContent = `🎧 디코 ${label}`;
  }
}

function updateApprovalCounts(count) {
  const badge = $("approvalCountBadge");
  if (badge) {
    badge.textContent = String(count);
    badge.classList.toggle("has-items", count > 0);
  }
  const banner = $("approvalBannerBtn");
  if (banner) banner.classList.toggle("urgent", count > 0);
  if ($("approvalBannerTitle")) {
    $("approvalBannerTitle").textContent = count > 0 ? `승인 대기 ${count}건 — 확인 필요` : "승인 대기 0건";
  }
  if ($("approvalBannerSub")) {
    $("approvalBannerSub").textContent =
      count > 0
        ? "원터치 허용/거부 가능 · 재앙급 명령은 3중 차단"
        : "재앙급 명령 3중 차단 활성 · 탭해서 확인";
  }
}

function renderApprovalsList(items) {
  state.approvals = Array.isArray(items) ? items : [];
  updateApprovalCounts(state.approvals.length);
  const host = $("approvalsList");
  if (!host) return;
  if (!state.approvals.length) {
    host.innerHTML =
      `<div class="empty-state"><span>✨</span><p>현재 승인 대기 중인 요청이 없습니다.</p></div>`;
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
    host.innerHTML = "";
    return;
  }
  host.innerHTML = cards
    .map((c) => {
      const cls = c.blocked ? "blocked" : c.ok ? "ok" : "warn";
      const icon = c.blocked ? "⛔" : c.ok ? "✅" : "⚠️";
      const out = c.output_excerpt ? String(c.output_excerpt) : "";
      return (
        `<article class="approval-result-card ${cls}" data-action-id="${esc(c.action_id)}">` +
        `<div class="approval-top">` +
        `<span class="approval-kind">${icon} ${esc(c.kind_label || "작업")}</span>` +
        `<span class="approval-id">${esc(c.action_id)}</span>` +
        `</div>` +
        `<div class="approval-summary">${esc(c.chat_message || "")}</div>` +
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
    }
    if ($("statusBox")) $("statusBox").textContent = `연결 오류: ${err.message}`;
  }
}

async function fetchApprovals() {
  if (!state.token) return;
  try {
    const data = await apiFetch("/api/approvals");
    renderApprovalsList(data.items || []);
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
  renderApprovalResults();
  if (res.audio_url) {
    playAuthenticatedAudio(res.audio_url);
  }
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
  if (outcome) {
    handleApprovalResult(actionId, decision, outcome);
  }
  state.deciding.delete(actionId);
  await fetchApprovals();
  await fetchStatus();
}

async function switchModel(tier) {
  if (!state.token) {
    $("authCard")?.classList.remove("hidden");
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
    await fetchStatus();
  } catch (err) {
    if ($("toggleFeedback")) $("toggleFeedback").textContent = "전환 실패";
    if ($("modelHint")) $("modelHint").textContent = err.message;
  }
}

async function toggleDiscord() {
  if (!state.token) {
    $("authCard")?.classList.remove("hidden");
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
  }
}

async function triggerEmergencyStop() {
  if (!state.token) {
    $("authCard")?.classList.remove("hidden");
    return;
  }
  if ($("toggleFeedback")) $("toggleFeedback").textContent = "긴급 정지 중...";
  try {
    const res = await apiFetch("/api/emergency-stop", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ reason: "mobile_remote_stop" }),
    });
    if ($("toggleFeedback")) $("toggleFeedback").textContent = "🛑 중단 완료";
    appendBubble("aki", res.message || "긴급 정지를 실행했습니다.", "긴급 정지");
    await fetchStatus();
  } catch (err) {
    if ($("toggleFeedback")) $("toggleFeedback").textContent = `오류: ${err.message}`;
  }
}

async function captureScreen() {
  if (!state.token) {
    $("authCard")?.classList.remove("hidden");
    return;
  }
  const btn = $("btnCapture");
  if (btn) btn.disabled = true;
  if ($("captureMeta")) $("captureMeta").textContent = "PC 화면을 캡처하는 중...";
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
    if ($("captureMeta")) $("captureMeta").textContent = `캡처 실패: ${err.message}`;
  } finally {
    if (btn) btn.disabled = false;
  }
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

function appendBubble(role, text, meta = "", detail = "") {
  const box = $("chatLog");
  if (!box) return;
  const div = document.createElement("div");
  div.className = `bubble ${role}`;
  div.innerHTML = `<div class="bubble-text">${esc(text).replace(/\n/g, "<br>")}</div>`;
  if (detail) {
    const details = document.createElement("details");
    details.className = "bubble-detail";
    const summary = document.createElement("summary");
    summary.textContent = "출력 보기 (접기/펼치기)";
    const pre = document.createElement("pre");
    pre.className = "bubble-pre";
    pre.textContent = String(detail);
    const copyBtn = document.createElement("button");
    copyBtn.type = "button";
    copyBtn.className = "copy-btn";
    copyBtn.textContent = "출력 복사";
    copyBtn.onclick = () => {
      copyText(detail);
      copyBtn.textContent = "복사됨";
      setTimeout(() => (copyBtn.textContent = "출력 복사"), 1500);
    };
    details.appendChild(summary);
    details.appendChild(pre);
    details.appendChild(copyBtn);
    div.appendChild(details);
  }
  if (meta) {
    const m = document.createElement("div");
    m.className = "meta";
    m.textContent = meta;
    div.appendChild(m);
  }
  box.appendChild(div);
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

async function sendChat() {
  if (state.sending) return;
  const input = $("chatInput");
  const msg = (input?.value || "").trim();
  if (!msg) return;
  if (!state.token) {
    $("authCard")?.classList.remove("hidden");
    if ($("chatStatus")) $("chatStatus").textContent = "먼저 상단에서 토큰 또는 PIN으로 연결하세요.";
    return;
  }
  state.sending = true;
  input.value = "";
  appendBubble("user", msg);
  if ($("sendChatBtn")) $("sendChatBtn").disabled = true;
  if ($("chatStatus")) $("chatStatus").textContent = "아키에게 직접 전송 중...";
  try {
    const res = await apiFetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: msg, speak: Boolean($("speakToggle")?.checked) }),
    });
    const meta = [res.provider, res.model, res.voice_status].filter(Boolean).join(" · ");
    appendBubble("aki", res.reply || "(응답 없음)", meta);
    if (res.approval_required) {
      state.lastApprovalId = res.approval_id || "";
      if ($("chatStatus")) {
        $("chatStatus").textContent = `승인이 필요해요 — 🛡️ 승인 대기 탭에서 허용해 주세요${res.approval_id ? ` (승인 번호: ${res.approval_id})` : ""}`;
      }
      $("approvalBannerBtn")?.classList.add("attention");
      $("tabApprovalsBtn")?.classList.add("attention");
      fetchApprovals();
      fetchStatus();
    } else {
      $("approvalBannerBtn")?.classList.remove("attention");
      $("tabApprovalsBtn")?.classList.remove("attention");
      if ($("chatStatus")) $("chatStatus").textContent = res.audio_url ? "음성 응답 수신 완료" : "응답 완료";
    }
    if (res.audio_url) {
      await playAuthenticatedAudio(res.audio_url);
    }
  } catch (err) {
    if ($("chatStatus")) $("chatStatus").textContent = `전송 오류: ${err.message}`;
  } finally {
    state.sending = false;
    if ($("sendChatBtn")) $("sendChatBtn").disabled = false;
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
      $("authCard")?.classList.add("hidden");
      await refreshAll();
    }
  } catch (err) {
    setConnBadge("PIN 오류", "err");
    if ($("statusBox")) $("statusBox").textContent = `페어링 실패: ${err.message}`;
  }
}

async function refreshAll() {
  await fetchStatus();
  await fetchApprovals();
}

function bindEvents() {
  if ($("tokenInput")) $("tokenInput").value = state.token;
  if (state.token) {
    $("authCard")?.classList.add("hidden");
  }

  $("pairToggleBtn").onclick = () => $("authCard")?.classList.toggle("hidden");
  $("tabHomeBtn").onclick = () => switchTab("home");
  $("tabApprovalsBtn").onclick = () => switchTab("approvals");
  $("approvalBannerBtn").onclick = () => switchTab("approvals");

  $("saveTokenBtn").onclick = async () => {
    state.token = ($("tokenInput")?.value || "").trim();
    localStorage.setItem(STORAGE_KEY, state.token);
    if (state.token) $("authCard")?.classList.add("hidden");
    await refreshAll();
  };
  $("pairPinBtn").onclick = pairWithPin;
  $("refreshBtn").onclick = refreshAll;
  $("reloadApprovalsBtn").onclick = fetchApprovals;

  $("btnModel7b").onclick = () => switchModel("7b");
  $("btnModel14b").onclick = () => switchModel("14b");
  $("btnDiscordToggle").onclick = toggleDiscord;
  $("btnEmergencyStop").onclick = triggerEmergencyStop;
  $("btnCapture").onclick = captureScreen;
  $("captureImg")?.addEventListener("click", () => openLightbox(state.lastCaptureObjectUrl || $("captureImg")?.src));
  $("lightbox")?.addEventListener("click", closeLightbox);
  $("lightboxClose")?.addEventListener("click", (e) => {
    e.stopPropagation();
    closeLightbox();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closeLightbox();
  });

  $("voiceMicBtn").onclick = toggleVoiceMic;
  $("sendChatBtn").onclick = sendChat;
  $("chatInput")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendChat();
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
}

window.addEventListener("beforeinstallprompt", (e) => {
  e.preventDefault();
  state.deferredInstallPrompt = e;
  $("installPwaBtn")?.classList.remove("hidden");
});

if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js").catch(() => {});
}

// URL 해시(#approvals)로 바로 승인 뷰 진입 지원
if (window.location.hash === "#approvals") {
  switchTab("approvals");
}

bindEvents();
if (state.token) {
  refreshAll();
}
state.pollTimer = setInterval(() => {
  if (state.token && !document.hidden) {
    fetchStatus();
    if (state.activeTab === "approvals") fetchApprovals();
  }
}, 5000);
