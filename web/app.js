const STORAGE_KEY = "aki_remote_token_v1";
const $ = (id) => document.getElementById(id);

const state = {
  token: localStorage.getItem(STORAGE_KEY) || "",
  status: null,
  lastAudioObjectUrl: null,
};

function esc(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function setBadge(text, cls) {
  const b = $("connBadge");
  b.textContent = text;
  b.className = "badge" + (cls ? ` ${cls}` : "");
}

async function apiFetch(path, opts = {}) {
  const headers = { ...(opts.headers || {}) };
  if (state.token) {
    headers["X-Aki-Token"] = state.token;
  }
  const res = await fetch(path, { ...opts, headers });
  let data = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }
  if (res.status === 401) {
    setBadge("인증 실패 (401)", "err");
    throw new Error(data?.error || "인증 토큰이 올바르지 않습니다 (401).");
  }
  if (!res.ok) {
    throw new Error(data?.error || `HTTP ${res.status}`);
  }
  return data;
}

async function fetchStatus() {
  if (!state.token) {
    setBadge("토큰 필요", "");
    $("statusBox").textContent = "토큰을 입력하고 연결을 누르세요.";
    return;
  }
  try {
    const data = await apiFetch("/api/status");
    state.status = data;
    setBadge("연결됨", "ok");
    if (data.version) $("verBadge").textContent = `v${data.version}`;
    const jw = data.job_watcher || {};
    const voice = data.agent?.voice_status || "대기 중";
    $("statusBox").textContent =
      `바인딩: ${data.bind_host}:${data.bind_port} · 보이스: ${voice} · ` +
      `앱 별칭: ${(jw.allowed_apps || []).join(", ") || "없음"} · ` +
      `저장소: ${(jw.allowed_repos || []).join(", ") || "없음"}`;
  } catch (err) {
    $("statusBox").textContent = `오류: ${err.message}`;
  }
}

async function fetchJobs() {
  if (!state.token) return;
  try {
    const data = await apiFetch("/api/jobs?limit=15");
    const jobs = data.jobs || [];
    if (!jobs.length) {
      $("jobsList").textContent = "아직 기록된 원격 작업이 없습니다.";
      return;
    }
    $("jobsList").innerHTML = jobs
      .map((j) => {
        const ok = j.status === "done";
        const tag = ok ? "완료" : "실패/거부";
        const color = ok ? "#4ade80" : "#f87171";
        const detail = ok
          ? JSON.stringify(j.result || {}).slice(0, 140)
          : `${j.error_code || "error"}: ${j.error || ""}`;
        return (
          `<div class="job-item">` +
          `<div><strong style="color:${color};">[${tag}]</strong> ` +
          `<code>${esc(j.action || "(unknown)")}</code> ` +
          `<span style="color:#94a3b8;">(${esc(j.request_id || "-")} · ${esc(j.finished_at || "")})</span></div>` +
          `<div style="color:#cbd5e1;margin-top:2px;">${esc(detail)}</div>` +
          `</div>`
        );
      })
      .join("");
  } catch (err) {
    $("jobsList").textContent = `로그 조회 실패: ${err.message}`;
  }
}

function appendBubble(role, text, meta = "") {
  const box = $("chatLog");
  const div = document.createElement("div");
  div.className = `bubble ${role}`;
  div.innerHTML = esc(text).replace(/\n/g, "<br>");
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
    const res = await fetch(audioUrl, { headers: { "X-Aki-Token": state.token } });
    if (!res.ok) return;
    const blob = await res.blob();
    if (state.lastAudioObjectUrl) URL.revokeObjectURL(state.lastAudioObjectUrl);
    state.lastAudioObjectUrl = URL.createObjectURL(blob);
    const audio = $("replyAudio");
    audio.src = state.lastAudioObjectUrl;
    $("audioBar").style.display = "flex";
    audio.play().catch(() => {});
  } catch {}
}

async function sendChat() {
  const input = $("chatInput");
  const msg = input.value.trim();
  if (!msg) return;
  if (!state.token) {
    $("chatStatus").textContent = "먼저 상단에서 공유 토큰을 입력해 연결하세요.";
    return;
  }
  input.value = "";
  appendBubble("user", msg);
  $("sendChatBtn").disabled = true;
  $("chatStatus").textContent = "아키가 응답을 작성 중이에요...";
  try {
    const res = await apiFetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: msg, speak: $("speakToggle").checked }),
    });
    const meta = [res.provider, res.model, res.voice_status].filter(Boolean).join(" · ");
    appendBubble("aki", res.reply, meta);
    $("chatStatus").textContent = res.audio_url ? "음성 파일 수신 완료" : "응답 완료";
    if (res.audio_url) {
      await playAuthenticatedAudio(res.audio_url);
    }
  } catch (err) {
    $("chatStatus").textContent = `채팅 오류: ${err.message}`;
  } finally {
    $("sendChatBtn").disabled = false;
  }
}

async function runRemoteAction(action, payload = {}) {
  if (!state.token) {
    $("remoteStatus").textContent = "먼저 상단에서 공유 토큰을 입력해 연결하세요.";
    return;
  }
  $("remoteStatus").textContent = `${action} 실행 중...`;
  try {
    const res = await apiFetch("/api/remote/action", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action, payload }),
    });
    $("remoteStatus").textContent = `[완료] ${action}: ${JSON.stringify(res.result || {}).slice(0, 160)}`;
  } catch (err) {
    $("remoteStatus").textContent = `[거부/실패] ${action}: ${err.message}`;
  } finally {
    await fetchJobs();
  }
}

function bindEvents() {
  $("tokenInput").value = state.token;
  $("saveTokenBtn").onclick = async () => {
    state.token = $("tokenInput").value.trim();
    localStorage.setItem(STORAGE_KEY, state.token);
    await fetchStatus();
    await fetchJobs();
  };
  $("refreshBtn").onclick = async () => {
    await fetchStatus();
    await fetchJobs();
  };
  $("reloadJobsBtn").onclick = fetchJobs;
  $("sendChatBtn").onclick = sendChat;
  $("chatInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendChat();
    }
  });

  $("btnSysStatus").onclick = () => runRemoteAction("system.status", {});
  $("btnSay").onclick = () => {
    const text = $("remoteArgInput").value.trim() || "안녕하세요, 원격 리모컨 테스트예요.";
    runRemoteAction("agent.say", { text, play: true });
  };
  $("btnLaunch").onclick = () => {
    const alias = $("remoteArgInput").value.trim();
    if (!alias) {
      $("remoteStatus").textContent = "실행할 허용 앱 별칭(alias)을 보조 입력 칸에 적어 주세요.";
      return;
    }
    runRemoteAction("app.launch", { alias });
  };
  $("btnGitPull").onclick = () => {
    const repo = $("remoteArgInput").value.trim();
    if (!repo) {
      $("remoteStatus").textContent = "허용 저장소 별칭(repo)을 보조 입력 칸에 적어 주세요.";
      return;
    }
    runRemoteAction("git.pull_and_build", { repo });
  };
  $("btnSkydive").onclick = () => {
    const task = $("remoteArgInput").value.trim();
    if (!task) {
      $("remoteStatus").textContent = "Skydive 작업 이름을 보조 입력 칸에 적어 주세요.";
      return;
    }
    runRemoteAction("skydive.task", { task });
  };
  $("btnShutdown").onclick = () => {
    const ok = window.confirm("정말로 PC를 30초 뒤 종료할까요? (require_confirm=true)");
    if (!ok) return;
    runRemoteAction("system.shutdown", { require_confirm: true, confirm: true, delay_sec: 30 });
  };
}

if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js").catch(() => {});
}

bindEvents();
if (state.token) {
  fetchStatus();
  fetchJobs();
}
