"""aki-agent v1.7.0 시스템 트레이 앱 + 설정 UI + 자동 업데이트 + '아키야' 호출 팝업 연동 (보이스 전용).

v1.7.0: 장기 기억 저장소(`memory_store`)·리마인더 스케줄러(`reminder_scheduler`)를 `TrayController`에 연결.
리마인더 발화 시 트레이 알림 + 선택적 TTS(`reminders.speak`) + `AppearanceBridge` `talking`/`happy` 짧은 신호.
`memory.save`·`memory.search`·`memory.forget`·`reminder.add`·`reminder.list`·`reminder.cancel` 도구 자동 등록,
원격 우체통 읽기 전용 `reminder.status`(대기 건수·다음 예정 시각만) 연결. 보이스 전용 규칙 유지.
v1.6.0: `_default_brain`이 도구 레지스트리(tool-call 루프·`pilot.execute`→기존 `PilotEngine`·`list_directory`)를
연결하고, 설정 창 `하이브리드 LLM` 탭에 간결 답변 모드(`brain.concise_mode`) 체크박스를 추가했습니다.
보이스 전용 규칙 유지.
v1.5.0: Pilot 1(스카이다이브 기반 안전 화면 제어) 상태 표시·`긴급 정지`(트레이 메뉴/HUD)·
원격 우체통 `pilot.status`(읽기 전용) 연동. 보이스 전용 규칙 유지.
v1.4.0: 호출어 안정성(워치독 자동 재시작 + logs/wake_word.log 회전 로그 + 원격 wake.status),

Voice ID(내 목소리 3문장 등록·코사인 검증, 설정 '음성 호출' 탭), 울트론형 HUD 미니 상태창
(트레이 `📊 HUD 상태창`, 보이스 전용 — 텍스트 입력·대화창 없음).
v1.3.0: 트레이 `🧠 Ollama 모델 전환` 서브메뉴·설정 창 `하이브리드 LLM` 탭에 설치된 Ollama 모델 원클릭
전환과 12GB VRAM 경고를 추가했습니다(텍스트 대화창 없음 — 보이스 전용 유지).
v1.2.0: 텍스트 대화창(`chat_dlg`)·트레이 `대화 창 열기` 메뉴·팝업 `대화창 열기` 버튼 연동을 제거했습니다.
호출어 대화는 음성(호출어 → 응답 멘트 → STT 질문 → 두뇌 응답 → TTS)으로만 진행합니다.
원격 API(`/api/chat`)와 폰 리모컨 핸들러는 UI가 아니므로 그대로 유지합니다.

설계 원칙:
- PySide6는 `run_tray_app()` 내부에서만 지연(lazy) import 한다.
- 설정 저장(`save_tray_settings`)은 `config/agent.json`의 UI 노출 필드만 병합 갱신하고
  기존 사용자의 나머지 설정(youtube, paths, memory 등)은 절대 덮어쓰지 않는다.
- `edge_tts` 폴백 발생 시 원인을 한국어로 요약해 트레이 상태/툴팁/팝업/알림에 명확히 표시한다.
- 트레이 메뉴 `업데이트 확인` 및 시작 시 자동 확인을 `perform_update()`에 실제 연결한다.
"""

from __future__ import annotations

import json
import logging
import math
import os
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from aki_agent import __version__ as PACKAGE_VERSION
from aki_agent.appearance_bridge import AppearanceBridge
from aki_agent.approval import ApprovalQueue
from aki_agent.brain import Brain, BrainError, DailyCostTracker, LocalMemory
from aki_agent.config import AgentConfig, ConfigError, load_config, update_hud_config
from aki_agent.gpt_sovits_server import GPTSoVITSServerManager, ServerStatus, apply_weights, discover_gpt_sovits_dirs
from aki_agent.hud_window import create_hud_window
from aki_agent.factory_window import default_factory_output_dir
from aki_agent.mini_widget import POSITION_VERSION, create_mini_widget, load_hud_config
from aki_agent.ollama_models import (
    OllamaModelInfo,
    list_ollama_models,
    needs_vram_warning,
    save_ollama_model,
    vram_warning_ko,
)
from aki_agent.system_stats import SystemStatsProvider
from aki_agent.voice_id import (
    DEFAULT_ENROLL_SENTENCES,
    DEFAULT_MIN_DURATION_SEC,
    DEFAULT_THRESHOLD,
    VOICE_ID_GUIDE_KO,
    VoiceIdConfig,
    VoiceIdVerifier,
    build_verifier_from_config,
    clamp_threshold,
    delete_profile,
    load_profile,
    pcm16_to_float_samples,
    profile_info,
    register_profile,
)
from aki_agent.wake_log import WakeEventLogger, default_wake_log_path
from aki_agent.job_watcher import JobWatcher
from aki_agent.progress import (
    STATE_BUSY,
    ProgressSnapshot,
    ProgressTracker,
    get_progress_tracker,
    resolve_progress_enabled,
)
from aki_agent.remote_api import (
    TAILSCALE_GUIDE_KO,
    RemoteAPIServer,
    build_remote_connection_info,
)
from aki_agent.skydive import build_skydive_handler
from aki_agent.updater import (
    UpdateError,
    UpdateInfo,
    check_for_update,
    launched_by_launcher,
    parse_version,
    perform_update,
)
from aki_agent.voice import (
    AudioPlaybackController,
    VoiceEngine,
    format_voice_fallback_notice_ko,
    summarize_fallback_reason_ko,
)
from aki_agent.wake_word import (
    CHUNK_SEC,
    DEFAULT_ACK_PHRASES,
    DEFAULT_INPUT_DEVICE_LABEL,
    DEFAULT_WAKE_PHRASES,
    SAMPLE_RATE,
    STT_BACKEND_CHOICES,
    AudioInputDevice,
    WakeConversation,
    WakeWordConfig,
    WakeWordListener,
    build_stt_backend,
    compute_level_percent,
    format_device_display_label,
    format_input_diagnostics,
    format_missing_device_label,
    format_wake_test_notice,
    is_virtual_mic_name,
    list_audio_input_devices,
    loopback_device_warning,
    make_audio_source,
    pcm16_bytes_to_samples,
    resolve_input_device_name,
    virtual_mic_warning,
    wake_config_from_agent,
)

logger = logging.getLogger("aki_agent.tray_app")


def resume_discord_proxy_on_startup(
    controller: Any,
    start_runtime: Callable[[], Any],
    *,
    refresh: Callable[[], Any] | None = None,
) -> dict[str, Any]:
    """v1.19.4: 앱 시작 시 `discord_proxy.enabled=true`이면 HUD를 열지 않아도 대리 모드를 자동 재개한다.

    순서: 설정 확인 → 오디오 장치 캐시 자동 갱신(실패해도 앱 시작을 막지 않음) → 엔진 probe 재실행 →
    VB-Cable이 실제로 있고 `device_missing`이 아니면 리스너(`start_runtime`) 자동 시작.
    반환 dict는 로그·테스트 확인용이며, 어떤 오류가 나도 예외를 밖으로 던지지 않는다.
    """
    result: dict[str, Any] = {
        "enabled": False,
        "refreshed": False,
        "started": False,
        "state": "off",
        "vb_cable_present": False,
        "reason": "",
    }
    try:
        from aki_agent.discord_proxy import DiscordProxyConfig

        pcfg = DiscordProxyConfig.from_agent(getattr(controller, "cfg", None))
    except Exception as exc:  # noqa: BLE001 - 설정 해석 실패가 앱 시작을 막지 않는다
        result["reason"] = f"config_error: {exc}"
        logger.warning("[디코 대리] 시작 자동 재개 설정 확인 실패: %s", exc)
        return result
    result["enabled"] = bool(pcfg.enabled)
    if not pcfg.enabled:
        result["reason"] = "disabled"
        return result

    # 1) HUD를 열지 않아도 장치 목록 캐시를 채운다(장치 열거 예외는 안전하게 무시).
    try:
        if refresh is not None:
            refresh()
        else:
            controller.refresh_discord_devices()
        result["refreshed"] = True
    except Exception as exc:  # noqa: BLE001
        logger.warning("[디코 대리] 시작 시 오디오 장치 캐시 갱신 실패: %s", exc)
        result["reason"] = f"refresh_error: {exc}"

    # 2) 캐시된 장치 목록으로 엔진 probe를 다시 돌린다.
    try:
        engine = controller.discord_proxy_engine()
        engine.probe_devices()
        status = dict(engine.status())
    except Exception as exc:  # noqa: BLE001 - 장치 조회 실패는 device_missing 폴백으로
        logger.warning("[디코 대리] 시작 시 장치 probe 실패: %s", exc)
        result["state"] = "device_missing"
        result["reason"] = f"probe_error: {exc}"
        return result
    result["state"] = str(status.get("state") or "")
    result["vb_cable_present"] = bool(status.get("vb_cable_present", False))
    if not status.get("enabled") or status.get("state") == "device_missing" or status.get("device_missing"):
        result["reason"] = "device_missing"
        return result

    # 3) VB-Cable이 준비돼 있으면 흘려듣기 리스너를 자동으로 다시 켠다.
    try:
        start_runtime()
        result["started"] = True
        result["reason"] = "started"
    except Exception as exc:  # noqa: BLE001
        logger.warning("[디코 대리] 시작 시 리스너 자동 시작 실패: %s", exc)
        result["reason"] = f"start_error: {exc}"
    return result


def effective_app_version(cfg_version: str | None = None, package_version: str = PACKAGE_VERSION) -> str:
    """패키지 코드 버전과 설정 파일 버전 중 더 높은 값을 반환한다(업데이트 후 루프 방지)."""
    pkg = str(package_version or "0.0.0").strip().lstrip("vV")
    cfg_v = str(cfg_version or "").strip().lstrip("vV")
    if not cfg_v:
        return pkg
    if parse_version(cfg_v) > parse_version(pkg):
        return cfg_v
    return pkg


@dataclass(slots=True)
class TraySettings:
    voice_enabled: bool = True
    gpt_sovits_enabled: bool = True
    server_auto_start: bool = True
    server_install_dir: str = ""
    server_python_exe: str = "runtime/python.exe"
    server_yaml: str = "GPT_SoVITS/configs/tts_infer.yaml"
    # v0.7.3: None = '이 설정에서 가중치 경로를 건드리지 않음(기존 config 값 사용)'
    #        "" = '명시적으로 비어 있음' → server_diagnostics가 빈 경로 경고를 낸다.
    sovits_weights_path: str | None = None
    gpt_weights_path: str | None = None
    ref_audio_path: str = "assets/18_ref_cut.wav"
    text_split_method: str = "cut1"
    temperature: float | int = 1
    auto_play: bool = True
    updater_enabled: bool = False
    updater_manifest_url: str = ""
    updater_auto_apply: bool = False
    # v0.8.0: 작업 진행률 표시(트레이 툴팁·미니 진행 카드). None이면 기존 config 값을 건드리지 않는다.
    progress_enabled: bool | None = None
    # v0.7.0 '아키야' 호출어·팝업 설정: None이면 기존 config/agent.json 값을 건드리지 않는다.
    wake_word_enabled: bool | None = None
    wake_word_phrases: list[str] | None = None
    wake_word_stt_backend: str | None = None
    wake_word_auto_hide_sec: float | None = None
    wake_word_ack_phrases: list[str] | None = None
    # v0.7.1 입력 장치("" = 시스템 기본 사용, 그 외 QAudioDevice.description() 이름)
    wake_word_input_device: str | None = None
    # v1.4.0 Voice ID(내 목소리 본인인증): None이면 기존 config/agent.json 값을 그대로 보존한다.
    voice_id_enabled: bool | None = None
    voice_id_threshold: float | None = None
    # v1.6.0: 간결 답변 모드(핵심 결론·다음 행동부터 짧게). None이면 기존 config/agent.json 값을 보존한다.
    concise_mode: bool | None = None
    # 하이브리드 LLM 설정: None이면 기존 config/agent.json 값을 그대로 보존한다.
    ollama_host: str | None = None
    ollama_model: str | None = None
    hybrid_enabled: bool | None = None
    fallback_api_enabled: bool | None = None
    fallback_api_base_url: str | None = None
    fallback_api_model: str | None = None
    fallback_api_key_env: str | None = None


def _normalize_temperature(raw: Any) -> float | int:
    """v0.7.3: temperature 설정값을 정리한다. None/빈 문자열/숫자가 아니면 기본값 1."""
    if raw is None or isinstance(raw, bool):
        return 1
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return 1
        try:
            val = float(s)
        except ValueError:
            return 1
    else:
        try:
            val = float(raw)
        except (TypeError, ValueError):
            return 1
    if not math.isfinite(val):
        return 1
    return int(val) if val.is_integer() else val


def _short_name(path_str: str, fallback: str = "(기본값)") -> str:
    s = str(path_str or "").strip()
    return Path(s).name if s else fallback


def format_model_badges(cfg: AgentConfig, last_voice_status: str = "") -> dict[str, str]:
    """상태 요약(툴팁·원격 상태)에 표시할 현재 `.pth`/`.ckpt`/`.wav` 및 보이스 상태를 반환한다."""
    gs = (cfg.voice or {}).get("gpt_sovits", {}) or {}
    return {
        "pth": _short_name(gs.get("sovits_weights_path", ""), "(기본값)"),
        "ckpt": _short_name(gs.get("gpt_weights_path", ""), "(기본값)"),
        "wav": _short_name(gs.get("ref_audio_path", ""), "(미지정)"),
        "voice_status": str(last_voice_status or "대기 중"),
    }


def format_status_summary(cfg: AgentConfig, last_voice_status: str = "") -> str:
    """현재 적용된 모델(.pth/.ckpt)·레퍼런스 음성 파일명과 보이스 상태를 요약한다."""
    badges = format_model_badges(cfg, last_voice_status)
    lines = [
        f"SoVITS(.pth): {badges['pth']}",
        f"GPT(.ckpt): {badges['ckpt']}",
        f"레퍼런스: {badges['wav']}",
    ]
    if last_voice_status:
        lines.append(f"보이스 상태: {last_voice_status}")
    return " | ".join(lines)


# ---------------------------------------------------------------------------
# v1.10.0: 트레이 승인 대기 메뉴·카드 문구 (순수 함수 — Qt 없이 테스트 가능)
# ---------------------------------------------------------------------------

def format_approval_menu_label(count: Any) -> str:
    """트레이 메뉴에 표시할 `⏳ 승인 대기 (N건)` 문구를 만든다."""
    try:
        n = max(0, int(count or 0))
    except (TypeError, ValueError):
        n = 0
    return f"⏳ 승인 대기 ({n}건)"


def format_approval_card(item: dict[str, Any]) -> dict[str, str]:
    """승인 대기 항목 1건을 다이얼로그 카드 문구로 정리한다(텍스트 입력칸 없음)."""
    data = dict(item or {})
    aid = str(data.get("action_id") or "")
    kind_label = str(data.get("kind_label") or data.get("kind") or "승인 작업")
    return {
        "action_id": aid,
        "header": f"{kind_label} · 승인 번호 {aid}",
        "summary": str(data.get("summary") or "(요약 없음)"),
        "detail": f"실행 대상: {data.get('detail')}" if data.get("detail") else "",
        "reason": f"위험 사유: {data.get('reason')}" if data.get("reason") else "",
        "created_at": f"생성: {data.get('created_at')}" if data.get("created_at") else "",
        "approve_text": "✅ 승인 및 실행",
        "reject_text": "❌ 거부",
    }


def configure_app_dialog(dialog: Any, *, topmost: bool = True) -> Any:
    """v1.18.1: 앱 대화상자를 비모달·최상단·닫을 때 자동 삭제로 설정한다(PySide6 지연 import).

    모달 `exec()`는 다른 앱 창(HUD·미니 위젯)을 비활성화해 클릭 시 Windows 경고음이 나고 드래그를 막으며,
    최상단 HUD·오브 재고정 타이머에 밀려 뒤에 열린다. 그래서 앱 대화상자는 이 설정 후
    `show()` → `raise_()` → `activateWindow()`로 띄운다.
    """
    from PySide6.QtCore import Qt

    try:
        dialog.setModal(False)
    except Exception:
        pass
    try:
        dialog.setWindowModality(Qt.WindowModality.NonModal)
    except Exception:
        pass
    if topmost:
        try:
            dialog.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        except Exception:
            pass
    try:
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
    except Exception:
        pass
    return dialog


APPROVAL_DIALOG_STYLE = """
QDialog#approvalDialog { background-color: #0f172a; }
QDialog#approvalDialog QLabel { color: #e2e8f0; background: transparent; }
QLabel#approvalTitle { color: #f8fafc; }
QLabel#approvalEmpty { color: #94a3b8; padding: 24px; }
QFrame#approvalCard { background-color: #1e293b; border: 1px solid #334155; border-radius: 10px; }
QFrame#approvalCard QLabel#approvalHeader { color: #93c5fd; font-weight: bold; }
QFrame#approvalCard QLabel#approvalSummary { color: #f1f5f9; font-weight: bold; }
QFrame#approvalCard QLabel#approvalMeta { color: #cbd5e1; }
QPushButton#approveButton { background-color: #16a34a; color: #ffffff; border: none; border-radius: 6px; padding: 7px 14px; font-weight: bold; }
QPushButton#approveButton:disabled { background-color: #334155; color: #94a3b8; }
QPushButton#rejectButton { background-color: #b91c1c; color: #ffffff; border: none; border-radius: 6px; padding: 7px 14px; font-weight: bold; }
QPushButton#rejectButton:disabled { background-color: #334155; color: #94a3b8; }
QScrollArea { background: transparent; border: none; }
QWidget#approvalList { background: transparent; }
"""


def create_approval_dialog(controller: Any, parent: Any = None, on_changed: Callable[[], Any] | None = None) -> Any:
    """v1.10.0: 승인 대기 항목을 카드로 보여 주는 다크 다이얼로그(PySide6 지연 import).

    각 카드에는 승인 번호·종류·요약·실행 대상·위험 사유·생성 시각과
    `✅ 승인 및 실행` / `❌ 거부` 버튼만 있다(텍스트 입력칸 없음 — v1.2.0 보이스 전용 규칙 유지).
    승인/거부 결정은 워커 스레드에서 `controller.decide_approval()`을 호출하고,
    결과는 Qt Signal로 GUI 스레드에 돌아와 배너와 카드 목록을 갱신한다.
    """
    from PySide6.QtCore import QObject, Qt, Signal
    from PySide6.QtWidgets import (
        QDialog,
        QFrame,
        QHBoxLayout,
        QLabel,
        QPushButton,
        QScrollArea,
        QVBoxLayout,
        QWidget,
    )

    class _DecisionBridge(QObject):
        finished = Signal(str, object)

    class ApprovalDialog(QDialog):
        def __init__(self, parent_widget: Any = None) -> None:
            super().__init__(parent_widget)
            self.setObjectName("approvalDialog")
            self.setWindowTitle("아키 승인 대기")
            # v1.18.1: 비모달 — 승인 창이 열려 있어도 HUD·오브를 막거나 최소화하지 않는다
            self.setModal(False)
            self.resize(580, 540)
            self.setMinimumWidth(460)
            self._controller = controller
            self._on_changed = on_changed
            self._busy: set[str] = set()
            self._cards: list[dict[str, Any]] = []
            self._last_outcome: dict[str, Any] = {}
            self._bridge = _DecisionBridge(self)
            self._bridge.finished.connect(self._on_decision_finished)

            root = QVBoxLayout(self)
            root.setContentsMargins(18, 16, 18, 16)
            root.setSpacing(10)
            self.title_label = QLabel(format_approval_menu_label(0), self)
            self.title_label.setObjectName("approvalTitle")
            title_font = self.title_label.font()
            title_font.setPointSize(14)
            title_font.setBold(True)
            self.title_label.setFont(title_font)
            self.banner_label = QLabel("", self)
            self.banner_label.setObjectName("approvalBanner")
            self.banner_label.setWordWrap(True)
            self.banner_label.setVisible(False)
            root.addWidget(self.title_label)
            root.addWidget(self.banner_label)

            self.scroll = QScrollArea(self)
            self.scroll.setObjectName("approvalScroll")
            self.scroll.setWidgetResizable(True)
            self.scroll.setFrameShape(QFrame.Shape.NoFrame)
            self.list_host = QWidget()
            self.list_host.setObjectName("approvalList")
            self.list_layout = QVBoxLayout(self.list_host)
            self.list_layout.setContentsMargins(0, 0, 0, 0)
            self.list_layout.setSpacing(10)
            self.scroll.setWidget(self.list_host)
            root.addWidget(self.scroll, 1)

            self.empty_label = QLabel("승인 대기 중인 항목이 없어요.", self)
            self.empty_label.setObjectName("approvalEmpty")
            self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.empty_label.setWordWrap(True)
            self.empty_label.setVisible(False)
            root.addWidget(self.empty_label, 1)
            self.setStyleSheet(APPROVAL_DIALOG_STYLE)
            self.refresh_items()

        # --- 목록 갱신 ---
        def _fetch_items(self) -> list[dict[str, Any]]:
            try:
                items = self._controller.list_pending_approvals()
            except Exception as exc:  # noqa: BLE001 - 목록 오류로 다이얼로그가 죽지 않는다
                logger.warning("[승인] 목록 조회 실패: %s", exc)
                items = []
            return [dict(it) for it in (items or []) if isinstance(it, dict)]

        def refresh_items(self) -> None:
            while self.list_layout.count():
                layout_item = self.list_layout.takeAt(0)
                w = layout_item.widget()
                if w is not None:
                    w.deleteLater()
            self._cards = []
            items = self._fetch_items()
            count = len(items)
            self.title_label.setText(format_approval_menu_label(count))
            self.empty_label.setVisible(count == 0)
            self.scroll.setVisible(count > 0)
            for it in items:
                self._add_card(it)
            self.list_layout.addStretch(1)
            if callable(self._on_changed):
                try:
                    self._on_changed()
                except Exception:  # noqa: BLE001
                    pass

        def _add_card(self, item: dict[str, Any]) -> None:
            card_text = format_approval_card(item)
            aid = card_text["action_id"]
            card = QFrame(self.list_host)
            card.setObjectName("approvalCard")
            card.setProperty("actionId", aid)
            lay = QVBoxLayout(card)
            lay.setContentsMargins(14, 12, 14, 12)
            lay.setSpacing(6)

            header_lbl = QLabel(card_text["header"], card)
            header_lbl.setObjectName("approvalHeader")
            header_lbl.setWordWrap(True)
            summary_lbl = QLabel(card_text["summary"], card)
            summary_lbl.setObjectName("approvalSummary")
            summary_lbl.setWordWrap(True)
            summary_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            lay.addWidget(header_lbl)
            lay.addWidget(summary_lbl)
            for key in ("detail", "reason", "created_at"):
                if card_text.get(key):
                    meta_lbl = QLabel(card_text[key], card)
                    meta_lbl.setObjectName("approvalMeta")
                    meta_lbl.setWordWrap(True)
                    meta_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                    lay.addWidget(meta_lbl)

            row = QHBoxLayout()
            row.addStretch(1)
            approve_btn = QPushButton(card_text["approve_text"], card)
            approve_btn.setObjectName("approveButton")
            approve_btn.setProperty("actionId", aid)
            approve_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            reject_btn = QPushButton(card_text["reject_text"], card)
            reject_btn.setObjectName("rejectButton")
            reject_btn.setProperty("actionId", aid)
            reject_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            approve_btn.clicked.connect(lambda _checked=False, a=aid: self._decide(a, "approve"))
            reject_btn.clicked.connect(lambda _checked=False, a=aid: self._decide(a, "reject"))
            row.addWidget(approve_btn)
            row.addWidget(reject_btn)
            lay.addLayout(row)
            self._cards.append(
                {"card": card, "action_id": aid, "approve": approve_btn, "reject": reject_btn}
            )
            self.list_layout.addWidget(card)

        # --- 결정 처리 ---
        def _set_card_busy(self, action_id: str, busy: bool) -> None:
            for entry in self._cards:
                if entry["action_id"] == action_id:
                    entry["approve"].setEnabled(not busy)
                    entry["reject"].setEnabled(not busy)

        def _show_banner(self, text: str, kind: str = "info") -> None:
            colors = {"ok": "#4ade80", "error": "#f87171", "info": "#93c5fd"}
            color = colors.get(kind, "#e2e8f0")
            self.banner_label.setStyleSheet(
                f"color: {color}; background-color: #172033; border: 1px solid #334155; "
                "border-radius: 8px; padding: 8px 10px;"
            )
            self.banner_label.setText(str(text))
            self.banner_label.setVisible(bool(str(text).strip()))

        def _decide(self, action_id: str, decision: str) -> None:
            if not action_id or action_id in self._busy:
                return
            self._busy.add(action_id)
            self._set_card_busy(action_id, True)
            self._show_banner("승인 및 실행 중…" if decision == "approve" else "거부 처리 중…", "info")

            def _worker() -> None:
                try:
                    res = self._controller.decide_approval(action_id, decision, source="tray")
                except Exception as exc:  # noqa: BLE001 - 스레드 예외로 UI가 멈추지 않게 결과로 전달
                    res = {
                        "ok": False,
                        "action_id": action_id,
                        "decision": decision,
                        "executed": False,
                        "blocked": False,
                        "error_code": "dialog_error",
                        "error": str(exc),
                    }
                self._bridge.finished.emit(action_id, res)

            threading.Thread(target=_worker, name="aki-approval-ui", daemon=True).start()

        def _on_decision_finished(self, action_id: str, res: Any) -> None:
            self._busy.discard(action_id)
            outcome = dict(res) if isinstance(res, dict) else {"ok": False, "error": "올바르지 않은 결과를 받았어요."}
            self._last_outcome = outcome
            ok = bool(outcome.get("ok"))
            blocked = bool(outcome.get("blocked"))
            executed = bool(outcome.get("executed"))
            text = str(outcome.get("result_text") or outcome.get("error") or "")
            if blocked:
                self._show_banner(f"⛔ 차단됨 — {text}", "error")
            elif ok and executed:
                self._show_banner(f"✅ 승인 및 실행 완료 — {text}", "ok")
            elif ok and str(outcome.get("decision") or "") == "reject":
                self._show_banner(f"❌ 거부됨 — {text}", "info")
            else:
                self._show_banner(f"⚠️ 처리하지 못했어요 — {text}", "error")
            self.refresh_items()

    return ApprovalDialog(parent)


def load_tray_settings(cfg: AgentConfig) -> TraySettings:
    voice = cfg.voice or {}
    gs = voice.get("gpt_sovits", {}) or {}
    srv = gs.get("server", {}) or {}
    extra = gs.get("extra_params", {}) or {}
    upd = cfg.updater or {}
    brain = cfg.brain or {}
    hybrid = brain.get("hybrid", {}) if isinstance(brain.get("hybrid"), dict) else {}
    fb = brain.get("fallback_api", {}) if isinstance(brain.get("fallback_api"), dict) else {}

    temp = _normalize_temperature(extra.get("temperature", 1))
    wake_raw = cfg.raw.get("wake_word") if isinstance(getattr(cfg, "raw", None), dict) else None
    wake = WakeWordConfig.from_dict(wake_raw)
    vcfg = VoiceIdConfig.from_agent(cfg)
    return TraySettings(
        voice_enabled=bool(voice.get("enabled", True)),
        gpt_sovits_enabled=bool(gs.get("enabled", True)),
        server_auto_start=bool(srv.get("auto_start", True)),
        server_install_dir=str(srv.get("install_dir", "") or ""),
        server_python_exe=str(srv.get("python_exe", "runtime/python.exe") or "runtime/python.exe"),
        server_yaml=str(srv.get("yaml", "GPT_SoVITS/configs/tts_infer.yaml") or "GPT_SoVITS/configs/tts_infer.yaml"),
        sovits_weights_path=str(gs.get("sovits_weights_path", "") or ""),
        gpt_weights_path=str(gs.get("gpt_weights_path", "") or ""),
        ref_audio_path=str(gs.get("ref_audio_path", "assets/18_ref_cut.wav") or "assets/18_ref_cut.wav"),
        text_split_method=str(gs.get("text_split_method", "cut1") or "cut1"),
        temperature=temp,
        auto_play=bool(voice.get("auto_play", True)),
        updater_enabled=bool(upd.get("enabled", False)),
        updater_manifest_url=str(upd.get("manifest_url", "") or ""),
        updater_auto_apply=bool(upd.get("auto_apply", False)),
        progress_enabled=resolve_progress_enabled(cfg.raw),
        wake_word_enabled=bool(wake.enabled),
        wake_word_phrases=list(wake.phrases),
        wake_word_stt_backend=str(wake.stt_backend),
        wake_word_auto_hide_sec=float(wake.auto_hide_sec),
        wake_word_ack_phrases=list(wake.ack_phrases),
        wake_word_input_device=str(wake.input_device or ""),
        voice_id_enabled=bool(vcfg.enabled),
        voice_id_threshold=float(vcfg.threshold),
        ollama_host=str(brain.get("ollama_host", "http://127.0.0.1:11434") or "http://127.0.0.1:11434"),
        ollama_model=str(brain.get("ollama_model", "qwen2.5:7b") or "qwen2.5:7b"),
        hybrid_enabled=bool(hybrid.get("enabled", True)),
        concise_mode=bool(brain.get("concise_mode", False)),
        fallback_api_enabled=bool(fb.get("enabled", True)),
        fallback_api_base_url=str(
            fb.get("base_url", "https://generativelanguage.googleapis.com/v1beta/openai")
            or "https://generativelanguage.googleapis.com/v1beta/openai"
        ),
        fallback_api_model=str(fb.get("model", "gemini-3.5-flash-lite") or "gemini-3.5-flash-lite"),
        fallback_api_key_env=str(fb.get("api_key_env", "GEMINI_API_KEY") or "GEMINI_API_KEY"),
    )


def save_tray_settings(base_dir: Path, settings: TraySettings) -> Path:
    """config/agent.json의 보이스/서버/가중치/업데이터/하이브리드 LLM 항목만 안전하게 병합 저장한다(다른 키 보존)."""
    cfg_path = Path(base_dir).resolve() / "config" / "agent.json"
    example_path = Path(base_dir).resolve() / "config" / "agent.example.json"

    if cfg_path.exists():
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
    elif example_path.exists():
        data = json.loads(example_path.read_text(encoding="utf-8"))
    else:
        data = {}

    if not isinstance(data, dict):
        raise ValueError("config/agent.json 형식이 올바르지 않습니다.")

    voice = data.setdefault("voice", {})
    voice["enabled"] = bool(settings.voice_enabled)
    voice["auto_play"] = bool(settings.auto_play)

    gs = voice.setdefault("gpt_sovits", {})
    gs["enabled"] = bool(settings.gpt_sovits_enabled)
    if settings.sovits_weights_path is not None:
        gs["sovits_weights_path"] = str(settings.sovits_weights_path).strip()
    if settings.gpt_weights_path is not None:
        gs["gpt_weights_path"] = str(settings.gpt_weights_path).strip()
    gs["ref_audio_path"] = str(settings.ref_audio_path).strip()
    gs["text_split_method"] = str(settings.text_split_method).strip() or "cut1"
    extra = gs.setdefault("extra_params", {})
    if isinstance(extra, dict):
        extra["temperature"] = _normalize_temperature(settings.temperature)

    srv = gs.setdefault("server", {})
    srv["auto_start"] = bool(settings.server_auto_start)
    srv["install_dir"] = str(settings.server_install_dir).strip()
    srv["python_exe"] = str(settings.server_python_exe).strip() or "runtime/python.exe"
    srv["yaml"] = str(settings.server_yaml).strip() or "GPT_SoVITS/configs/tts_infer.yaml"

    upd = data.setdefault("updater", {})
    upd["enabled"] = bool(settings.updater_enabled)
    upd["manifest_url"] = str(settings.updater_manifest_url).strip()
    upd["auto_apply"] = bool(settings.updater_auto_apply)

    if settings.progress_enabled is not None:
        prog = data.setdefault("progress", {})
        if isinstance(prog, dict):
            prog["enabled"] = bool(settings.progress_enabled)

    if any(
        val is not None
        for val in (
            settings.ollama_host,
            settings.ollama_model,
            settings.hybrid_enabled,
            settings.concise_mode,
            settings.fallback_api_enabled,
            settings.fallback_api_base_url,
            settings.fallback_api_model,
            settings.fallback_api_key_env,
        )
    ):
        brain = data.setdefault("brain", {})
        if settings.ollama_host is not None:
            brain["ollama_host"] = str(settings.ollama_host).strip() or "http://127.0.0.1:11434"
        if settings.ollama_model is not None:
            brain["ollama_model"] = str(settings.ollama_model).strip() or "qwen2.5:7b"
        if settings.hybrid_enabled is not None:
            hybrid = brain.setdefault("hybrid", {})
            if isinstance(hybrid, dict):
                hybrid["enabled"] = bool(settings.hybrid_enabled)
        if settings.concise_mode is not None:
            brain["concise_mode"] = bool(settings.concise_mode)
        if any(
            val is not None
            for val in (
                settings.fallback_api_enabled,
                settings.fallback_api_base_url,
                settings.fallback_api_model,
                settings.fallback_api_key_env,
            )
        ):
            fb = brain.setdefault("fallback_api", {})
            if isinstance(fb, dict):
                if settings.fallback_api_enabled is not None:
                    fb["enabled"] = bool(settings.fallback_api_enabled)
                if settings.fallback_api_base_url is not None:
                    fb["base_url"] = (
                        str(settings.fallback_api_base_url).strip()
                        or "https://generativelanguage.googleapis.com/v1beta/openai"
                    )
                if settings.fallback_api_model is not None:
                    fb["model"] = str(settings.fallback_api_model).strip() or "gemini-3.5-flash-lite"
                if settings.fallback_api_key_env is not None:
                    fb["api_key_env"] = str(settings.fallback_api_key_env).strip() or "GEMINI_API_KEY"

    wake_updates = {
        "enabled": settings.wake_word_enabled,
        "phrases": settings.wake_word_phrases,
        "stt_backend": settings.wake_word_stt_backend,
        "auto_hide_sec": settings.wake_word_auto_hide_sec,
        "ack_phrases": settings.wake_word_ack_phrases,
        "input_device": settings.wake_word_input_device,
    }
    if any(val is not None for val in wake_updates.values()):
        wake = data.get("wake_word")
        if not isinstance(wake, dict):
            wake = {}
            data["wake_word"] = wake
        if settings.wake_word_enabled is not None:
            wake["enabled"] = bool(settings.wake_word_enabled)
        if settings.wake_word_phrases is not None:
            phrases = [str(p).strip() for p in settings.wake_word_phrases if str(p).strip()]
            wake["phrases"] = phrases or list(DEFAULT_WAKE_PHRASES)
        if settings.wake_word_stt_backend is not None:
            backend = str(settings.wake_word_stt_backend).strip().lower().replace("-", "_")
            wake["stt_backend"] = backend if backend in STT_BACKEND_CHOICES else "auto"
        if settings.wake_word_auto_hide_sec is not None:
            try:
                wake["auto_hide_sec"] = max(1.0, float(settings.wake_word_auto_hide_sec))
            except (TypeError, ValueError):
                pass
        if settings.wake_word_ack_phrases is not None:
            acks = [str(a).strip() for a in settings.wake_word_ack_phrases if str(a).strip()]
            wake["ack_phrases"] = acks or list(DEFAULT_ACK_PHRASES)
        if settings.wake_word_input_device is not None:
            # ""는 '시스템 기본 사용'을 뜻하며 키를 지우지 않고 빈 문자열로 저장한다.
            wake["input_device"] = str(settings.wake_word_input_device).strip()

    if settings.voice_id_enabled is not None or settings.voice_id_threshold is not None:
        vid = data.get("voice_id")
        if not isinstance(vid, dict):
            vid = {}
            data["voice_id"] = vid
        if settings.voice_id_enabled is not None:
            vid["enabled"] = bool(settings.voice_id_enabled)
        if settings.voice_id_threshold is not None:
            vid["threshold"] = clamp_threshold(float(settings.voice_id_threshold))

    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = cfg_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(cfg_path)
    return cfg_path


def save_wake_word_enabled(base_dir: Path, enabled: bool) -> Path:
    """트레이 토글용: config/agent.json의 wake_word.enabled만 최소 변경으로 저장한다(다른 키 보존)."""
    cfg_path = Path(base_dir).resolve() / "config" / "agent.json"
    example_path = Path(base_dir).resolve() / "config" / "agent.example.json"
    if cfg_path.exists():
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
    elif example_path.exists():
        data = json.loads(example_path.read_text(encoding="utf-8"))
    else:
        data = {}
    if not isinstance(data, dict):
        raise ValueError("config/agent.json 형식이 올바르지 않습니다.")
    wake = data.get("wake_word")
    if not isinstance(wake, dict):
        wake = {}
        data["wake_word"] = wake
    wake["enabled"] = bool(enabled)
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = cfg_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(cfg_path)
    return cfg_path


def record_voice_samples_sync(
    device_name: str = "",
    *,
    max_sec: float = 6.0,
    silence_sec: float = 1.0,
    sample_rate: int = SAMPLE_RATE,
    chunk_sec: float = CHUNK_SEC,
    audio_factory: Callable[[], Any] | None = None,
) -> list[int]:
    """v1.4.0 Voice ID 등록용 마이크 녹음 (동기, int16 샘플 목록을 돌려줌).

    말을 마치고 `silence_sec`(기본 1초) 조용하면 자동 종료하고, 최대 `max_sec`(기본 6초)까지만 녹음한다.
    원본은 메모리에만 있어 이 함수를 벗어나면 프로필용 특징 추출에만 쓰이고 저장하지 않는다.
    """
    sr = int(sample_rate)
    source = audio_factory() if audio_factory is not None else make_audio_source(device_name)
    source.open()
    samples_out: list[int] = []
    try:
        got_speech = False
        silent_samples = 0
        max_samples = max(1, int(max_sec * sr))
        chunk_n = max(1, int(sr * chunk_sec))
        silence_limit = int(silence_sec * sr)
        while len(samples_out) < max_samples:
            data = source.read_chunk(chunk_n, timeout_sec=0.3)
            if data is None:
                break
            if not data:
                continue
            chunk = pcm16_bytes_to_samples(data)
            if not chunk:
                continue
            samples_out.extend(chunk)
            level = compute_level_percent(chunk)
            if level >= 5:
                got_speech = True
                silent_samples = 0
            elif got_speech:
                silent_samples += len(chunk)
                if silent_samples >= silence_limit:
                    break
    finally:
        try:
            source.close()
        except Exception:
            pass
    return samples_out[:max_samples]


class TrayController:
    """PySide6 UI와 분리된 트레이 백엔드 컨트롤러 (단위 테스트 가능)."""

    def __init__(
        self,
        base_dir: Path | None = None,
        cfg: AgentConfig | None = None,
        server_manager: GPTSoVITSServerManager | None = None,
        brain_factory: Callable[[AgentConfig], Brain] | None = None,
        voice_factory: Callable[[AgentConfig], VoiceEngine] | None = None,
        weights_applier: Callable[..., tuple[bool, str]] | None = None,
        update_checker: Callable[..., UpdateInfo | None] | None = None,
        update_performer: Callable[..., dict[str, Any]] | None = None,
        playback: AudioPlaybackController | None = None,
        app_version: str | None = None,
        job_watcher: JobWatcher | None = None,
        remote_api: RemoteAPIServer | None = None,
        progress: ProgressTracker | None = None,
        pilot_engine: Any | None = None,
        memory_store: Any | None = None,
        reminder_scheduler: Any | None = None,
    ) -> None:
        self.base_dir = Path(base_dir).resolve() if base_dir else Path(__file__).resolve().parent.parent
        self.cfg = cfg or load_config(base_dir=self.base_dir, ensure_dirs=True)
        self.progress = progress if progress is not None else get_progress_tracker()
        self.progress.set_enabled(resolve_progress_enabled(self.cfg.raw))
        gs_srv = (self.cfg.voice.get("gpt_sovits", {}) or {}).get("server", {}) or {}
        self.server = server_manager or GPTSoVITSServerManager(gs_srv, base_dir=self.base_dir, progress=self.progress)
        self.playback = playback or AudioPlaybackController()
        self._brain_factory = brain_factory or self._default_brain
        self._voice_factory = voice_factory or self._default_voice
        # v1.19.2: 마지막으로 만든 VoiceEngine — 목소리 음량 변경을 실행 중 엔진에도 바로 반영한다.
        self._last_voice_engine: VoiceEngine | None = None
        self._weights_applier = weights_applier or apply_weights
        self._update_checker = update_checker or check_for_update
        self._update_performer = update_performer or perform_update
        self._explicit_app_version = app_version
        self.last_server_status: ServerStatus | None = None
        self.last_voice_status: str = "대기 중"
        self.last_update_status: str = ""
        self.last_remote_status: str = "원격 비활성"
        self.last_audio_path: Path | None = None
        self.job_watcher: JobWatcher | None = job_watcher
        self.remote_api: RemoteAPIServer | None = remote_api
        # v0.9.1: 원격 agent.update가 업데이트 핸드오버를 띄운 뒤 앱을 종료시키는 훅(트레이 메인에서 연결)
        self.remote_restart_hook: Callable[[str], Any] | None = None
        self.wake_listener: WakeWordListener | None = None
        self.last_wake_status: str = "음성 호출 대기"
        # v1.19.6: 사용자가 누른 '마이크 수음 중지' 상태(런타임 전용) + 실제 반영 콜백(트레이 메인이 설치)
        self.wake_muted: bool = False
        self.wake_mute_applier: Callable[[], Any] | None = None
        # v0.7.2: 보이스 폴백 1회 안내·서버 첫 음성 지연 기동 상태
        self.last_voice_notice: str = ""
        self._voice_fallback_active: bool = False
        self._last_server_retry_ts: float = 0.0
        self.server_retry_interval_sec: float = 30.0
        self._clock: Callable[[], float] = time.monotonic
        # v1.4.0: HUD 상태 수집(TTL 2초 캐시) · 호출어 이벤트 로거 · 외형(agent-appearance-tool) 신호 브리지
        self._stats_provider = SystemStatsProvider(ttl_s=2.0)
        self._wake_event_logger: WakeEventLogger | None = None
        self.appearance_bridge = AppearanceBridge(
            state_path=self.base_dir / "outputs" / "hud" / "appearance_state.json"
        )
        # v1.5.0: Pilot 1 안전 화면 제어 엔진(주 경로 Skydive, 선택적 UIA/OCR 보조, ApprovalQueue·AppearanceBridge 연동)
        self.pilot_engine: Any | None = pilot_engine if pilot_engine is not None else self._build_pilot_engine()
        # v1.7.0: 장기 기억 저장소·리마인더 스케줄러(지연 생성 — 설정 비활성/생성 실패 시 None)
        self._memory_store: Any | None = memory_store
        self._memory_store_ready: bool = memory_store is not None
        self.reminder_scheduler: Any | None = reminder_scheduler
        self._reminder_scheduler_ready: bool = reminder_scheduler is not None
        # v1.7.0: 리마인더 발화 시 트레이 알림을 내보낼 훅(tray 메인에서 bridge.notify.emit으로 연결)
        self.reminder_notify_hook: Callable[[str, str], Any] | None = None
        self.last_reminder_fired: dict[str, Any] | None = None
        self._last_reminder_tts_thread: threading.Thread | None = None
        # v1.9.0: 브라우저 도구 컨트롤러(지연 생성 — tools.browser_enabled=false/생성 실패 시 None)
        self._browser_controller: Any | None = None
        self._browser_controller_ready: bool = False
        # v1.10.0: 승인 대기 통합 실행기(지연 생성) + 승인 결과 트레이 알림 훅
        self._approval_runner: Any | None = None
        self._approval_runner_ready: bool = False
        self.approval_notify_hook: Callable[[str, str], Any] | None = None
        self.last_approval_outcome: dict[str, Any] | None = None
        # v1.13.0: 디코 대리 모드 엔진(지연 생성) · 장치 목록 캐시 · 브라우저 상태 캐시
        self._discord_proxy_engine: Any | None = None
        self._discord_devices_cache: dict[str, Any] = {"inputs": [], "outputs": [], "error": ""}
        self._browser_status_cache: dict[str, Any] = {"ts": 0.0, "val": {}}
        self.last_discord_proxy_status: dict[str, Any] = {}
        # v1.15.2: 5분 1회용 페어링 카드 창(살아 있는 동안 참조 유지 — 닫히면 None)
        self._pair_card_window: Any | None = None

    # --- v1.7.0 장기 기억·리마인더 -------------------------------------
    def memory_store_instance(self) -> Any | None:
        """v1.7.0: 설정(`memory`)으로 MemoryStore를 지연 생성해 캐시한다. 비활성·실패 시 None."""
        if not self._memory_store_ready:
            self._memory_store_ready = True
            try:
                from aki_agent.memory_store import build_memory_store_from_config

                self._memory_store = build_memory_store_from_config(self.cfg.raw, base_dir=self.base_dir)
            except Exception as exc:  # noqa: BLE001 - 기억 저장소 실패가 트레이를 막지 않는다
                logger.warning("[기억] 저장소 생성 실패: %s", exc)
                self._memory_store = None
        return self._memory_store

    def _build_reminder_scheduler(self) -> Any | None:
        try:
            from aki_agent.reminder_scheduler import build_reminder_scheduler_from_config

            return build_reminder_scheduler_from_config(
                self.cfg.raw, base_dir=self.base_dir, on_reminder_due=self._on_reminder_due
            )
        except Exception as exc:  # noqa: BLE001 - 스케줄러 생성 실패가 트레이를 막지 않는다
            logger.warning("[리마인더] 스케줄러 생성 실패: %s", exc)
            return None

    def reminder_scheduler_instance(self) -> Any | None:
        """v1.7.0: 설정(`reminders`)으로 ReminderScheduler를 지연 생성해 캐시한다. 비활성·실패 시 None."""
        if not self._reminder_scheduler_ready:
            self._reminder_scheduler_ready = True
            self.reminder_scheduler = self._build_reminder_scheduler()
        return self.reminder_scheduler

    def start_reminder_scheduler(self) -> bool:
        """v1.7.0: 리마인더 백그라운드 폴러를 시작한다(트레이 시작 시 호출)."""
        sched = self.reminder_scheduler_instance()
        if sched is None:
            return False
        try:
            return bool(sched.start())
        except Exception as exc:  # noqa: BLE001
            logger.warning("[리마인더] 폴러 시작 실패: %s", exc)
            return False

    def stop_reminder_scheduler(self) -> bool:
        sched = self.reminder_scheduler
        if sched is None:
            return True
        try:
            return bool(sched.stop())
        except Exception as exc:  # noqa: BLE001
            logger.warning("[리마인더] 폴러 정지 실패: %s", exc)
            return False

    def _speak_reminder(self, text: str) -> None:
        """v1.7.0: 리마인더 TTS 발화(백그라운드 스레드 — 폴러를 막지 않는다)."""
        try:
            self.ensure_server_for_speech()
            voice = self._voice_factory(self.cfg)
            res = voice.speak(f"리마인더예요. {text}", play=True)
            if getattr(res, "output_path", None) and Path(res.output_path).exists():
                self.last_audio_path = Path(res.output_path)
            self._record_voice_result(res)
        except Exception as exc:  # noqa: BLE001 - TTS 실패가 폴러/트레이를 막지 않는다
            logger.warning("[리마인더] TTS 발화 실패: %s", exc)

    def _on_reminder_due(self, reminder: Any) -> dict[str, Any]:
        """v1.7.0: 도래한 리마인더 → 트레이 알림 + 선택 TTS + AppearanceBridge happy/talking 짧은 신호."""
        text = str(getattr(reminder, "text", reminder) or "").strip()
        if not text:
            return {"notified": False, "tts_scheduled": False}
        self.last_reminder_fired = {"text": text, "fired_at": time.time()}
        # 1) 외형 신호: talking + happy (3000ms 뒤 자동 복귀는 외형 도구 규격)
        try:
            self.appearance_bridge.emit(base="talking", emotion="happy", duration_ms=3000)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[리마인더] 외형 신호 실패: %s", exc)
        # 2) 트레이 알림
        notified = False
        hook = self.reminder_notify_hook
        if callable(hook):
            try:
                hook("⏰ 아키 리마인더", text)
                notified = True
            except Exception as exc:  # noqa: BLE001
                logger.warning("[리마인더] 트레이 알림 실패: %s", exc)
        # 3) 선택적 TTS — 설정 reminders.speak + voice.enabled일 때만, 별도 스레드로
        tts_scheduled = False
        rc = self.cfg.reminders if isinstance(self.cfg.reminders, dict) else {}
        if bool(rc.get("speak", True)) and bool(self.cfg.voice.get("enabled", True)):
            worker = threading.Thread(
                target=self._speak_reminder, args=(text,), name="aki-reminder-tts", daemon=True
            )
            self._last_reminder_tts_thread = worker
            worker.start()
            tts_scheduled = True
        return {"notified": notified, "tts_scheduled": tts_scheduled}

    def reminder_status_snapshot(self) -> dict[str, Any]:
        """v1.7.0: 원격 우체통 `reminder.status`용 읽기 전용 스냅샷 — 대기 건수·다음 예정 시각만(원문 비노출)."""
        sched = self.reminder_scheduler_instance()
        if sched is None or not hasattr(sched, "status_snapshot"):
            return {
                "enabled": False,
                "running": False,
                "pending_count": 0,
                "next_due_at": "",
                "next_due_at_epoch": None,
                "next_due_ko": "",
            }
        try:
            snap = sched.status_snapshot()
        except Exception as exc:  # noqa: BLE001 - 진단 실패가 우체통을 깨면 안 된다
            logger.warning("[리마인더] 상태 조회 실패: %s", exc)
            return {
                "enabled": False,
                "running": False,
                "pending_count": 0,
                "next_due_at": "",
                "next_due_at_epoch": None,
                "next_due_ko": "",
                "last_error": str(exc)[:200],
            }
        if not isinstance(snap, dict):
            snap = {}
        # 원문(text 등)이 절대 새지 않도록 보고 싶은 키만 추려 반환한다
        return {
            "enabled": bool(snap.get("enabled", False)),
            "running": bool(snap.get("running", False)),
            "pending_count": int(snap.get("pending_count", 0) or 0),
            "next_due_at": str(snap.get("next_due_at", "") or ""),
            "next_due_at_epoch": snap.get("next_due_at_epoch"),
            "next_due_ko": str(snap.get("next_due_ko", "") or ""),
        }

    def _build_pilot_engine(self) -> Any | None:
        """v1.5.0: 설정(`pilot`·`skydive`)으로 PilotEngine을 만든다. 실패해도 트레이가 뜨도록 None."""
        try:
            from aki_agent.pilot_adapters import get_default_adapters
            from aki_agent.pilot_loop import PilotConfig, PilotEngine, SkydivePilotDriver
            from aki_agent.skydive import SkydiveClient, SkydiveConfig

            pcfg = PilotConfig.from_agent(self.cfg)
            driver = None
            try:
                sk_raw = self.cfg.raw.get("skydive") if isinstance(self.cfg.raw, dict) else {}
                sk_cfg = SkydiveConfig.from_dict(sk_raw if isinstance(sk_raw, dict) else {})
                uia, ocr = get_default_adapters(uia_enabled=pcfg.uia_enabled, ocr_enabled=pcfg.ocr_enabled)
                client = SkydiveClient(sk_cfg, base_dir=self.base_dir)
                driver = SkydivePilotDriver(
                    client,
                    enabled=bool(sk_cfg.enabled),
                    uia_adapter=uia,
                    ocr_adapter=ocr,
                    max_elements=pcfg.max_elements,
                )
            except Exception:
                driver = None
            return PilotEngine(
                driver=driver,
                config=pcfg,
                approvals=ApprovalQueue(self.cfg.pending_actions_file),
                appearance_bridge=self.appearance_bridge,
            )
        except Exception:
            return None

    def browser_controller_instance(self) -> Any | None:
        """v1.9.0: 설정(`tools.browser_enabled`)으로 BrowserController를 지연 생성해 캐시한다. 비활성·실패 시 None."""
        if not self._browser_controller_ready:
            self._browser_controller_ready = True
            try:
                from aki_agent.browser_tools import build_browser_controller_from_config

                self._browser_controller = build_browser_controller_from_config(
                    self.cfg.raw,
                    base_dir=self.base_dir,
                    appearance_bridge=self.appearance_bridge,
                )
            except Exception as exc:  # noqa: BLE001 - 브라우저 컨트롤러 실패가 트레이를 막지 않는다
                logger.warning("[브라우저] 컨트롤러 생성 실패: %s", exc)
                self._browser_controller = None
        return self._browser_controller

    def browser_status_snapshot(self) -> dict[str, Any]:
        """v1.12.0: 원격/로컬 상태 확인용 — 활성 브라우저 백엔드·Obscura 경로·버전 탐지 요약."""
        ctrl = self.browser_controller_instance()
        if ctrl is None:
            return {
                "ok": False,
                "status": "browser_disabled",
                "message": "tools.browser_enabled=false라 브라우저 도구가 꺼져 있어요.",
            }
        try:
            return dict(ctrl.handle_status())
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "status": "error",
                "message": f"브라우저 상태 확인 실패: {type(exc).__name__}: {exc}",
            }

    def close_browser_controller(self) -> None:
        """v1.9.0: Playwright 브라우저 등 브라우저 도구 자원을 안전하게 닫는다."""
        ctrl = getattr(self, "_browser_controller", None)
        if ctrl is None:
            return
        try:
            ctrl.close()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[브라우저] 종료 실패: %s", exc)

    # --- v1.10.0 승인 대기 통합 실행기·트레이 승인 UI ----------------------
    def _build_approval_runner(self) -> Any | None:
        """v1.10.0: 승인 대기 항목을 실제 핸들러로 실행하는 통합 실행기를 만든다(실패 시 None)."""
        try:
            from aki_agent.approval import ApprovalQueue
            from aki_agent.approval_runner import ApprovalRunner
            from aki_agent.shell_tool import ShellExecutor

            raw = self.cfg.raw if isinstance(self.cfg.raw, dict) else {}
            tools_cfg = raw.get("tools") if isinstance(raw.get("tools"), dict) else {}
            shell_executor = None
            if bool(tools_cfg.get("shell_enabled", True)):
                try:
                    shell_executor = ShellExecutor(tools_cfg, base_dir=self.base_dir)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("[승인] 셸 실행기 생성 실패: %s", exc)
            return ApprovalRunner(
                ApprovalQueue(self.cfg.pending_actions_file),
                memory_store=self.memory_store_instance(),
                reminder_scheduler=self.reminder_scheduler_instance(),
                shell_executor=shell_executor,
                browser_controller=self.browser_controller_instance(),
                pilot_engine=getattr(self, "pilot_engine", None),
                config=self.cfg,
                base_dir=self.base_dir,
            )
        except Exception as exc:  # noqa: BLE001 - 실행기 생성 실패가 트레이를 막지 않는다
            logger.warning("[승인] 통합 실행기 생성 실패: %s", exc)
            return None

    def approval_runner_instance(self) -> Any | None:
        """v1.10.0: ApprovalRunner를 지연 생성해 캐시한다."""
        if not self._approval_runner_ready:
            self._approval_runner_ready = True
            self._approval_runner = self._build_approval_runner()
        return self._approval_runner

    def pending_approval_count(self) -> int:
        """v1.10.0: 트레이 메뉴 `⏳ 승인 대기 (N건)`용 대기 건수(읽기 전용)."""
        try:
            return len(ApprovalQueue(self.cfg.pending_actions_file).list_actions(status="pending"))
        except Exception as exc:  # noqa: BLE001 - 큐 파일 손상·권한 오류는 0건으로 표시
            logger.warning("[승인] 대기 건수 조회 실패: %s", exc)
            return 0

    def list_pending_approvals(self) -> list[dict[str, Any]]:
        """v1.10.0: 승인 대기 항목 요약 목록(민감값 마스킹) — 트레이 다이얼로그·원격 approval.list 공용."""
        try:
            from aki_agent.approval_runner import MAX_LIST_ITEMS, approval_item_summary

            items = ApprovalQueue(self.cfg.pending_actions_file).list_actions(status="pending")
            return [approval_item_summary(act) for act in items[:MAX_LIST_ITEMS]]
        except Exception as exc:  # noqa: BLE001
            logger.warning("[승인] 대기 목록 조회 실패: %s", exc)
            return []

    def approval_menu_label(self) -> str:
        """v1.10.0: 트레이 메뉴 문구 `⏳ 승인 대기 (N건)`."""
        return format_approval_menu_label(self.pending_approval_count())

    def decide_approval(self, action_id: str, decision: str, *, source: str = "tray") -> dict[str, Any]:
        """v1.10.0: 승인(`approve`) 및 실행 또는 거부(`reject`). 결과는 트레이 알림 + 짧은 외형 신호로 알린다."""
        runner = self.approval_runner_instance()
        if runner is None:
            res = {
                "ok": False,
                "action_id": str(action_id or ""),
                "decision": str(decision or ""),
                "status": "",
                "executed": False,
                "blocked": False,
                "error_code": "runner_unavailable",
                "error": "승인 실행기를 초기화하지 못했어요.",
                "result_text": "승인 실행기를 초기화하지 못했어요.",
            }
            self._notify_approval_outcome(res)
            return res
        try:
            res = runner.decide(action_id, decision, note=f"{source} 승인 UI")
        except Exception as exc:  # noqa: BLE001 - 예기치 않은 오류로 트레이가 죽지 않는다
            res = {
                "ok": False,
                "action_id": str(action_id or ""),
                "decision": str(decision or ""),
                "status": "",
                "executed": False,
                "blocked": False,
                "error_code": str(getattr(exc, "error_code", "") or "approval_error"),
                "error": f"승인 처리 중 오류: {exc}",
                "result_text": f"승인 처리 중 오류: {exc}",
            }
        if not isinstance(res, dict):
            res = {"ok": False, "error": "올바르지 않은 승인 결과"}
        self.last_approval_outcome = dict(res)
        self._record_approval_memory(res)
        self._notify_approval_outcome(res)
        return res

    def _record_approval_memory(self, res: dict[str, Any]) -> None:
        """v1.16.0: 승인 결과(성공·실패·거부·차단)를 대화 기억(LocalMemory)에 한 줄로 남긴다."""
        try:
            action_id = str(res.get("action_id") or "").strip()
            if not action_id:
                return
            summary = str(res.get("chat_message") or res.get("result_text") or res.get("error") or "").strip()
            if not summary:
                return
            memory = LocalMemory(
                memory_dir=self.cfg.memory_dir,
                max_history=int(self.cfg.brain.get("max_history_messages", 20)),
                auto_summarize_after=int(self.cfg.brain.get("auto_summarize_after", 16)),
            )
            memory.append("assistant", f"[승인 결과] {summary}")
        except Exception as exc:  # noqa: BLE001 - 기억 기록 실패가 승인 처리를 막지 않는다
            logger.warning("[승인] 결과 기억 기록 실패: %s", exc)

    def _notify_approval_outcome(self, res: dict[str, Any]) -> None:
        """v1.10.0: 승인 결과를 트레이 알림 훅 + 선택적 AppearanceBridge 짧은 신호로 보여 준다."""
        ok = bool(res.get("ok"))
        blocked = bool(res.get("blocked"))
        executed = bool(res.get("executed"))
        decision = str(res.get("decision") or "")
        text = str(res.get("result_text") or res.get("error") or "")
        kind = str(res.get("kind_label") or res.get("kind") or "").strip()
        if blocked:
            title = "⛔ 승인 차단"
            body = text or "안전 정책상 차단했어요."
        elif ok and executed:
            title = "✅ 승인 및 실행 완료"
            body = f"{kind}: {text}" if kind else text
        elif ok and decision == "reject":
            title = "❌ 승인 거부"
            body = text or "요청을 거부했어요."
        else:
            title = "⚠️ 승인 처리 실패"
            body = text or "승인 처리를 완료하지 못했어요."
        hook = self.approval_notify_hook
        if callable(hook):
            try:
                hook(title, str(body)[:300])
            except Exception as exc:  # noqa: BLE001
                logger.warning("[승인] 트레이 알림 실패: %s", exc)
        try:
            if ok and executed:
                self.appearance_bridge.emit(base="talking", emotion="happy", duration_ms=2500)
            elif blocked or not ok:
                self.appearance_bridge.emit(base="idle", emotion="sad", duration_ms=2500)
        except Exception as exc:  # noqa: BLE001 - 외형 신호 실패는 무시
            logger.warning("[승인] 외형 신호 실패: %s", exc)

    def pilot_status_snapshot(self) -> dict[str, Any]:
        """v1.5.0: 트레이/HUD·원격 `pilot.status`용 읽기 전용 Pilot 상태 스냅샷."""
        engine = getattr(self, "pilot_engine", None)
        if engine is not None and hasattr(engine, "status_snapshot"):
            try:
                snap = engine.status_snapshot()
                if isinstance(snap, dict):
                    return snap
            except Exception:
                pass
        return {
            "state": "idle",
            "state_label": "대기",
            "running": False,
            "approval_pending": False,
            "steps_executed": 0,
            "steps_attempted": 0,
            "max_steps": 0,
            "idle_timeout_sec": 0,
            "last_stop_reason": "",
            "last_message": "",
            "approval_id": "",
        }

    def emergency_stop_pilot(self, reason: str = "manual_stop") -> dict[str, Any]:
        """v1.5.0: 트레이/HUD `긴급 정지` — 실행 중인 Pilot을 즉시 중단 요청한다."""
        engine = getattr(self, "pilot_engine", None)
        if engine is not None and hasattr(engine, "emergency_stop"):
            try:
                snap = engine.emergency_stop(reason)
                if isinstance(snap, dict):
                    return snap
            except Exception:
                pass
        return self.pilot_status_snapshot()

    @property
    def app_version(self) -> str:
        if self._explicit_app_version:
            return self._explicit_app_version
        return effective_app_version(self.cfg.version)

    def _default_brain(self, cfg: AgentConfig) -> Brain:
        """v1.7.0: 도구 레지스트리(tool-call 루프·pilot.execute·list_directory·memory/reminder 도구)와 장기 기억 주입까지 연결한 기본 두뇌."""
        memory = LocalMemory(
            memory_dir=cfg.memory_dir,
            max_history=int(cfg.brain.get("max_history_messages", 20)),
            auto_summarize_after=int(cfg.brain.get("auto_summarize_after", 16)),
        )
        fb_limit = float(cfg.brain.get("fallback_api", {}).get("daily_cost_limit_usd", 0.5))
        tracker = DailyCostTracker(cfg.api_usage_file, fb_limit)
        approvals = ApprovalQueue(cfg.pending_actions_file)
        skydive_handler = build_skydive_handler(
            cfg.raw,
            base_dir=cfg.base_dir,
            approvals=approvals,
        )
        memory_store = self.memory_store_instance()
        reminder_scheduler = self.reminder_scheduler_instance()
        tool_registry = None
        try:
            from aki_agent.tool_loop import build_assistant_tool_registry

            tool_registry = build_assistant_tool_registry(
                cfg,
                base_dir=cfg.base_dir,
                pilot_engine=getattr(self, "pilot_engine", None),
                stats_provider=self._stats_provider,
                ollama_lister=self._tool_ollama_lister,
                switch_model=self._tool_switch_model,
                memory_store=memory_store,
                reminder_scheduler=reminder_scheduler,
                appearance_bridge=self.appearance_bridge,
                browser_controller=self.browser_controller_instance(),
                vision_cost_check=tracker.can_spend,
                vision_cost_record=tracker.record,
            )
        except Exception as exc:  # noqa: BLE001 - 레지스트리 생성 실패가 대화를 막지 않는다
            logger.warning("[도구] 기본 레지스트리 생성 실패 → 일반 채팅만 사용: %s", exc)
            tool_registry = None
        return Brain(
            cfg.brain,
            cfg.persona,
            memory,
            tracker,
            skydive_handler=skydive_handler,
            tool_registry=tool_registry,
            approval_queue=approvals,
            memory_store=memory_store,
            persona_tone=cfg.persona_tone,
        )

    def _tool_ollama_lister(self) -> dict[str, Any]:
        """v1.6.0: tool-call용 Ollama 모델 목록(JSON 직렬화 가능한 dict)."""
        models, status = self.list_ollama_models()
        return {
            "models": [m.to_dict() for m in models],
            "status": status,
        }

    def _tool_switch_model(self, model_name: Any) -> dict[str, Any]:
        """v1.6.0: tool-call용 Ollama 모델 전환 결과."""
        ok, msg = self.switch_ollama_model(str(model_name or ""))
        return {"ok": bool(ok), "message": msg}

    def _default_voice(self, cfg: AgentConfig) -> VoiceEngine:
        engine = VoiceEngine(
            cfg.voice,
            cfg.audio_output_dir,
            base_dir=cfg.base_dir,
            playback=self.playback,
            progress=self.progress,
        )
        # v1.19.2: 실행 중 엔진을 보관해 두면 슬라이더 변경을 set_output_volume으로 즉시 반영할 수 있다.
        self._last_voice_engine = engine
        return engine

    def _remote_status_snapshot(self) -> dict[str, Any]:
        try:
            stats = self._stats_provider.get()
        except Exception:
            stats = {}
        try:
            model = self.current_ollama_model()
        except Exception:
            model = ""
        return {
            "version": self.app_version,
            "voice_status": self.last_voice_status,
            "badges": self.model_badges(),
            "remote_status": self.last_remote_status,
            # v1.12.0: 원격 /api/status 및 원격 우체통 system.status의 extra.browser로 노출
            "browser": self.browser_status_snapshot(),
            # v1.15.0: 모바일 나전칠기 리모컨 텔레메트리
            "stats": stats if isinstance(stats, dict) else {},
            "ollama_model": model,
            "discord_proxy": self.discord_proxy_status(),
            "pilot": self.pilot_status_snapshot(),
            "appearance": dict(getattr(self.appearance_bridge, "last_state", {}) or {}),
        }

    def remote_connection_info(self) -> dict[str, Any]:
        """v1.15.0: 트레이/설정/HUD용 폰 리모컨 접속 주소·토큰 상태·Tailscale 안내."""
        api_cfg = self.cfg.remote_api if isinstance(self.cfg.remote_api, dict) else {}
        if self.remote_api is not None:
            return self.remote_api.connection_info()
        token_env = str(api_cfg.get("token_env") or "AKI_REMOTE_TOKEN").strip() or "AKI_REMOTE_TOKEN"
        pin_env = str(api_cfg.get("pairing_pin_env") or "AKI_REMOTE_PIN").strip() or "AKI_REMOTE_PIN"
        return build_remote_connection_info(
            api_cfg,
            token=os.environ.get(token_env, "").strip(),
            pairing_pin=os.environ.get(pin_env, "").strip(),
            running=False,
        )

    def remote_pairing_clipboard_text(self) -> tuple[bool, str, str]:
        """v1.15.0: 클립보드 복사용 폰 리모컨 주소·토큰 문자열과 안내 문구를 생성한다(로그/파일 미기록)."""
        info = self.remote_connection_info()
        url = str(info.get("url") or info.get("bind_url") or "http://127.0.0.1:8765")
        token = ""
        pin = ""
        if self.remote_api is not None:
            token = self.remote_api.resolve_token()
            pin = self.remote_api.resolve_pairing_pin()
        else:
            token = os.environ.get(str(info.get("token_env") or "AKI_REMOTE_TOKEN"), "").strip()
            pin = os.environ.get(str(info.get("pairing_pin_env") or "AKI_REMOTE_PIN"), "").strip()

        lines = [f"Aki Remote URL: {url}"]
        if token:
            lines.append(f"Bearer Token: {token}")
        if pin:
            lines.append(f"Pairing PIN: {pin}")
        if not token and not pin:
            lines.append(
                f"※ 환경변수 {info.get('token_env', 'AKI_REMOTE_TOKEN')} 또는 "
                f"{info.get('pairing_pin_env', 'AKI_REMOTE_PIN')} 설정 후 연결하세요."
            )
        notice = (
            f"폰 리모컨 주소({url})와 페어링 토큰을 클립보드에 복사했어요.\n{TAILSCALE_GUIDE_KO}"
            if (token or pin)
            else f"폰 리모컨 주소({url})를 복사했어요. 보안상 토큰({info.get('token_env')}) 설정이 필요합니다.\n{TAILSCALE_GUIDE_KO}"
        )
        return True, "\n".join(lines), notice

    def _resolved_screenshot_dir(self) -> Path:
        """설정 `skydive.screenshot_dir`(상대 경로면 base_dir 기준)를 절대 경로로 푼다."""
        sk_cfg = self.cfg.raw.get("skydive") if isinstance(self.cfg.raw, dict) else {}
        shot_dir_raw = (sk_cfg or {}).get("screenshot_dir") if isinstance(sk_cfg, dict) else None
        if shot_dir_raw and not Path(str(shot_dir_raw)).is_absolute():
            return (self.base_dir / str(shot_dir_raw)).resolve()
        if shot_dir_raw:
            return Path(str(shot_dir_raw)).resolve()
        return (self.base_dir / "outputs" / "skydive").resolve()

    # --- v1.15.2: 5분 1회용 페어링 카드(remote.pair_card) ------------------
    def _pair_card_off_result(self) -> dict[str, Any]:
        """remote_api가 꺼져 있을 때의 친절한 안내 결과(영구 토큰·PIN 없음)."""
        try:
            info = self.remote_connection_info()
        except Exception:
            info = {}
        bind_host = str(info.get("bind_host") or "127.0.0.1")
        try:
            port = int(info.get("port") or 8765)
        except (TypeError, ValueError):
            port = 8765
        msg = (
            "PC의 폰 리모컨 서버(remote_api)가 꺼져 있어 1회용 연결 카드를 만들 수 없어요. "
            "config/agent.json의 remote_api.enabled를 true로 켜고 host를 Tailscale IP(100.x.y.z)로 맞춘 뒤 "
            "아키를 다시 시작해 주세요."
        )
        return {
            "status": "remote_api_off",
            "expires_in_sec": 0,
            "bind_host": bind_host,
            "port": port,
            "tailscale_url": str(info.get("tailscale_url") or ""),
            "screenshot_file": "",
            "message": msg,
            "error_code": "remote_api_off",
        }

    def _show_pair_card_on_main_thread(self, model: Any, shot_dir: Path) -> dict[str, Any]:
        """(GUI 메인 스레드) 페어링 카드를 띄우고 카드 단독 PNG로 캡처한다."""
        from aki_agent.pair_card_window import show_pair_card_and_capture

        prev = self._pair_card_window
        if prev is not None:
            try:
                prev.close()
            except Exception:
                pass
            self._pair_card_window = None

        def _clear() -> None:
            self._pair_card_window = None

        res = show_pair_card_and_capture(model, screenshot_dir=shot_dir, on_closed=_clear)
        self._pair_card_window = res.get("window")
        return res

    def remote_pair_card_mailbox_handler(self) -> dict[str, Any]:
        """v1.15.2: 원격 우체통 `remote.pair_card` 실행기.

        5분 1회용 PIN 발급 → 나전칠기 카드 팝업·단독 캡처 → 비비밀 결과만 돌려준다(PIN·영구 토큰 절대 미포함).
        JobWatcher 스레드에서 호출될 수 있어 카드 창은 Qt 메인 스레드로 넘겨 실행한다.
        """
        api = self.remote_api
        if api is None or not api.is_running:
            return self._pair_card_off_result()
        from aki_agent.pair_card_window import PAIR_CARD_TTL_SEC, build_pair_card_model, run_on_qt_main_thread

        issued = api.issue_one_time_pin(ttl_sec=PAIR_CARD_TTL_SEC)
        pin = str(issued.get("pin") or "")
        try:
            ttl = int(round(float(issued.get("expires_in_sec") or PAIR_CARD_TTL_SEC)))
        except (TypeError, ValueError):
            ttl = PAIR_CARD_TTL_SEC
        remaining = int(round(api.one_time_pin_remaining() or 0)) or ttl
        model = build_pair_card_model(
            pin,
            bind_host=api.host,
            port=api.actual_port,
            expires_in_sec=ttl,
        )
        shot_dir = self._resolved_screenshot_dir()
        try:
            res = run_on_qt_main_thread(lambda: self._show_pair_card_on_main_thread(model, shot_dir))
        except Exception as exc:  # noqa: BLE001
            try:
                api._reset_one_time_pin_for_tests()
            except Exception:
                pass
            return {
                "status": "failed",
                "expires_in_sec": 0,
                "bind_host": api.host,
                "port": api.actual_port,
                "tailscale_url": model.address if model.address_kind == "tailscale" else "",
                "screenshot_file": "",
                "message": f"페어링 카드 창을 띄우지 못했어요: {exc}",
                "error_code": "pair_card_window_failed",
            }
        remaining = max(1, min(ttl, remaining))
        return {
            "status": "ok",
            "expires_in_sec": remaining,
            "bind_host": api.host,
            "port": api.actual_port,
            "tailscale_url": model.address if model.address_kind == "tailscale" else "",
            "screenshot_file": str(res.get("screenshot_file") or ""),
            "message": "",
        }

    def _on_one_time_pin_consumed(self) -> None:
        """1회용 PIN이 폰에서 성공적으로 쓰이면 카드 창을 즉시 닫는다(HTTP 스레드 → GUI 메인 스레드)."""

        def _close() -> None:
            win = self._pair_card_window
            if win is not None:
                try:
                    win.mark_one_time_pin_used()
                except Exception:
                    pass
                self._pair_card_window = None

        try:
            from aki_agent.pair_card_window import post_to_qt_main_thread

            post_to_qt_main_thread(_close)
        except Exception:
            pass

    def _remote_model_switch(self, model_name: str) -> dict[str, Any]:
        ok, msg = self.switch_ollama_model(str(model_name or ""))
        return {"ok": bool(ok), "model": self.current_ollama_model(), "message": msg}

    def _remote_discord_toggle(self, enabled: bool) -> dict[str, Any]:
        return self.set_discord_proxy_enabled(bool(enabled))

    def _remote_emergency_stop(self, reason: str = "mobile_remote_stop") -> dict[str, Any]:
        snap = self.emergency_stop_pilot(reason)
        try:
            self.playback.stop()
        except Exception:
            pass
        return snap

    def _remote_say(self, text: str, play: bool) -> dict[str, Any]:
        if not bool(self.cfg.voice.get("enabled", True)):
            return {"spoken": False, "detail": "설정에 따라 음성 출력이 꺼져 있습니다."}
        self.ensure_server_for_speech()
        voice = self._voice_factory(self.cfg)
        res = voice.speak(text, play=play)
        if res.output_path and Path(res.output_path).exists():
            self.last_audio_path = Path(res.output_path)
        reason, notice = self._record_voice_result(res)
        return {
            "spoken": True,
            "adapter": res.adapter_name,
            "used_fallback": res.used_fallback,
            "played": res.played,
            "audio_file": str(res.output_path) if res.output_path else "",
            "detail": reason,
            "notice": notice,
        }

    def _remote_chat(self, text: str, speak: bool) -> dict[str, Any]:
        brain = self._brain_factory(self.cfg)
        # v1.16.0: 승인 대기 항목에 요청 출처(origin)를 기록해 승인 후 결과를 홈 채팅·음성으로 회신한다.
        origin = {"channel": "remote_chat", "user_text": text, "want_speak": bool(speak)}
        try:
            reply = brain.chat(text, origin=origin)
        except TypeError:
            reply = brain.chat(text)
        except BrainError as exc:
            return {
                "reply": f"[안내] {exc}",
                "provider": "error",
                "model": "",
                "voice_status": "응답 실패",
                "audio_file": "",
                "approval_required": False,
                "approval_id": "",
            }
        audio_file = ""
        voice_status = "음성 미요청"
        if speak and bool(self.cfg.voice.get("enabled", True)):
            try:
                voice = self._voice_factory(self.cfg)
                # 폰 리모컨 채팅은 PC 스피커 대신 폰에서 재생할 수 있도록 파일만 생성한다.
                res = voice.speak(reply.text, play=False)
                if res.output_path and Path(res.output_path).exists():
                    audio_file = str(res.output_path)
                    self.last_audio_path = Path(res.output_path)
                reason, _notice = self._record_voice_result(res)
                voice_status = f"{res.adapter_name} · {reason}"
            except Exception as exc:
                voice_status = f"음성 오류: {exc}"
        return {
            "reply": reply.text,
            "provider": reply.provider,
            "model": reply.model,
            "voice_status": voice_status,
            "audio_file": audio_file,
            # v1.16.0: 승인 대기가 생겼다는 사실을 응답으로 바로 전달(배지·안내 강조용)
            "approval_required": bool(getattr(reply, "approval_required", False)),
            "approval_id": str(getattr(reply, "approval_id", "") or ""),
        }

    def _approval_result_audio(self, text: str) -> str:
        """v1.16.0: 승인 결과 한 줄 요약을 TTS 파일로 생성(재생은 폰/PC 몫)하고 경로를 돌려준다."""
        if not bool(self.cfg.voice.get("enabled", True)):
            return ""
        try:
            self.ensure_server_for_speech()
            voice = self._voice_factory(self.cfg)
            res = voice.speak(str(text or ""), play=False)
            if res.output_path and Path(res.output_path).exists():
                self.last_audio_path = Path(res.output_path)
                return str(res.output_path)
        except Exception as exc:  # noqa: BLE001 - 승인 결과 음성 실패는 텍스트 회신으로 충분
            logger.warning("[승인] 결과 음성 생성 실패: %s", exc)
        return ""

    def _remote_capture_screen(self) -> dict[str, Any]:
        """v1.16.0: 폰 리모컨 캡처 핸들러 — Skydive(짧은 타임아웃 8초) → PySide6 QScreen 폴백."""
        shot_dir = self._resolved_screenshot_dir()
        shot_dir.mkdir(parents=True, exist_ok=True)
        sk_error = ""
        try:
            from aki_agent.skydive import SkydiveClient, SkydiveConfig

            sk_raw = self.cfg.raw.get("skydive") if isinstance(self.cfg.raw, dict) else {}
            sk_cfg_data = dict(sk_raw) if isinstance(sk_raw, Mapping) else {}
            sk_cfg_data["screenshot_dir"] = str(shot_dir)
            sk_cfg_data["timeout_sec"] = min(float(sk_cfg_data.get("timeout_sec", 8.0) or 8.0), 8.0)
            client = SkydiveClient(SkydiveConfig(**sk_cfg_data), base_dir=self.base_dir)
            frame = client.screenshot(monitor=1)
            fpath = Path(frame.image_path).resolve()
            if fpath.is_file() and fpath.stat().st_size > 0:
                return {
                    "ok": True,
                    "path": str(fpath),
                    "filename": fpath.name,
                    "width": int(getattr(frame, "width", 0) or 0),
                    "height": int(getattr(frame, "height", 0) or 0),
                    "source": "skydive",
                    "captured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                }
            sk_error = "Skydive가 빈 화면 파일을 반환했어요"
        except Exception as exc:  # noqa: BLE001
            sk_error = f"{type(exc).__name__}: {exc}"
        # PySide6 QScreen 폴백(가능한 환경에서만)
        try:
            from PySide6.QtGui import QGuiApplication  # type: ignore

            app = QGuiApplication.instance()
            screen = app.primaryScreen() if app is not None else None
            if screen is None:
                raise RuntimeError("Qt 화면 객체 없음")
            pix = screen.grabWindow(0)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%f")[:19]
            out_path = (shot_dir / f"remote_capture_{stamp}.png").resolve()
            if not pix.save(str(out_path), "PNG"):
                raise RuntimeError("QScreen 저장 실패")
            return {
                "ok": True,
                "path": str(out_path),
                "filename": out_path.name,
                "width": int(pix.width()),
                "height": int(pix.height()),
                "source": "qt_qscreen",
                "captured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
        except Exception as exc:  # noqa: BLE001 - 실패 사유를 그대로 돌려준다
            return {
                "ok": False,
                "error_code": "capture_unavailable",
                "error": f"현재 화면을 캡처하지 못했어요 — Skydive {sk_error[:160]} / QScreen {type(exc).__name__}: {exc}"[:300],
            }

    def _remote_update_restart_handler(self, message: str) -> None:
        """v0.9.1: 원격 agent.update가 임시 업데이터를 띄운 뒤 트레이 앱을 조용히 종료하도록 알린다."""
        hook = self.remote_restart_hook
        if callable(hook):
            try:
                hook(str(message or ""))
            except Exception:
                pass

    # --- v1.15.3: 폰 리모컨 원격 켜기(remote.enable) -------------------------
    def _create_remote_api_server(self, api_cfg: dict[str, Any]) -> Any:
        """v1.15.3: 현재 TrayController 콜백 배선으로 RemoteAPIServer를 만든다(기동은 호출자가 start())."""
        return RemoteAPIServer(
            dict(api_cfg or {}),
            base_dir=self.base_dir,
            audio_dir=self.cfg.audio_output_dir,
            screenshot_dir=self._resolved_screenshot_dir(),
            job_watcher=self.job_watcher,
            status_provider=self._remote_status_snapshot,
            stats_provider=self._stats_provider.get,
            chat_handler=self._remote_chat,
            approval_list_provider=self.list_pending_approvals,
            approval_decider=self.decide_approval,
            approval_audio_handler=self._approval_result_audio,
            capture_handler=self._remote_capture_screen,
            model_provider=self.current_ollama_model,
            model_switcher=self._remote_model_switch,
            discord_status_provider=self.discord_proxy_status,
            discord_toggler=self._remote_discord_toggle,
            emergency_stop_handler=self._remote_emergency_stop,
            one_time_pin_consumed_callback=self._on_one_time_pin_consumed,
            # v1.19.2: 아키 목소리 음량 슬라이더 — 조회/저장 + 실행 중 엔진 즉시 반영
            voice_volume_provider=self.voice_output_volume,
            voice_volume_setter=self.set_voice_output_volume,
            # v1.19.6: 마이크 수음(음소거) — 폰 리모컨에서 끄고 켜기
            mic_state_provider=self.wake_mic_state,
            mic_muted_setter=self.set_wake_muted,
        )

    def _remote_enable_state_result(
        self,
        *,
        status: str,
        enabled: bool,
        bind_host: str,
        port: int,
        tailscale_url: str,
        tailscale_detected: bool,
        server_running: bool,
        restarted: bool,
        message: str = "",
        error_code: str = "",
    ) -> dict[str, Any]:
        """remote.enable 결과 딕셔너리(비비밀 필드만 — 토큰·PIN·시크릿 절대 미포함)."""
        out: dict[str, Any] = {
            "status": status,
            "enabled": bool(enabled),
            "bind_host": bind_host,
            "port": int(port),
            "tailscale_url": tailscale_url,
            "tailscale_detected": bool(tailscale_detected),
            "server_running": bool(server_running),
            "restarted": bool(restarted),
            "message": message,
        }
        if error_code:
            out["error_code"] = error_code
        return out

    def remote_enable_mailbox_handler(self) -> dict[str, Any]:
        """v1.15.3: 원격 우체통 `remote.enable` 실행기.

        ① 실제 PC 네트워크에서 Tailscale IPv4(100.64.0.0/10) 자동 감지
        ② 감지 시 그 주소에, 미감지 시 127.0.0.1에만 안전 바인딩(0.0.0.0·::·공인 IP 절대 금지)
        ③ config/agent.json의 remote_api.enabled/host/port만 갱신(다른 설정 보존, 토큰이 비어 있으면 랜덤 생성 저장)
        ④ 이미 떠 있으면 안전 재기동, 꺼져 있으면 즉시 기동 → remote.pair_card가 바로 동작
        반환은 비비밀 상태 필드만(토큰 값은 절대 포함하지 않는다).
        """
        from aki_agent.config import ConfigError, update_remote_api_config
        from aki_agent.remote_api import detect_tailscale_ipv4, generate_remote_token, validate_bind_host

        api_cfg = dict(self.cfg.remote_api or {}) if isinstance(self.cfg.remote_api, dict) else {}

        # 1) Tailscale IPv4 자동 감지 — 100.64.0.0/10만 허용(공인 IP·LAN 주소는 절대 쓰지 않는다)
        tailscale_ip = ""
        try:
            tailscale_ip = detect_tailscale_ipv4()
        except Exception:
            tailscale_ip = ""
        host = "127.0.0.1"
        tailscale_detected = False
        if tailscale_ip:
            try:
                host = validate_bind_host(tailscale_ip, allow_tailscale=True, allow_lan=False)
                tailscale_detected = host != "127.0.0.1"
            except Exception:
                host = "127.0.0.1"
                tailscale_detected = False

        # 2) 포트는 기존 설정값 유지(기본 8765)
        try:
            raw_port = api_cfg.get("port")
            port = int(8765 if raw_port is None else raw_port)
        except (TypeError, ValueError):
            port = 8765
        if not (0 <= port <= 65535):
            port = 8765

        # 3) 토큰: 설정 remote_api.token이 비어 있으면 랜덤 생성해 저장(값은 결과·로그에 절대 안 남긴다)
        existing_token = str(api_cfg.get("token") or "").strip()
        new_token = generate_remote_token() if not existing_token else ""

        # 4) config/agent.json 저장 — 다른 설정은 100% 보존
        try:
            update_remote_api_config(
                base_dir=self.base_dir,
                enabled=True,
                host=host,
                port=port,
                token=new_token or None,
            )
        except Exception as exc:  # noqa: BLE001 - 설정 저장 실패도 결과로 안내
            running = bool(self.remote_api is not None and getattr(self.remote_api, "is_running", False))
            return self._remote_enable_state_result(
                status="failed",
                enabled=bool(api_cfg.get("enabled", False)),
                bind_host=host,
                port=port,
                tailscale_url="",
                tailscale_detected=tailscale_detected,
                server_running=running,
                restarted=False,
                message=f"remote_api 설정을 저장하지 못했어요: {exc}",
                error_code="remote_enable_config_failed" if not isinstance(exc, ConfigError) else "remote_enable_config_rejected",
            )

        ra = self.cfg.raw.get("remote_api")
        if not isinstance(ra, dict):
            ra = {}
            self.cfg.raw["remote_api"] = ra
        ra["enabled"] = True
        ra["host"] = host
        ra["port"] = port
        if new_token:
            ra["token"] = new_token

        # 5) 서버 즉시 기동 / 이미 떠 있으면 안전 재기동
        prev_api = self.remote_api
        was_running = bool(prev_api is not None and getattr(prev_api, "is_running", False))
        prev_cfg = dict(getattr(prev_api, "cfg", {}) or {}) if prev_api is not None else {}
        restarted = False
        if was_running and prev_api is not None:
            try:
                prev_api.stop()
            except Exception:
                pass
            restarted = True
        try:
            api = self._create_remote_api_server(ra)
            url = api.start()
            self.remote_api = api
            self.last_remote_status = f"리모컨 실행 중 ({url})"
        except Exception as exc:  # noqa: BLE001 - 기동 실패 시 이전 서버 복구 시도
            if was_running and prev_cfg:
                try:
                    fallback = self._create_remote_api_server(prev_cfg)
                    fallback.start()
                    self.remote_api = fallback
                except Exception:
                    self.remote_api = None
            running_now = bool(self.remote_api is not None and getattr(self.remote_api, "is_running", False))
            return self._remote_enable_state_result(
                status="failed",
                enabled=True,
                bind_host=host,
                port=port,
                tailscale_url="",
                tailscale_detected=tailscale_detected,
                server_running=running_now,
                restarted=restarted,
                message=f"폰 리모컨 서버를 켜지 못했어요: {exc}",
                error_code="remote_enable_failed",
            )

        api = self.remote_api
        server_running = bool(api is not None and getattr(api, "is_running", False))
        actual_port = int(getattr(api, "actual_port", port) or port) if api is not None else port
        ts_url = f"http://{host}:{actual_port}" if (tailscale_detected and host != "127.0.0.1") else ""
        if tailscale_detected:
            status = "ok" if server_running else "failed"
            message = ""
        else:
            status = "tailscale_missing" if server_running else "failed"
            message = (
                "PC에 Tailscale이 꺼져 있거나 미설치라 127.0.0.1로만 열렸어요. "
                "Tailscale을 켠 뒤 다시 remote.enable을 보내면 Tailscale 주소(100.x.y.z)로 다시 열려요."
            )
        return self._remote_enable_state_result(
            status=status,
            enabled=True,
            bind_host=host,
            port=actual_port,
            tailscale_url=ts_url,
            tailscale_detected=tailscale_detected,
            server_running=server_running,
            restarted=restarted,
            message=message,
        )

    def start_remote_services(self) -> dict[str, bool]:
        started = {"job_watcher": False, "remote_api": False}
        jobs_cfg = self.cfg.remote_jobs if isinstance(self.cfg.remote_jobs, dict) else {}
        api_cfg = self.cfg.remote_api if isinstance(self.cfg.remote_api, dict) else {}
        sk_cfg = self.cfg.raw.get("skydive") if isinstance(self.cfg.raw, dict) else {}
        shot_dir_raw = (sk_cfg or {}).get("screenshot_dir") if isinstance(sk_cfg, dict) else None
        resolved_shot_dir = self._resolved_screenshot_dir()

        if self.job_watcher is None and (bool(jobs_cfg.get("enabled", False)) or bool(api_cfg.get("enabled", False))):
            from aki_agent.remote_task import RemoteTaskRunner

            loop_cfg = self.cfg.raw.get("agent_loop") if isinstance(self.cfg.raw, dict) else None
            task_runner = RemoteTaskRunner(
                self._brain_factory(self.cfg),
                progress=self.progress,
                max_prompt_chars=int(jobs_cfg.get("max_prompt_chars", 8000) or 8000),
                agent_loop_cfg=loop_cfg,
                base_dir=self.base_dir,
                screenshot_dir=shot_dir_raw,
            )
            self.job_watcher = JobWatcher(
                jobs_cfg,
                base_dir=self.base_dir,
                status_provider=self._remote_status_snapshot,
                say_handler=self._remote_say,
                task_runner=task_runner,
                progress=self.progress,
                screenshot_dir=shot_dir_raw,
                updater_cfg=dict(self.cfg.updater or {}),
                comfy_cfg=dict(self.cfg.comfyui or {}) if isinstance(getattr(self.cfg, "comfyui", None), dict) else None,
                restart_handler=self._remote_update_restart_handler,
                wake_status_provider=self.wake_status_snapshot,
                pilot_status_provider=self.pilot_status_snapshot,
                reminder_status_provider=self.reminder_status_snapshot,
                approval_list_provider=self.list_pending_approvals,
                approval_decider=self.decide_approval,
                pair_card_provider=self.remote_pair_card_mailbox_handler,
                remote_enable_provider=self.remote_enable_mailbox_handler,
            )
        if self.job_watcher is not None and bool(jobs_cfg.get("enabled", False)):
            try:
                started["job_watcher"] = self.job_watcher.start()
            except Exception as exc:
                self.last_remote_status = f"워처 시작 실패: {exc}"

        if self.remote_api is None and bool(api_cfg.get("enabled", False)):
            try:
                self.remote_api = self._create_remote_api_server(api_cfg)
            except Exception as exc:
                self.last_remote_status = f"원격 API 설정 오류: {exc}"
        if self.remote_api is not None and bool(api_cfg.get("enabled", False)):
            try:
                url = self.remote_api.start()
                started["remote_api"] = True
                self.last_remote_status = f"리모컨 실행 중 ({url})"
            except Exception as exc:
                self.last_remote_status = f"리모컨 시작 실패: {exc}"

        if started["job_watcher"] and not started["remote_api"]:
            self.last_remote_status = "원격 작업 워처 실행 중"
        return started

    def stop_remote_services(self) -> None:
        if self.remote_api is not None:
            try:
                self.remote_api.stop()
            except Exception:
                pass
        if self.job_watcher is not None:
            try:
                self.job_watcher.stop()
            except Exception:
                pass

    def startup(self) -> ServerStatus:
        self.last_server_status = self.server.ensure_running()
        st = self.last_server_status
        if not st.running:
            self.last_voice_status = f"기본 목소리(edge_tts)로 동작: {st.message}"
        else:
            self._last_server_retry_ts = self._clock()
            self._voice_fallback_active = False
            self._persist_discovered_install_dir()
            gs = (self.cfg.voice or {}).get("gpt_sovits", {}) or {}
            pth = str(gs.get("sovits_weights_path", "") or "").strip()
            ckpt = str(gs.get("gpt_weights_path", "") or "").strip()
            if pth or ckpt:
                ok, wmsg = self._weights_applier(self.server.base_url, pth, ckpt)
                self.last_voice_status = wmsg if ok else f"가중치 오류: {wmsg}"
            else:
                self.last_voice_status = "GPT-SoVITS 준비됨 (가중치 경로 비어 있음 — 서버 기본 가중치 사용)"
        self.start_remote_services()
        return st

    def _apply_configured_weights(self) -> str:
        gs = (self.cfg.voice or {}).get("gpt_sovits", {}) or {}
        pth = str(gs.get("sovits_weights_path", "") or "").strip()
        ckpt = str(gs.get("gpt_weights_path", "") or "").strip()
        if not (pth or ckpt):
            return "지정된 가중치 경로가 없어 기존 서버 기본 가중치를 유지합니다."
        ok, wmsg = self._weights_applier(self.server.base_url, pth, ckpt)
        self.last_voice_status = wmsg if ok else f"가중치 오류: {wmsg}"
        return wmsg

    def ensure_server_for_speech(self, *, force: bool = False) -> ServerStatus | None:
        """v0.7.2: 첫 음성 호출 시 서버가 꺼져 있으면 auto_start 설정에 따라 지연 기동한다(스로틀)."""
        try:
            if self.server.is_healthy():
                return None
        except Exception:
            pass
        if not bool(getattr(self.server, "auto_start", False)):
            return None
        now = self._clock()
        if not force and (now - self._last_server_retry_ts) < float(self.server_retry_interval_sec):
            return None
        self._last_server_retry_ts = now
        st = self.server.ensure_running()
        self.last_server_status = st
        if st.running:
            self._last_server_retry_ts = self._clock()
            self._voice_fallback_active = False
            self._persist_discovered_install_dir()
            self._apply_configured_weights()
        return st

    def start_server_now(self, override: dict[str, Any] | None = None) -> ServerStatus:
        """설정 창 '서버 실행' 버튼: (저장 전 입력값도 반영해) GPT-SoVITS 서버를 지금 기동한다."""
        srv_cfg = dict((self.cfg.voice or {}).get("gpt_sovits", {}).get("server", {}) or {})
        if override:
            for k, v in override.items():
                if v is not None:
                    srv_cfg[k] = v
        self.server.update_config(srv_cfg)
        self._last_server_retry_ts = self._clock()
        st = self.server.ensure_running()
        self.last_server_status = st
        if st.running:
            self._persist_discovered_install_dir()
            wmsg = self._apply_configured_weights()
            if not str(wmsg or "").startswith("지정된 가중치"):
                self.last_voice_status = wmsg
            self._voice_fallback_active = False
        else:
            self.last_voice_status = f"기본 목소리(edge_tts)로 동작: {st.message}"
        return st

    def _persist_discovered_install_dir(self) -> None:
        """자동 탐지한 GPT-SoVITS 폴더를 config/agent.json에 한 번 저장해 다음 실행부터 바로 쓰게 한다."""
        discovered = str(getattr(self.server, "discovered_install_dir_raw", "") or "").strip()
        gs_now = (self.cfg.voice or {}).get("gpt_sovits", {}) or {}
        srv_now = gs_now.get("server", {}) or {}
        cfg_srv = str(srv_now.get("install_dir", "") or "").strip()
        if not discovered or cfg_srv:
            return
        cfg_path = self.base_dir / "config" / "agent.json"
        if not cfg_path.exists():
            return
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return
            voice = data.setdefault("voice", {})
            if not isinstance(voice, dict):
                return
            gs = voice.setdefault("gpt_sovits", {})
            if not isinstance(gs, dict):
                return
            srv = gs.setdefault("server", {})
            if not isinstance(srv, dict):
                return
            srv["install_dir"] = discovered
            cfg_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            self.cfg = load_config(base_dir=self.base_dir, ensure_dirs=True)
        except Exception:
            pass

    def server_diagnostics(self, settings: TraySettings | None = None) -> dict[str, Any]:
        """설정 창 음성 탭에 보여 줄 GPT-SoVITS 서버 상태·누락 경로 경고를 계산한다."""
        gs = (self.cfg.voice or {}).get("gpt_sovits", {}) or {}
        srv_cfg = dict((gs.get("server", {}) or {}))
        if settings is not None:
            srv_cfg.update(
                {
                    "install_dir": str(settings.server_install_dir or "").strip(),
                    "python_exe": str(settings.server_python_exe or "runtime/python.exe").strip(),
                    "yaml": str(settings.server_yaml or "GPT_SoVITS/configs/tts_infer.yaml").strip(),
                    "auto_start": bool(settings.server_auto_start),
                }
            )
        install_raw = str(srv_cfg.get("install_dir", "") or "").strip()
        install = Path(install_raw).expanduser() if install_raw else None
        discovered = ""
        if install is None or not install.exists():
            discovered = str(getattr(self.server, "discovered_install_dir_raw", "") or "").strip()
            if not discovered:
                discover_fn = getattr(self.server, "discover_install_dir", None)
                if callable(discover_fn):
                    try:
                        found_path = discover_fn()
                        discovered = str(found_path) if found_path else ""
                    except Exception:
                        discovered = ""
            if not discovered:
                try:
                    found = discover_gpt_sovits_dirs()
                except Exception:
                    found = []
                if found:
                    discovered = str(found[0])
        effective = Path(discovered) if discovered else install
        py_raw = str(srv_cfg.get("python_exe", "runtime/python.exe") or "runtime/python.exe").strip()
        py_abs = Path(py_raw).expanduser()
        py_candidates: list[Path] = []
        if py_abs.is_absolute():
            py_candidates.append(py_abs)
        elif effective is not None:
            py_candidates.append(effective / py_raw)
        if effective is not None:
            for rel in ("runtime/python.exe", "python.exe", ".venv/Scripts/python.exe", "venv/Scripts/python.exe", "runtime/python"):
                cand = effective / rel
                if cand not in py_candidates:
                    py_candidates.append(cand)
        py_ok = next((p for p in py_candidates if p.is_file()), None)
        yaml_raw = str(srv_cfg.get("yaml", "GPT_SoVITS/configs/tts_infer.yaml") or "GPT_SoVITS/configs/tts_infer.yaml").strip()
        yaml_path = (effective / yaml_raw) if (effective is not None and not Path(yaml_raw).is_absolute()) else Path(yaml_raw)
        try:
            healthy = bool(self.server.is_healthy())
        except Exception:
            healthy = False
        auto_start = bool(srv_cfg.get("auto_start", True))
        pth = str(gs.get("sovits_weights_path", "") or "").strip()
        ckpt = str(gs.get("gpt_weights_path", "") or "").strip()
        if settings is not None:
            # v0.7.3: None은 '이 호출에서 가중치 경로를 지정하지 않음' → config 값 유지.
            #        ""는 '명시적으로 비어 있음' → 빈 경로 경고를 낸다.
            if settings.sovits_weights_path is not None:
                pth = str(settings.sovits_weights_path).strip()
            if settings.gpt_weights_path is not None:
                ckpt = str(settings.gpt_weights_path).strip()
        warnings: list[str] = []
        if not healthy:
            if not auto_start:
                warnings.append("자동 기동(auto_start)이 꺼져 있습니다. 서버를 쓰려면 '시작 시 GPT-SoVITS API 서버 자동 기동'을 켜세요.")
            if effective is None:
                warnings.append("GPT-SoVITS 폴더(install_dir)가 비어 있습니다. '폴더 자동 찾기' 또는 '찾아보기'로 api_v2.py가 있는 폴더를 지정하세요.")
            elif not effective.exists():
                warnings.append(f"설정된 GPT-SoVITS 폴더가 없습니다: {effective}")
            elif not (effective / "api_v2.py").is_file():
                warnings.append(f"선택한 폴더에 api_v2.py가 없습니다: {effective}")
            if effective is not None and effective.exists() and py_ok is None:
                warnings.append(f"GPT-SoVITS Python 실행 파일을 찾을 수 없습니다(설정: {py_raw} / 후보: runtime/python.exe, python.exe).")
            if effective is not None and effective.exists() and not yaml_path.is_file():
                warnings.append(f"tts_infer.yaml을 찾을 수 없습니다: {yaml_path}")
        if not pth and not ckpt:
            warnings.append("학습 가중치(.pth/.ckpt) 경로가 비어 있어 서버 기본 가중치로 말합니다. 학습된 v3 목소리를 쓰려면 .pth와 .ckpt를 지정하세요.")
        for label, path_str in (("SoVITS (.pth)", pth), ("GPT (.ckpt)", ckpt)):
            if path_str and not Path(path_str).expanduser().is_file():
                warnings.append(f"{label} 파일이 없습니다: {path_str}")
        lines = [
            f"GPT-SoVITS 서버 상태: {'연결됨' if healthy else '꺼짐'} ({self.server.base_url})",
            f"설치 폴더: {install_raw or '(비어 있음)'}" + (f" → 자동 발견: {discovered}" if (discovered and not install_raw) else ""),
            f"Python 실행 파일: {py_ok if py_ok is not None else (effective / py_raw if effective is not None else py_raw)}",
            f"tts_infer.yaml: {yaml_path} ({'있음' if yaml_path.is_file() else '없음'})",
            f"자동 기동(auto_start): {'켜짐' if auto_start else '꺼짐'}",
        ]
        return {
            "healthy": healthy,
            "install_dir": install_raw,
            "discovered": discovered,
            "effective_dir": str(effective) if effective is not None else "",
            "python_exe": str(py_ok) if py_ok is not None else "",
            "lines": lines,
            "warnings": warnings,
            "text": "\n".join(lines + [f"⚠ {w}" for w in warnings]),
        }

    def _record_voice_result(self, res: Any) -> tuple[str, str]:
        """보이스 합성 결과의 표시 문구와 (상태 전환 시 1회만) 폴백 안내를 계산한다."""
        reason = summarize_fallback_reason_ko(res.detail, res.adapter_name, res.used_fallback)
        notice = ""
        if res.used_fallback:
            if not self._voice_fallback_active:
                self._voice_fallback_active = True
                notice = format_voice_fallback_notice_ko(reason, res.adapter_name)
        else:
            self._voice_fallback_active = False
        self.last_voice_notice = notice
        self.last_voice_status = reason if not res.used_fallback else f"폴백({res.adapter_name}): {reason}"
        return reason, notice

    def check_update_detailed(self) -> tuple[UpdateInfo | None, str]:
        """수동·자동 업데이트 확인: (UpdateInfo | None, 상태 안내 메시지)를 반환한다."""
        upd_cfg = self.cfg.updater or {}
        if not bool(upd_cfg.get("enabled", False)) or not str(upd_cfg.get("manifest_url", "")).strip():
            msg = "업데이트 채널이 꺼져 있거나 manifest_url이 비어 있습니다. 설정 창에서 입력해 주세요."
            self.last_update_status = msg
            return None, msg
        upd = self._update_checker(upd_cfg, self.app_version)
        if upd and upd.has_update:
            msg = f"새 버전 {upd.latest_version} 사용 가능 (현재 v{self.app_version})"
            self.last_update_status = msg
            return upd, msg
        msg = f"현재 최신 버전(v{self.app_version})입니다."
        self.last_update_status = msg
        return upd, msg

    def check_update_safe(self) -> UpdateInfo | None:
        try:
            upd, _ = self.check_update_detailed()
            return upd
        except Exception as exc:
            self.last_update_status = f"업데이트 확인 실패: {exc}"
            return None

    def perform_update_now(self, upd: UpdateInfo, is_frozen_exe: bool | None = None) -> dict[str, Any]:
        return self._update_performer(
            upd,
            self.base_dir,
            is_frozen_exe=is_frozen_exe,
            timeout_sec=float((self.cfg.updater or {}).get("timeout_sec", 60.0)),
            backup_dir_name=str((self.cfg.updater or {}).get("backup_dir", ".backup_prev")),
            progress=self.progress,
        )

    def reload_config(self) -> AgentConfig:
        self.cfg = load_config(base_dir=self.base_dir, ensure_dirs=True)
        gs_srv = (self.cfg.voice.get("gpt_sovits", {}) or {}).get("server", {}) or {}
        update_fn = getattr(self.server, "update_config", None)
        if callable(update_fn):
            update_fn(gs_srv)
        return self.cfg

    def apply_settings_weights(self, settings: TraySettings) -> tuple[bool, str]:
        if not self.server.is_healthy():
            return False, "서버가 꺼져 있어 설정 파일만 저장했습니다. 다음 기동 시 적용됩니다."
        ok, msg = self._weights_applier(
            self.server.base_url,
            settings.sovits_weights_path,
            settings.gpt_weights_path,
        )
        self.last_voice_status = msg if ok else f"가중치 오류: {msg}"
        return ok, msg

    def model_badges(self) -> dict[str, str]:
        return format_model_badges(self.cfg, self.last_voice_status)

    # --- v1.3.0: Ollama 모델 원클릭 전환(7b ↔ 14b 등) ---

    def current_ollama_model(self) -> str:
        """현재 설정의 Ollama 모델명."""
        brain = self.cfg.brain if isinstance(self.cfg.brain, dict) else {}
        return str(brain.get("ollama_model", "qwen2.5:7b") or "qwen2.5:7b")

    def list_ollama_models(self, *, timeout_s: float = 1.5) -> tuple[list[OllamaModelInfo], str]:
        """로컬 Ollama(API → `ollama list` 폴백)에 설치된 모델 목록과 상태 메시지."""
        brain = self.cfg.brain if isinstance(self.cfg.brain, dict) else {}
        host = str(brain.get("ollama_host", "http://127.0.0.1:11434") or "http://127.0.0.1:11434")
        try:
            return list_ollama_models(host, timeout_s=timeout_s)
        except Exception as exc:  # noqa: BLE001 - 목록 조회 실패로 UI가 죽지 않는다
            return [], f"Ollama 모델 목록을 읽지 못했어요: {exc}"

    def switch_ollama_model(self, model_name: str) -> tuple[bool, str]:
        """config/agent.json의 brain.ollama_model만 교체·저장하고 즉시 반영한다(다른 설정 보존)."""
        try:
            save_ollama_model(self.base_dir, model_name)
        except (ValueError, ConfigError, OSError) as exc:
            return False, f"Ollama 모델 전환 실패: {exc}"
        self.reload_config()
        current = self.current_ollama_model()
        msg = f"Ollama 모델을 '{current}'(으)로 바꿨어요. 다음 대화부터 바로 적용됩니다."
        if needs_vram_warning(current):
            msg += "\n" + vram_warning_ko(current)
        return True, msg

    def tooltip_text(self) -> str:
        base = f"aki-agent v{self.app_version}\n{format_status_summary(self.cfg, self.last_voice_status)}"
        # v0.8.0: 실제 측정 기반 작업 진행률(작업 중일 때만 표시, 유휴면 없음)
        try:
            snap = self.progress.snapshot()
            line = snap.tooltip_line() if (snap.enabled and snap.state == STATE_BUSY) else ""
            if line:
                base += f"\n⏳ {line}"
        except Exception:
            pass
        if self.last_wake_status:
            base += f"\n음성 호출: {self.last_wake_status}"
        try:
            info = self.wake_input_device_info()
            dev_name = str(info.get("effective") or "").strip()
            if info.get("fell_back") and info.get("requested"):
                base += f"\n입력 장치: '{info['requested']}' 없음 → 시스템 기본 '{dev_name}' 사용"
            elif dev_name:
                base += f"\n입력 장치: {dev_name}"
            if info.get("warning"):
                base += f"\n⚠ {info['warning']}"
            elif info.get("mic_warning"):
                # v1.12.1: Voicemod·VB-Cable 등 가상 마이크 경고 1줄
                base += f"\n⚠ {info['mic_warning']}"
        except Exception:
            pass
        return base

    def pop_update_last_error(self) -> str:
        """v0.8.0: 지난 자동 업데이트 핸드오버 실패 메시지가 있으면 읽고 지운다(한 번만 알림)."""
        path = self.base_dir / ".update_last_error.json"
        try:
            if not path.is_file():
                return ""
            data = json.loads(path.read_text(encoding="utf-8"))
            path.unlink(missing_ok=True)
            if isinstance(data, dict):
                return str(data.get("message", "") or "").strip()
        except Exception:
            return ""
        return ""

    def stop_audio(self) -> bool:
        """현재 재생 중인 합성 음성을 즉시 중지한다."""
        stopped = self.playback.stop()
        if stopped:
            self.last_voice_status = "재생 중지됨"
        return stopped

    def replay_last_audio(self) -> tuple[bool, str]:
        """가장 최근 합성된 음성을 다시 재생한다."""
        path = self.last_audio_path
        if path is None or not Path(path).exists():
            return False, "다시 들을 최근 음성 파일이 아직 없어요."
        ok = self.playback.play(Path(path), blocking=True)
        if ok:
            return True, f"다시듣기 완료 ({Path(path).name})"
        return False, "음성 재생이 중지되었거나 로컬 플레이어를 실행할 수 없어요."

    def send_chat(self, text: str, speak: bool | None = None) -> tuple[str, str]:
        brain = self._brain_factory(self.cfg)
        # v1.16.0: PC 호출어 대화도 origin을 남겨 승인 후 같은 결과 회신을 받는다.
        origin = {"channel": "pc_chat", "user_text": text, "want_speak": bool(speak) if speak is not None else True}
        try:
            try:
                reply = brain.chat(text, origin=origin)
            except TypeError:
                reply = brain.chat(text)
        except BrainError as exc:
            return f"[안내] {exc}", "응답 실패"
        except Exception as exc:
            return f"[안내] 대화 처리 중 예기치 않은 오류가 발생했어요: {exc}", "응답 실패"

        meta_parts: list[str] = [f"{reply.provider}:{reply.model}" if reply.model else reply.provider]
        use_speak = (
            bool(self.cfg.voice.get("enabled", True))
            if speak is None
            else (speak and bool(self.cfg.voice.get("enabled", True)))
        )
        if use_speak:
            try:
                voice = self._voice_factory(self.cfg)
                res = voice.speak(reply.text, play=True)
                if res.output_path and Path(res.output_path).exists():
                    self.last_audio_path = Path(res.output_path)
                reason, notice = self._record_voice_result(res)
                meta_parts.append(f"{res.adapter_name} · {reason} (재생={res.played})")
            except Exception as exc:
                self.last_voice_status = f"음성 오류: {exc}"
                meta_parts.append(f"음성 오류: {exc}")
        return reply.text, " | ".join(meta_parts)

    def test_voice(self, sample_text: str = "안녕하세요, 아키예요. 목소리 테스트 중이에요.") -> str:
        if not bool(self.cfg.voice.get("enabled", True)):
            return "설정에 따라 목소리 출력이 꺼져 있어요."
        self.ensure_server_for_speech()
        voice = self._voice_factory(self.cfg)
        res = voice.speak(sample_text, play=True)
        if res.output_path and Path(res.output_path).exists():
            self.last_audio_path = Path(res.output_path)
        reason, notice = self._record_voice_result(res)
        extra = f" / {notice}" if notice else ""
        return f"완료: {res.adapter_name} / {reason} / fallback={res.used_fallback} / 재생={res.played}{extra}"

    # --- v0.7.0 '아키야' 호출어·팝업 ---

    @property
    def wake_config(self) -> WakeWordConfig:
        """현재 설정의 `wake_word` 섹션(없으면 안전한 기본값)."""
        return wake_config_from_agent(self.cfg)

    def wake_input_device_info(self, devices: list[AudioInputDevice] | None = None) -> dict[str, Any]:
        """현재 설정·실행 중 리스너 기준 입력 장치 요약(표시 이름·폴백·되돌림 장치 경고)."""
        wcfg = self.wake_config
        requested = str(wcfg.input_device or "").strip()
        devs = list(devices) if devices is not None else list_audio_input_devices()
        effective, fell_back = resolve_input_device_name(requested, devs)
        listener = self.wake_listener
        active = str(getattr(listener, "active_device_name", "") or "").strip() if listener is not None else ""
        name = active or effective or requested
        return {
            "requested": requested,
            "effective": name,
            "fell_back": bool(fell_back and devs and not active),
            "warning": loopback_device_warning(name),
            # v1.12.1: Voicemod·VB-Cable 등 가상 마이크 감지 — 리스너는 바꾸지 않고 경고만
            "is_virtual_mic": bool(is_virtual_mic_name(name)),
            "mic_warning": virtual_mic_warning(name),
        }

    def speak_for_wake(self, text: str) -> str:
        """호출 응답 멘트·대화 응답을 현재 TTS(GPT-SoVITS v3 우선, 폴백 edge_tts)로 재생한다(블로킹)."""
        spoken = str(text or "").strip()
        self.last_voice_notice = ""
        if not spoken:
            return ""
        if not bool(self.cfg.voice.get("enabled", True)):
            self.last_wake_status = "음성 출력 꺼짐(텍스트만 표시)"
            self.last_voice_status = "음성 출력 꺼짐"
            return ""
        voice = self._voice_factory(self.cfg)
        self.ensure_server_for_speech()
        res = voice.speak(spoken, play=True)
        if res.output_path and Path(res.output_path).exists():
            self.last_audio_path = Path(res.output_path)
        reason, notice = self._record_voice_result(res)
        if notice:
            self.last_wake_status = notice
        return reason

    def wake_chat_text(self, text: str) -> str:
        """팝업 대화용: Brain 응답 텍스트만 반환한다(음성은 에코 방지 pause/resume과 함께 WakeConversation이 재생)."""
        reply, _note = self.send_chat(text, speak=False)
        return reply

    def create_wake_listener(
        self,
        on_result: Callable[[str, str | None], None],
        on_error: Callable[[str], None] | None = None,
        *,
        audio_factory: Callable[[], Any] | None = None,
        stt_backend: Any = None,
        stt_status: str = "",
        on_restart: Callable[[int, float, str], None] | None = None,
        event_logger: Any | None = None,
        voice_verifier: Any | None = None,
    ) -> tuple[WakeWordListener | None, str]:
        """현재 설정으로 백그라운드 호출어 리스너를 만든다(시작은 호출한 쪽에서 start()).

        호출어가 꺼져 있거나 STT 엔진이 없으면 크래시 없이 (None, 안내문)을 반환한다.
        v1.4.0: 워치독(on_restart) · 회전 이벤트 로거(logs/wake_word.log) · Voice ID 검증기를 연결한다.
        """
        wcfg = self.wake_config
        if not wcfg.enabled:
            self.wake_listener = None
            self.last_wake_status = "음성 호출 꺼짐"
            return None, "음성 호출이 설정에서 꺼져 있습니다 (wake_word.enabled=false)."
        if stt_backend is None:
            stt_backend, stt_status = build_stt_backend(wcfg)
        if stt_backend is None:
            self.wake_listener = None
            self.last_wake_status = stt_status or "[WARN] 마이크 호출(STT): 사용 가능한 STT 엔진이 없습니다."
            return None, self.last_wake_status
        if event_logger is None:
            event_logger = self.wake_event_logger()
        if voice_verifier is None:
            voice_verifier = self.voice_id_verifier()
        listener = WakeWordListener(
            wcfg,
            on_result=on_result,
            stt_backend=stt_backend,
            audio_factory=audio_factory,
            on_error=on_error,
            stt_status=stt_status,
            on_restart=on_restart,
            event_logger=event_logger,
            voice_verifier=voice_verifier,
        )
        self.wake_listener = listener
        device_note = wcfg.input_device or "시스템 기본"
        self.last_wake_status = stt_status or f"호출어 리스너 준비됨 (STT={listener.stt_backend_name}, 입력={device_note})"
        return listener, self.last_wake_status

    def stop_wake_listener(self) -> None:
        listener = self.wake_listener
        self.wake_listener = None
        if listener is not None:
            try:
                listener.stop()
            except Exception:
                pass
        # v1.4.0: 리스너를 완전히 멈출 때는 logs/wake_word.log 파일 핸들도 닫는다
        # (Windows에서 파일이 열린 채 남으면 임시 폴더·파일 교체가 막힌다).
        self.close_wake_event_logger()

    def set_wake_word_enabled(self, enabled: bool) -> Path:
        """트레이 메뉴 토글: wake_word.enabled만 저장하고 설정을 다시 불러온다."""
        path = save_wake_word_enabled(self.base_dir, enabled)
        self.reload_config()
        self.last_wake_status = "음성 호출 켜짐" if enabled else "음성 호출 꺼짐"
        return path

    # --- v1.19.6: 마이크 수음 중지(음소거) ----------------------------------
    def wake_mic_state(self) -> dict[str, Any]:
        """HUD·트레이·폰 리모컨이 같이 보는 마이크 수음 상태(읽기 전용)."""
        wcfg = self.wake_config
        listener = self.wake_listener
        running = bool(getattr(listener, "is_running", False))
        muted = bool(self.wake_muted)
        enabled = bool(wcfg.enabled)
        if muted:
            state, label = "muted", "수음 중지"
        elif not enabled:
            state, label = "disabled", "음성 호출 꺼짐"
        elif running:
            state, label = "listening", "듣는 중"
        else:
            state, label = "stopped", "멈춤"
        return {
            "muted": muted,
            "enabled": enabled,
            "listening": running,
            "state": state,
            "label": label,
            "device": str(getattr(listener, "active_device_name", "") or wcfg.input_device or "시스템 기본"),
            "mention_guard": bool(getattr(wcfg, "mention_guard", True)),
            "short_phrase_alone": bool(getattr(wcfg, "short_phrase_alone", True)),
        }

    def set_wake_muted(self, muted: bool) -> dict[str, Any]:
        """마이크 수음을 끔다 켰다(HUD 버튼·트레이 메뉴·폰 리모컨 공통 진입점).

        플래그를 바꾼 뒤 트레이 메인에 설치된 applier(`wake_mute_applier`)를 불러
        실제 리스너(마이크 스트림·호출어 감지)를 멈추거나 다시 시작한다.
        CLI처럼 applier가 없는 환경에서는 플래그만 바뀌고 상태로 응답한다.
        """
        target = bool(muted)
        self.wake_muted = target
        self.last_wake_status = (
            "마이크 수음 중지 — 호출어 감지도 꺼져 있어요" if target else "마이크 수음 재개 — 호출어 대기 중"
        )
        apply_fn = self.wake_mute_applier
        if callable(apply_fn):
            try:
                apply_fn()
            except Exception as exc:  # noqa: BLE001 - 버튼 하나가 트레이를 깨면 안 된다
                logger.warning("[호출어] 마이크 수음 전환 실패: %s", exc)
                self.last_wake_status = f"마이크 수음 전환 실패: {exc}"
                return {
                    "ok": False,
                    "muted": bool(self.wake_muted),
                    "message": self.last_wake_status,
                    **{k: v for k, v in self.wake_mic_state().items() if k != "muted"},
                }
        st = self.wake_mic_state()
        notice = "🔇 마이크 수음을 멈줤어요 — 호출어도 듣지 않습니다." if target else "🎙 마이크 수음을 다시 켰어요 — '아키야'에 응답합니다."
        return {**st, "ok": True, "message": notice}

    # --- v1.11.0: 시계 위 투명 미니 위젯·최상단 오버레이 설정 --------------------

    def hud_settings(self) -> dict[str, Any]:
        """v1.11.0: `config.hud` 설정(기본값 병합)을 dict로 돌려준다."""
        return load_hud_config(self.cfg.raw).to_dict()

    def update_hud_settings(self, **changes: Any) -> dict[str, Any]:
        """v1.11.0: `config/agent.json`의 `hud` 섹션만 안전하게 저장하고 런타임 cfg에도 반영한다."""
        changed = update_hud_config(base_dir=self.base_dir, **changes)
        hud = self.cfg.raw.get("hud")
        if not isinstance(hud, dict):
            hud = {}
            self.cfg.raw["hud"] = hud
        hud.update(changed)
        return self.hud_settings()

    # --- v1.13.0: 나전칠기 HUD · 전신 로비 · 디코 대리 모드 --------------------------

    def discord_proxy_engine(self) -> Any:
        """v1.13.0: 디코 대리 모드 엔진(지연 생성). 오디오 장치 probe는 캐시된 장치 목록을 바탕으로 한다."""
        from aki_agent.discord_proxy import DiscordProxyConfig, DiscordProxyEngine, probe_vb_cable_devices

        engine = self._discord_proxy_engine
        if engine is None:
            pcfg = DiscordProxyConfig.from_agent(self.cfg)
            holder: dict[str, Any] = {}

            def _probe() -> dict[str, Any]:
                cur = holder.get("engine")
                cfg_now = cur.config if cur is not None else pcfg
                return probe_vb_cable_devices(
                    prefer_listen=cfg_now.listen_device,
                    prefer_speak=cfg_now.speak_device,
                    devices=self._discord_devices_cache,
                )

            engine = DiscordProxyEngine(pcfg, device_probe=_probe)
            holder["engine"] = engine
            self._discord_proxy_engine = engine
        return engine

    def refresh_discord_devices(self) -> dict[str, Any]:
        """v1.13.0: 디코 대리 모드 입력·출력 오디오 장치 목록을 새로 읽어 캐시한다(QtMultimedia)."""
        from aki_agent.discord_proxy import list_discord_audio_devices

        try:
            devs = list_discord_audio_devices()
        except Exception as exc:  # noqa: BLE001
            devs = {"inputs": [], "outputs": [], "error": str(exc)}
        self._discord_devices_cache = (
            devs if isinstance(devs, dict) else {"inputs": [], "outputs": [], "error": ""}
        )
        return dict(self._discord_devices_cache)

    def discord_proxy_devices(self) -> dict[str, Any]:
        if not self._discord_devices_cache.get("inputs") and not self._discord_devices_cache.get("outputs"):
            return self.refresh_discord_devices()
        return dict(self._discord_devices_cache)

    def update_discord_proxy_settings(self, **changes: Any) -> dict[str, Any]:
        """v1.13.0: `config/agent.json`의 `discord_proxy` 섹션만 저장하고 엔진 설정을 갱신한다."""
        from aki_agent.config import update_discord_proxy_config
        from aki_agent.discord_proxy import DiscordProxyConfig

        changed = update_discord_proxy_config(base_dir=self.base_dir, **changes)
        dp = self.cfg.raw.get("discord_proxy")
        if not isinstance(dp, dict):
            dp = {}
            self.cfg.raw["discord_proxy"] = dp
        dp.update(changed)
        engine = self.discord_proxy_engine()
        engine.update_config(**DiscordProxyConfig.from_agent(self.cfg).to_dict())
        return dict(changed)

    def set_discord_proxy_enabled(self, enabled: bool) -> dict[str, Any]:
        """v1.13.0: 디코 대리 모드 ON/OFF를 저장하고 엔진 상태를 갱신한다(기본 OFF)."""
        self.update_discord_proxy_settings(enabled=bool(enabled))
        engine = self.discord_proxy_engine()
        status = engine.set_enabled(bool(enabled))
        self.last_discord_proxy_status = dict(status)
        return dict(status)

    def discord_proxy_status(self) -> dict[str, Any]:
        try:
            return dict(self.discord_proxy_engine().status())
        except Exception as exc:  # noqa: BLE001 - HUD 표시가 트레이를 깨면 안 된다
            return {"enabled": False, "state": "off", "state_label": "꺼짐", "hint": f"디코 대리 모드 오류: {exc}"}

    def browser_status_snapshot_cached(self, ttl_sec: float = 20.0) -> dict[str, Any]:
        """v1.13.0: HUD 1.5초 갱신용 브라우저 상태 캐시(Obscura 버전 탐지 재실행 방지)."""
        now = time.monotonic()
        cache = self._browser_status_cache
        if cache.get("val") and (now - float(cache.get("ts", 0.0))) < float(ttl_sec):
            return dict(cache["val"])
        val = self.browser_status_snapshot()
        self._browser_status_cache = {"ts": now, "val": dict(val)}
        return dict(val)

    def set_persona_tone(self, tone: str) -> dict[str, Any]:
        """v1.13.0: 대화 분위기 프리셋(default / friendly / night)을 저장하고 즉시 반영한다."""
        from aki_agent.config import update_persona_tone

        clean = update_persona_tone(base_dir=self.base_dir, tone=tone)
        self.cfg.raw["persona_tone"] = clean
        labels = {"default": "기본 비서", "friendly": "친근(반말·장난)", "night": "야간(잔잔)"}
        return {"ok": True, "tone": clean, "message": f"대화 분위기를 '{labels.get(clean, clean)}'(으)로 바꿨어요."}

    def voice_output_volume(self) -> float:
        """v1.19.2: 현재 아키 목소리 음량(voice.output_volume, 0.0~1.5)."""
        from aki_agent.voice import resolve_output_volume

        return resolve_output_volume(self.cfg.voice)

    def set_voice_output_volume(self, value: Any) -> dict[str, Any]:
        """v1.19.2: 아키 목소리 음량을 저장하고 실행 중 보이스 엔진에 즉시 반영한다(재시작 불필요).

        `config/agent.json`의 voice.output_volume만 원자 저장하며 다른 설정은 그대로 보존한다.
        범위 밖 숫자는 0.0~1.5로 클램프, 잘못된 타입은 ok=False로 돌려준다.
        """
        from aki_agent.config import update_voice_output_volume
        from aki_agent.voice import coerce_output_volume, output_volume_percent

        try:
            vol = coerce_output_volume(value)
        except ValueError as exc:
            return {"ok": False, "output_volume": self.voice_output_volume(), "error": str(exc), "message": str(exc)}
        try:
            saved = update_voice_output_volume(base_dir=self.base_dir, value=vol)
        except Exception as exc:  # noqa: BLE001 - 저장 실패를 HUD/리모컨이 안내할 수 있게 돌려준다
            return {"ok": False, "output_volume": self.voice_output_volume(), "error": str(exc), "message": f"아키 목소리 크기 저장 실패: {exc}"}
        voice_cfg = self.cfg.raw.get("voice")
        if not isinstance(voice_cfg, dict):
            voice_cfg = {}
            self.cfg.raw["voice"] = voice_cfg
        voice_cfg["output_volume"] = saved
        # 실행 중 엔진이 있으면 즉시 반영 — 새로 만드는 엔진도 같은 cfg.voice를 공유하므로 다음 말부터 적용된다.
        engine = self._last_voice_engine
        if engine is not None:
            try:
                engine.set_output_volume(saved)
            except Exception:  # noqa: BLE001
                pass
        pct = output_volume_percent(saved)
        return {
            "ok": True,
            "output_volume": saved,
            "percent": pct,
            "message": f"아키 목소리 크기를 {pct}%로 바꿨어요.",
        }

    def set_concise_mode(self, enabled: bool) -> dict[str, Any]:
        """v1.13.0: 간결 답변 모드(brain.concise_mode)를 저장·반영한다."""
        from aki_agent.config import update_agent_preferences

        update_agent_preferences(base_dir=self.base_dir, concise_mode=bool(enabled))
        brain_cfg = self.cfg.raw.get("brain")
        if not isinstance(brain_cfg, dict):
            brain_cfg = {}
            self.cfg.raw["brain"] = brain_cfg
        brain_cfg["concise_mode"] = bool(enabled)
        return {
            "ok": True,
            "concise_mode": bool(enabled),
            "message": f"간결 답변 모드 {'ON' if enabled else 'OFF'}",
        }

    def set_browser_backend(self, backend: str) -> dict[str, Any]:
        """v1.13.0: 브라우저 백엔드(tools.browser_backend)를 저장하고 컨트롤러를 재생성한다."""
        from aki_agent.config import update_agent_preferences

        changes = update_agent_preferences(base_dir=self.base_dir, browser_backend=backend)
        tools = self.cfg.raw.get("tools")
        if not isinstance(tools, dict):
            tools = {}
            self.cfg.raw["tools"] = tools
        tools["browser_backend"] = changes["browser_backend"]
        try:
            self.close_browser_controller()
        except Exception:  # noqa: BLE001
            pass
        self._browser_controller = None
        self._browser_controller_ready = False
        self._browser_status_cache = {"ts": 0.0, "val": {}}
        return {
            "ok": True,
            "backend": changes["browser_backend"],
            "message": f"브라우저 백엔드를 '{changes['browser_backend']}'(으)로 바꿨어요.",
        }

    def set_wake_input_device(self, device_name: str) -> dict[str, Any]:
        """v1.13.0: 설정 창과 같은 경로로 `wake_word.input_device`만 저장한다."""
        st = load_tray_settings(self.cfg)
        st.wake_word_input_device = str(device_name or "").strip()
        save_tray_settings(self.base_dir, st)
        self.reload_config()
        label = st.wake_word_input_device or "시스템 기본"
        return {
            "ok": True,
            "device": st.wake_word_input_device,
            "message": f"마이크 입력 장치를 '{label}'(으)로 저장했어요.",
        }

    def recent_activity_logs(self, limit: int = 12) -> list[str]:
        """v1.13.0: HUD 로그 탭용 최근 호출어 로그 꼬리(원본 오디오 없음).

        WakeEventLogger 핸들을 새로 열지 않고 파일을 읽기 전용으로만 읽는다 — Windows에서 열린 파일 핸들이
        남으면 임시 폴더 정리·파일 교체가 막히기 때문이다.
        """
        lines: list[str] = []
        try:
            log_path = default_wake_log_path(self.base_dir)
            if log_path.is_file():
                text = log_path.read_text(encoding="utf-8", errors="replace")
                lines = [ln.strip() for ln in text[-4000:].splitlines() if ln.strip()][-int(limit):]
        except Exception:  # noqa: BLE001
            lines = []
        outcome = self.last_approval_outcome
        if isinstance(outcome, dict):
            msg = str(outcome.get("result_text") or outcome.get("error") or "").strip()
            if msg:
                lines.append(f"[승인] {msg[:140]}")
        return lines[-int(limit):]

    # --- v1.4.0: 호출어 이벤트 로거 · Voice ID · 원격 wake.status · HUD 스냅샷 ---

    def wake_event_logger(self) -> WakeEventLogger:
        """`logs/wake_word.log` 회전 로거(지연 생성). 원본 오디오는 기록하지 않는다."""
        if self._wake_event_logger is None:
            self._wake_event_logger = WakeEventLogger(default_wake_log_path(self.base_dir))
        return self._wake_event_logger

    def close_wake_event_logger(self) -> None:
        lg = self._wake_event_logger
        self._wake_event_logger = None
        if lg is not None:
            try:
                lg.close()
            except Exception:
                pass

    def voice_id_config(self) -> VoiceIdConfig:
        return VoiceIdConfig.from_agent(self.cfg)

    def voice_id_status(self) -> dict[str, Any]:
        """Voice ID 설정·프로필 등록 상태 요약(HUD·wake.status·설정 UI 공용)."""
        vcfg = self.voice_id_config()
        prof_path = vcfg.resolve_profile_path(self.base_dir)
        info = profile_info(prof_path)
        return {
            "enabled": bool(vcfg.enabled),
            "threshold": float(vcfg.threshold),
            "profile_registered": bool(info.get("exists")),
            "profile_path": str(prof_path),
            "sentences": int(info.get("sentences", 0) or 0),
            "created_at": str(info.get("created_at", "") or ""),
            "min_duration_sec": float(vcfg.min_duration_sec),
        }

    def voice_id_verifier(self) -> VoiceIdVerifier | None:
        """현재 설정의 Voice ID 검증기. 꺼져 있으면 None(기존 호출어 동작에 영향 없음)."""
        try:
            verifier, _info = build_verifier_from_config(self.cfg.voice_id, self.base_dir)
        except Exception:
            return None
        return verifier

    def register_voice_id(self, samples_list: list[list[int]], *, sample_rate: int = SAMPLE_RATE) -> tuple[bool, str]:
        """3문장 녹음(int16 샘플 목록)으로 Voice ID 프로필을 만들어 저장한다."""
        vcfg = self.voice_id_config()
        prof_path = vcfg.resolve_profile_path(self.base_dir)
        if len(samples_list) < 3 or any(not s for s in samples_list[:3]):
            return False, "3문장을 모두 녹음해야 등록할 수 있어요."
        floats = [pcm16_to_float_samples(s) for s in samples_list[:3]]
        try:
            existing = load_profile(prof_path)
            _profile, summary = register_profile(
                floats, profile_path=prof_path, sample_rate=sample_rate, existing=existing
            )
        except Exception as exc:  # noqa: BLE001 - UI 안내용
            return False, f"Voice ID 등록 실패: {exc}"
        msg = (
            f"내 목소리 프로필을 저장했어요. 문장 {summary['sentences']}개 · {summary['dim']}차원 · "
            f"문장 일관성 평균 {summary['self_similarity_avg']:.2f}(최소 {summary['self_similarity_min']:.2f})\n"
            f"경로: {prof_path}\n"
            "이제 설정에서 '내 목소리 인증(Voice ID) 사용'을 켜고 저장하면 다음 대화부터 내 목소리만 통과해요."
        )
        return True, msg

    def delete_voice_id_profile(self) -> tuple[bool, str]:
        vcfg = self.voice_id_config()
        prof_path = vcfg.resolve_profile_path(self.base_dir)
        removed = delete_profile(prof_path)
        if removed:
            return True, f"Voice ID 프로필을 지웠어요: {prof_path}"
        return False, f"지울 Voice ID 프로필이 없어요: {prof_path}"

    def wake_status_snapshot(self) -> dict[str, Any]:
        """원격 우체통 `wake.status`용 읽기 전용 스냅샷(리스너 상태·장치·재시작 횟수·최근 에러 요약)."""
        listener = self.wake_listener
        diag: dict[str, Any] = {}
        diag_fn = getattr(listener, "diagnostics", None)
        if callable(diag_fn):
            try:
                diag = diag_fn() or {}
            except Exception:
                diag = {}
        wcfg = self.wake_config
        vstat = self.voice_id_status()
        running = bool(diag.get("running"))
        state = str(diag.get("state") or ("running" if running else "stopped"))
        muted = bool(self.wake_muted)
        if muted:
            # 마이크 수음 중지 상태에서는 리스너가 멈춰 있으므로 상태를 muted로 올린다.
            running = False
            state = "muted"
        device = str(diag.get("active_device") or "").strip()
        requested = str(diag.get("requested_device") or wcfg.input_device or "").strip()
        last_error = str(diag.get("last_error") or "").strip()[:200]
        # v1.12.1: 가상 마이크(Voicemod 등)가 잡혀 있으면 wake.status에 경고 필드를 싣는다.
        mic_name = device or requested
        is_virtual = bool(is_virtual_mic_name(mic_name))
        mic_warn = virtual_mic_warning(mic_name)
        return {
            "enabled": bool(wcfg.enabled),
            "listener_running": running,
            "paused": bool(diag.get("paused")),
            "muted": muted,
            "state": state,
            "device": device or requested or "시스템 기본",
            "requested_device": requested,
            "is_virtual_mic": is_virtual,
            "mic_warning": mic_warn,
            "stt": str(diag.get("stt") or ""),
            "watchdog_enabled": bool(diag.get("watchdog_enabled", wcfg.watchdog_enabled)),
            "restart_count": int(diag.get("restart_count", 0) or 0),
            "last_restart_reason": str(diag.get("last_restart_reason") or "")[:160],
            "recent_restarts": list(getattr(listener, "restart_history", []) or [])[-5:],
            "last_error": last_error,
            "phrase_hits": int(diag.get("phrase_hits", 0) or 0),
            "mention_ignored": int(diag.get("mention_ignored", 0) or 0),
            "mention_guard": bool(diag.get("mention_guard", getattr(wcfg, "mention_guard", True))),
            "short_phrase_alone": bool(
                diag.get("short_phrase_alone", getattr(wcfg, "short_phrase_alone", True))
            ),
            "voice_id_enabled": bool(vstat["enabled"]),
            "voice_id_profile": bool(vstat["profile_registered"]),
            "voice_id_threshold": float(vstat["threshold"]),
            "last_wake_status": str(self.last_wake_status or "")[:200],
        }

    def hud_snapshot(self) -> dict[str, Any]:
        """HUD 우측 패널용 스냅샷(비차단 호출자 스레드에서 수집)."""
        try:
            stats = self._stats_provider.get()
        except Exception as exc:  # noqa: BLE001
            stats = {"gpu_error": f"상태 수집 실패: {exc}"}
        wake = self.wake_status_snapshot()
        wake_view = {
            "running": wake["listener_running"],
            "paused": wake["paused"],
            "muted": bool(wake.get("muted", False)),
            "state": wake["state"],
            "device": wake["device"],
            "requested_device": wake.get("requested_device", ""),
            "is_virtual_mic": bool(wake.get("is_virtual_mic", False)),
            "mic_warning": str(wake.get("mic_warning", "") or ""),
            "restart_count": wake["restart_count"],
            "mention_ignored": int(wake.get("mention_ignored", 0) or 0),
            "last_error": wake["last_error"],
        }
        try:
            model = self.current_ollama_model()
        except Exception:
            model = ""
        return {
            "stats": stats if isinstance(stats, dict) else {},
            "ollama_model": model,
            "wake": wake_view,
            "mic_muted": bool(self.wake_muted),
            "voice_id": self.voice_id_status(),
            "pilot": self.pilot_status_snapshot(),
            # v1.13.0: 나전칠기 HUD 5개 탭용 스냅샷 확장
            "browser": self.browser_status_snapshot_cached(),
            "browser_backend": str((self.cfg.tools or {}).get("browser_backend", "auto") or "auto"),
            "discord_proxy": self.discord_proxy_status(),
            "discord_devices": dict(self._discord_devices_cache),
            "persona_tone": self.cfg.persona_tone,
            "concise_mode": bool(self.cfg.brain.get("concise_mode", False)),
            # v1.19.2: HUD 설정 탭 목소리 슬라이더 초기값·리모컨과의 동기화용
            "voice_output_volume": self.voice_output_volume(),
            "approvals": self.list_pending_approvals(),
            "recent_logs": self.recent_activity_logs(),
            "remote_api": self.remote_connection_info(),
            "version": self.app_version,
            "updated_at": time.strftime("%H:%M:%S"),
        }


    def run_env_check(self) -> str:
        try:
            from aki_agent.env_check import format_env_report

            return format_env_report(base_dir=self.base_dir)
        except Exception:
            script = self.base_dir / "check_env.py"
            if not script.exists():
                return "check_env.py 파일을 찾을 수 없습니다."
            if getattr(sys, "frozen", False):
                return "환경 점검 모듈을 불러오지 못했습니다."
            proc = subprocess.run(
                [sys.executable, str(script)],
                cwd=str(self.base_dir),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
                check=False,
            )
            return (proc.stdout + "\n" + proc.stderr).strip()

    def shutdown(self) -> bool:
        self.stop_wake_listener()
        self.close_wake_event_logger()
        self.stop_remote_services()
        self.stop_reminder_scheduler()
        self.close_browser_controller()
        self.playback.stop()
        if self.server.stop_on_exit:
            return self.server.stop()
        return False


def _create_default_icon(busy: bool = False):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPen, QPixmap

    pix = QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(QColor("#2B5B9E"))
    painter.setPen(QColor("#F4D35E"))
    painter.drawEllipse(6, 6, 52, 52)
    if busy:
        # v0.8.0: 작업 중이면 바깥에 주황 링을 둘러 트레이 아이콘만 봐도 '작업 중'임을 알 수 있게 한다.
        pen = QPen(QColor("#F59E0B"))
        pen.setWidth(5)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(3, 3, 58, 58)
    painter.setPen(QColor("#FFFFFF"))
    font = QFont("Malgun Gothic", 26, QFont.Weight.Bold)
    painter.setFont(font)
    painter.drawText(pix.rect(), Qt.AlignmentFlag.AlignCenter, "A")
    painter.end()
    return QIcon(pix)


def run_tray_app(base_dir: Path | None = None) -> int:
    """콘솔 창 없는 PySide6 시스템 트레이 앱 실행."""
    try:
        from PySide6.QtCore import QObject, Qt, QTimer, Signal
        from PySide6.QtGui import QAction
        from PySide6.QtWidgets import (
            QApplication,
            QCheckBox,
            QComboBox,
            QDialog,
            QFileDialog,
            QFormLayout,
            QHBoxLayout,
            QLabel,
            QLineEdit,
            QListWidget,
            QMenu,
            QMessageBox,
            QPlainTextEdit,
            QProgressBar,
            QPushButton,
            QSpinBox,
            QSystemTrayIcon,
            QTabWidget,
            QVBoxLayout,
            QWidget,
        )
    except ImportError as exc:
        print(
            "[오류] 트레이 앱 실행에 PySide6가 필요합니다. "
            "install.bat 또는 pip install PySide6 실행 후 다시 시도하세요.\n"
            f"상세: {exc}"
        )
        return 1

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("aki-agent")
    # v1.15.2: 원격 우체통 스레드 → Qt 메인 스레드로 페어링 카드 작업을 넘기는 디스패처(메인 스레드에서 1회 초기화)
    try:
        from aki_agent.pair_card_window import init_qt_dispatcher

        init_qt_dispatcher()
    except Exception:
        pass

    controller = TrayController(base_dir=base_dir)
    icon = _create_default_icon()
    tray = QSystemTrayIcon(icon, app)
    tray.setToolTip(controller.tooltip_text())

    class Bridge(QObject):
        notify = Signal(str, str)
        server_ready = Signal(str)
        update_found = Signal(object)
        update_done = Signal(bool, str, bool)
        voice_notice = Signal(str)
        wake_show = Signal()
        wake_hide = Signal()
        wake_state = Signal(str, str)
        wake_user_text = Signal(str)
        wake_assistant_text = Signal(str)
        wake_notice = Signal(str)
        wake_alert = Signal(str)
        wake_startup = Signal()
        # v1.19.4: 앱 시작 시 디코 대리 모드 자동 재개(설정 enabled=true면 HUD 없이 리스너 시작)
        discord_startup = Signal()
        progress_changed = Signal(object)
        # v1.4.0: 외형(agent-appearance-tool v0.4) 상태 신호 — 작업 스레드에서 emit해도 GUI 스레드로 안전하게 전달
        appearance_state = Signal(object)
        status_refresh = Signal()

    bridge = Bridge()
    # v1.7.0: 리마인더 발화(백그라운드 스케줄러 스레드) → 트레이 알림 시그널로 전달
    controller.reminder_notify_hook = lambda title, body: bridge.notify.emit(title, body)
    # v1.10.0: 승인·거부 결과(워커 스레드) → 트레이 알림 시그널로 전달
    controller.approval_notify_hook = lambda title, body: bridge.notify.emit(title, body)
    update_lock = threading.Lock()
    update_busy = {"active": False}

    def _quit():
        try:
            controller.progress.unsubscribe(_on_progress_signal)
        except Exception:
            pass
        # v1.13.0: 디코 대리 모드 흘려듣기 리스너 정리
        try:
            _stop_discord_proxy_runtime()
        except Exception:
            pass
        hud = hud_rt.get("window")
        if hud is not None:
            try:
                hud.close()
                hud.dispose()
            except Exception:
                pass
        # v1.14.0: Agent Factory 마법사 창 정리
        factory_win = factory_rt.get("window")
        if factory_win is not None:
            try:
                factory_win.close()
                factory_win.dispose()
            except Exception:
                pass
        mini = mini_rt.get("widget")
        if mini is not None:
            try:
                mini.dispose()
            except Exception:
                pass
        # v1.15.2: 1회용 페어링 카드 창 정리
        pair_card = getattr(controller, "_pair_card_window", None)
        if pair_card is not None:
            try:
                pair_card.close()
            except Exception:
                pass
        controller.shutdown()
        tray.hide()
        app.quit()

    # v1.4.0: HUD 미니 상태창 핸들(지연 생성) + 외형 신호 브리지
    hud_rt: dict[str, Any] = {"window": None}
    # v1.11.0: 작업표시줄 시계 위 투명 미니 위젯 핸들(지연 생성)
    mini_rt: dict[str, Any] = {"widget": None}
    # v1.14.0: Agent Factory 5단계 생성 마법사 창 핸들(지연 생성)
    factory_rt: dict[str, Any] = {"window": None}
    # v1.5.0: 트레이 메뉴 Pilot 상태 문구(지연 생성) — _refresh_status_views에서 갱신
    pilot_menu_rt: dict[str, Any] = {"state_action": None, "stop_action": None}
    # v1.10.0: 트레이 메뉴 승인 대기 건수(지연 생성) — _refresh_status_views에서 갱신
    approval_menu_rt: dict[str, Any] = {"action": None, "dialog": None}

    # v1.19.6: 트레이 메뉴 마이크 수음 항목(지연 생성) — _refresh_status_views에서 체크·문구 갱신
    mic_menu_rt: dict[str, Any] = {"action": None}

    #  HUD/미니 위젯을 막거나(모달 → Windows 경고음·드래그 불가) 뒤로 밀리지 않게 한다.
    dialog_rt: dict[str, Any] = {"dialogs": {}}

    def _has_open_app_dialogs() -> bool:
        return any(bool(d) for d in dialog_rt["dialogs"].values())

    def _overlay_set_dialog_open(open_flag: bool) -> None:
        mini = mini_rt.get("widget")
        if mini is not None:
            try:
                mini.set_topmost_paused(bool(open_flag))
            except Exception:
                pass

    def _show_app_dialog(dlg: Any, key: str, *, topmost: bool = True) -> Any:
        """v1.18.1: 대화상자를 비모달·최상단·활성화 상태로 띄운다(exec() 모달 루프 금지).

        모달 QDialog.exec()는 다른 앱 창(HUD·미니 위젯)을 비활성화해 클릭 시 Windows 경고음이 나고
        드래그가 막히며, 최상단 HUD·오브 재고정 타이머에 밀려 뒤에 열리는 원인이었다.
        """
        dialogs = dialog_rt["dialogs"]
        prev = dialogs.get(key)
        if prev is not None:
            try:
                if prev.isVisible():
                    prev.raise_()
                    prev.activateWindow()
                    return prev
            except Exception:
                pass
        configure_app_dialog(dlg, topmost=topmost)
        dialogs[key] = dlg
        if key == "approvals":
            approval_menu_rt["dialog"] = dlg

        def _cleanup(*_args: Any, _dlg: Any = dlg, _key: str = key) -> None:
            if dialogs.get(_key) is _dlg:
                dialogs.pop(_key, None)
            if _key == "approvals" and approval_menu_rt.get("dialog") is _dlg:
                approval_menu_rt["dialog"] = None
            _overlay_set_dialog_open(_has_open_app_dialogs())
            try:
                _refresh_status_views()
            except Exception:
                pass

        try:
            dlg.finished.connect(_cleanup)
        except Exception:
            pass
        try:
            dlg.destroyed.connect(_cleanup)
        except Exception:
            pass
        _overlay_set_dialog_open(True)
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        if topmost:
            try:
                from aki_agent.topmost import apply_win32_topmost

                apply_win32_topmost(int(dlg.winId()))
            except Exception:
                pass
        return dlg

    def _apply_appearance_to_hud(msg: object):
        hud = hud_rt.get("window")
        if hud is not None and isinstance(msg, dict):
            try:
                hud.apply_appearance_state(msg)
            except Exception:
                pass

    def _apply_appearance_to_mini(msg: object):
        mini = mini_rt.get("widget")
        if mini is not None and isinstance(msg, dict):
            try:
                mini.apply_appearance_state(msg)
            except Exception:
                pass

    bridge.appearance_state.connect(_apply_appearance_to_hud)
    bridge.appearance_state.connect(_apply_appearance_to_mini)
    bridge.status_refresh.connect(lambda: _refresh_status_views())
    controller.appearance_bridge.subscribe(lambda msg: bridge.appearance_state.emit(dict(msg)))

    # v0.9.1: 원격 agent.update가 핸드오버를 띄우면 알림을 잠깐 보여 준 뒤 앱을 조용히 종료한다.
    controller.remote_restart_hook = lambda msg: bridge.update_done.emit(True, msg, True)

    def _on_progress_signal(snap: ProgressSnapshot):
        # 임의의 워커 스레드에서 불릴 수 있으므로 Qt 시그널로 메인 스레드에 넘긴다.
        bridge.progress_changed.emit(snap)

    def _run_update_worker(upd: UpdateInfo):
        with update_lock:
            if update_busy["active"]:
                bridge.notify.emit("aki-agent 업데이트", "이미 업데이트가 진행 중입니다.")
                return
            update_busy["active"] = True

        def _worker():
            try:
                res = controller.perform_update_now(upd)
                mode = res.get("mode", "")
                if mode == "up_to_date":
                    bridge.update_done.emit(True, str(res.get("message", "이미 최신 버전입니다.")), False)
                elif mode == "staged_for_launcher":
                    handover = res.get("handover") if isinstance(res.get("handover"), dict) else {}
                    spawned = bool(handover.get("spawned", True))
                    if spawned:
                        bridge.update_done.emit(
                            True,
                            str(
                                res.get(
                                    "message",
                                    f"v{upd.latest_version} 업데이트를 준비했어요. 앱을 종료하고 업데이트합니다. 자동으로 다시 켜집니다.",
                                )
                            ),
                            True,
                        )
                    else:
                        bridge.update_done.emit(
                            False,
                            str(
                                res.get(
                                    "message",
                                    f"v{upd.latest_version} 업데이트를 준비했지만 자동 업데이터를 시작하지 못했어요.",
                                )
                            ),
                            False,
                        )
                elif res.get("requires_exit"):
                    bridge.update_done.emit(
                        True,
                        f"{upd.latest_version} 업데이트를 시작합니다. 앱이 종료된 뒤 자동 교체·재실행됩니다.",
                        True,
                    )
                else:
                    bridge.update_done.emit(
                        True,
                        f"{upd.latest_version} 업데이트 적용 완료 ({res.get('applied_count', 0)}개 파일). 앱을 다시 시작하면 반영됩니다.",
                        False,
                    )
            except Exception as exc:
                bridge.update_done.emit(False, f"업데이트 실패: {exc}", False)
            finally:
                with update_lock:
                    update_busy["active"] = False

        threading.Thread(target=_worker, daemon=True).start()

    def _on_update_found(upd_obj: object):
        upd = upd_obj if isinstance(upd_obj, UpdateInfo) else None
        if upd is None or not upd.has_update:
            return
        ver_label = upd.latest_version if str(upd.latest_version).startswith("v") else f"v{upd.latest_version}"
        if bool((controller.cfg.updater or {}).get("auto_apply", False)):
            tray.showMessage("aki-agent 자동 업데이트", f"새 버전 {ver_label} 다운로드·적용을 시작합니다.", icon, 4000)
            _run_update_worker(upd)
            return
        ans = QMessageBox.question(
            None,
            "aki-agent 업데이트",
            f"새 버전 {ver_label}이(가) 있습니다 (현재 v{upd.current_version}).\n"
            "지금 다운로드 및 업데이트할까요?\n"
            "(config/agent.json · memory · outputs는 보존됩니다)",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans == QMessageBox.StandardButton.Yes:
            _run_update_worker(upd)

    def _on_update_done(ok: bool, msg: str, should_exit: bool):
        title = "aki-agent 업데이트 완료" if ok else "aki-agent 업데이트 오류"
        tray.showMessage(title, msg, icon, 6000)
        if should_exit:
            # 알림이 잠깐 보이고 임시 업데이터가 PID 종료를 감지할 시간을 준 뒤 조용히 종료한다.
            QTimer.singleShot(1800, _quit)

    def _manual_check_update():
        def _worker():
            try:
                upd, msg = controller.check_update_detailed()
            except UpdateError as exc:
                bridge.notify.emit("aki-agent 업데이트 오류", str(exc))
                return
            except Exception as exc:
                bridge.notify.emit("aki-agent 업데이트 오류", f"확인 실패: {exc}")
                return
            if upd and upd.has_update:
                bridge.update_found.emit(upd)
            else:
                bridge.notify.emit("aki-agent 업데이트 확인", msg)

        threading.Thread(target=_worker, daemon=True).start()

    # v1.2.0: 텍스트 대화창(chat_dlg)을 제거했다. 상태 표시는 트레이 툴팁만 갱신한다.
    def _refresh_status_views():
        tray.setToolTip(controller.tooltip_text())
        # v1.5.0: Pilot 상태 문구(대기 / 실행 중 / 승인 대기 / 중단됨) 갱신
        act_state = pilot_menu_rt.get("state_action")
        if act_state is not None:
            try:
                snap = controller.pilot_status_snapshot()
                label = str(snap.get("state_label") or "대기")
                act_state.setText(f"🤖 파일럿: {label}")
                act_state.setEnabled(False)
            except Exception:
                pass
        # v1.10.0: 승인 대기 건수 자동 반영
        act_approvals = approval_menu_rt.get("action")
        if act_approvals is not None:
            try:
                act_approvals.setText(controller.approval_menu_label())
            except Exception:
                pass
        _sync_mic_menu()

    def _sync_mic_menu() -> None:
        """v1.19.6: 트레이 메뉴 `🎙 마이크 수음` 체크·문구를 현재 상태로 맞춘다(체크 = 수음 중지)."""
        act = mic_menu_rt.get("action")
        if act is None:
            return
        try:
            muted = bool(controller.wake_muted)
            act.blockSignals(True)
            act.setChecked(muted)
            act.setText("🔇 마이크 수음 중지됨 (눌러서 켜기)" if muted else "🎙 마이크 수음 — 듣는 중")
            act.blockSignals(False)
        except Exception:  # noqa: BLE001 - 메뉴 갱신 실패가 트레이를 깨면 안 된다
            pass

    # --- v0.7.0 '아키야' 호출어 --- v1.18.1: 우하단 호출 팝업(네모칸) 제거, 화면 위 가운데 원형 오브로 통합 ---
    wake_rt: dict[str, Any] = {"conversation": None, "listener": None, "stt_status": "", "pinned": False}
    # v1.4.0: 워치독 재시작이 반복될 때 같은 오류 토스트를 30초마다 띄우지 않는다.
    wake_err_alert = {"msg": "", "ts": 0.0}

    def _orb_apply_wake_state(state: str, label: str = "") -> None:
        """v1.18.1: 호출 상태를 우하단 팝업 대신 화면 위 가운데 원형 오브의 테두리 파동으로 표시한다."""
        mini = mini_rt.get("widget")
        if mini is None:
            return
        try:
            mini.apply_wake_state(state)
            if label:
                mini.set_wake_text(str(label))
            mini.raise_on_top()
        except Exception:
            pass

    def _on_wake_transcript(text: str, phrase):
        conv = wake_rt.get("conversation")
        if conv is not None:
            conv.handle_speech(text, phrase)

    def _on_wake_listener_error(msg: str):
        controller.last_wake_status = str(msg)
        bridge.wake_notice.emit(str(msg))
        now = time.monotonic()
        if str(msg) != wake_err_alert["msg"] or (now - float(wake_err_alert["ts"])) > 60.0:
            wake_err_alert["msg"] = str(msg)
            wake_err_alert["ts"] = now
            bridge.wake_alert.emit(str(msg))

    def _on_wake_listener_restart(attempt: int, delay: float, reason: str):
        """v1.4.0 워치독 재시작 콜백 — 트레이 툴팁·짧은 상태 문구를 동기화한다."""
        controller.last_wake_status = (
            f"호출어 리스너 자동 재시작 #{int(attempt)} ({float(delay):.1f}초 뒤) — {str(reason)[:80]}"
        )
        bridge.wake_notice.emit(controller.last_wake_status)
        bridge.status_refresh.emit()

    def _on_wake_state_for_appearance(state: str, label: str):
        """v1.4.0: 호출 상태를 v0.4 외형 신호(base: idle/talking/working)와 오브 파동 상태로 브리지한다."""
        bridge.wake_state.emit(state, label)
        try:
            controller.appearance_bridge.emit_wake_state(state)
        except Exception:
            pass

    def _wake_speak(text: str) -> None:
        """v0.7.2: 호출 음성 재생 래퍼 — 폴백이 새로 시작되면 오브 툴팁·트레이에 1회 알린다."""
        controller.speak_for_wake(text)
        note = str(getattr(controller, "last_voice_notice", "") or "")
        if note:
            bridge.voice_notice.emit(note)

    def _build_wake_conversation(listener):
        wcfg = controller.wake_config
        conv = WakeConversation(
            wcfg,
            speak_fn=_wake_speak,
            think_fn=controller.wake_chat_text,
            listener=listener,
            stop_speaking_fn=controller.stop_audio,
            on_show=lambda: bridge.wake_show.emit(),
            on_hide=lambda: bridge.wake_hide.emit(),
            on_state=_on_wake_state_for_appearance,
            on_user_text=lambda text: bridge.wake_user_text.emit(text),
            on_assistant_text=lambda text: bridge.wake_assistant_text.emit(text),
            on_notice=lambda text: bridge.wake_notice.emit(text),
            on_error=lambda text: bridge.wake_notice.emit(text),
        )
        conv.set_pinned(bool(wake_rt.get("pinned", False)))
        return conv

    def _stop_wake_runtime():
        conv = wake_rt.get("conversation")
        listener = wake_rt.get("listener")
        wake_rt["listener"] = None
        if listener is not None:
            try:
                listener.stop()
            except Exception:
                pass
        if conv is not None and getattr(conv, "visible", False):
            try:
                conv.hide_manual("auto")
            except Exception:
                pass
        wake_rt["conversation"] = None
        controller.wake_listener = None
        _orb_apply_wake_state("idle")

    # --- v1.19.6: 마이크 수음 중지 (HUD 버튼·트레이 메뉴·오브 메뉴·폰 리모컨 공통) ---
    def _apply_wake_mute_now() -> None:
        """플래그에 맞춰 리스너를 실제로 멈추거나(마이크 스트림 닫기) 다시 시작한다. Qt 메인 스레드에서 실행."""
        if controller.wake_muted:
            # 마이크 스트림·스레드를 정지 → 호출어 감지도 멈춘다(장치 핸들 해제).
            _stop_wake_runtime()
            _orb_apply_wake_state("muted")
            mini = mini_rt.get("widget")
            if mini is not None:
                try:
                    mini.set_wake_text("마이크 수음 중지")
                except Exception:  # noqa: BLE001
                    pass
            controller.last_wake_status = "마이크 수음 중지 — 호출어 감지 꺼짐"
        else:
            _start_wake_runtime()
            mini = mini_rt.get("widget")
            if mini is not None:
                try:
                    mini.set_wake_text("")
                except Exception:  # noqa: BLE001
                    pass
        _refresh_status_views()

    def _apply_wake_mute_from_any_thread() -> None:
        """HTTP(폰 리모컨)·워커 스레드에서도 안전하게 — Qt 메인 스레드로 옮겨 실제 전환을 적용한다."""
        try:
            from aki_agent.pair_card_window import run_on_qt_main_thread
        except Exception:  # noqa: BLE001 - Qt 모듈이 없으면 현 스레드에서 그대로 시도
            _apply_wake_mute_now()
            return
        try:
            run_on_qt_main_thread(_apply_wake_mute_now, timeout=8.0)
        except Exception:  # noqa: BLE001 - 메인 스레드 실행 실패도 조용한 실패로 막지 않는다
            _apply_wake_mute_now()

    controller.wake_mute_applier = _apply_wake_mute_from_any_thread

    def _start_wake_runtime(*, notify_missing: bool = False):
        if controller.wake_muted:
            # v1.19.6: 수음 중지 상태에서는 어떤 경로(설정 저장·장치 변경·재시작)로도 마이크를 다시 열지 않는다.
            _stop_wake_runtime()
            _orb_apply_wake_state("muted")
            controller.last_wake_status = "마이크 수음 중지 — 호출어 감지 꺼짐"
            _refresh_status_views()
            return
        _stop_wake_runtime()
        wcfg = controller.wake_config
        wake_rt["pinned"] = False
        _orb_apply_wake_state("idle")
        if not wcfg.enabled:
            controller.last_wake_status = "음성 호출 꺼짐"
            controller.wake_listener = None
            _refresh_status_views()
            return
        listener, stt_msg = controller.create_wake_listener(
            _on_wake_transcript,
            on_error=_on_wake_listener_error,
            on_restart=_on_wake_listener_restart,
        )
        conv = _build_wake_conversation(listener)
        wake_rt["conversation"] = conv
        wake_rt["listener"] = listener
        wake_rt["stt_status"] = stt_msg
        if listener is None:
            controller.last_wake_status = stt_msg
            if notify_missing:
                tray.showMessage("aki-agent 음성 호출", stt_msg, icon, 7000)
            _refresh_status_views()
            return
        ok, msg = listener.start()
        controller.last_wake_status = msg if ok else f"[WARN] {msg}"
        if not ok and notify_missing:
            tray.showMessage("aki-agent 음성 호출", msg, icon, 7000)
        _refresh_status_views()

    def _ensure_wake_conversation():
        conv = wake_rt.get("conversation")
        if conv is None:
            conv = _build_wake_conversation(None)
            wake_rt["conversation"] = conv
        return conv

    def _wake_open_popup():
        conv = _ensure_wake_conversation()
        if not conv.open_manual():
            mini = mini_rt.get("widget")
            if mini is not None:
                try:
                    mini.raise_on_top()
                except Exception:
                    pass

    def _wake_call_test():
        conv = _ensure_wake_conversation()
        listener = wake_rt.get("listener")
        if controller.wake_muted:
            bridge.wake_notice.emit("마이크 수음이 멈춰 있어요 — HUD의 마이크 버튼으로 다시 켜면 호출 테스트를 할 수 있어요.")
            return
        started = conv.handle_wake("아키야")
        if not started:
            bridge.wake_notice.emit('“아키야” 호출 테스트: 이미 응답 중이거나 호출 대화가 열려 있어요.')
            return
        if listener is None:
            bridge.wake_notice.emit("질문 듣기는 비활성 — STT 엔진을 설치하면 마이크 질문도 들을 수 있어요")
            tray.showMessage(
                "aki-agent 음성 호출 테스트",
                format_wake_test_notice(False),
                icon,
                7000,
            )
            return
        dev_name = str(getattr(listener, "active_device_name", "") or "") or str(controller.wake_config.input_device or "")
        bridge.wake_notice.emit("호출 테스트: 응답 멘트 재생 후 듣는 중으로 전환돼요.")
        tray.showMessage(
            "aki-agent 음성 호출 테스트",
            format_wake_test_notice(True, dev_name),
            icon,
            6000,
        )

    def _on_wake_pin(checked: bool):
        wake_rt["pinned"] = bool(checked)
        conv = wake_rt.get("conversation")
        if conv is not None:
            conv.set_pinned(bool(checked))

    def _on_wake_popup_state(state: str, label: str = ""):
        """v1.18.1: 상태 변경(듣는 중·생각·발화 시작·대기)을 화면 위 가운데 오브의 테두리 파동으로 표시한다."""
        _orb_apply_wake_state(state, label)

    def _on_wake_show():
        mini = mini_rt.get("widget")
        if mini is not None:
            try:
                mini.apply_wake_state("listening")
                mini.raise_on_top()
            except Exception:
                pass

    def _on_wake_assistant_text(text: str):
        mini = mini_rt.get("widget")
        if mini is not None:
            try:
                mini.set_wake_text(text)
            except Exception:
                pass

    def _on_wake_notice(msg: str):
        mini = mini_rt.get("widget")
        if mini is not None:
            try:
                mini.set_wake_text(msg)
            except Exception:
                pass

    bridge.wake_show.connect(_on_wake_show)
    bridge.wake_hide.connect(lambda: _orb_apply_wake_state("idle"))
    bridge.wake_state.connect(_on_wake_popup_state)
    bridge.wake_assistant_text.connect(_on_wake_assistant_text)
    bridge.wake_notice.connect(_on_wake_notice)
    bridge.wake_alert.connect(
        lambda msg: (_refresh_status_views(), tray.showMessage("aki-agent 음성 호출", msg, icon, 7000))
    )
    bridge.voice_notice.connect(
        lambda msg: (
            _on_wake_notice(msg),
            _refresh_status_views(),
            tray.showMessage("aki-agent 목소리 안내", msg, icon, 7000),
        )
    )
    bridge.wake_startup.connect(lambda: _start_wake_runtime(notify_missing=True))
    # v1.19.4: 앱 시작 시 디코 대리 모드 자동 재개 — HUD를 열지 않아도 장치 캐시 갱신·probe·리스너 시작
    bridge.discord_startup.connect(lambda: resume_discord_proxy_on_startup(controller, _start_discord_proxy_runtime))

    # --- v0.8.0 실제 측정 기반 진행률 표시 — v1.18.1: 오브의 슬림 진행 아크 + 초소형 캡슐(우하단 카드·팝업 없음) ---
    icon_busy = _create_default_icon(busy=True)

    def _apply_progress(snap: ProgressSnapshot):
        try:
            if snap.enabled and snap.state == STATE_BUSY:
                tray.setIcon(icon_busy)
            else:
                tray.setIcon(icon)
            mini = mini_rt.get("widget")
            if mini is not None:
                try:
                    if snap.showable:
                        mini.set_progress(snap.percent, snap.stage_label or snap.title or "", snap.state)
                    else:
                        mini.clear_progress()
                except Exception:
                    pass
            tray.setToolTip(controller.tooltip_text())
        except Exception:
            pass

    bridge.progress_changed.connect(_apply_progress)
    controller.progress.subscribe(_on_progress_signal)

    # 설정 창 (보이스·가중치 찾아보기 5종 / 하이브리드 LLM / 자동 업데이트)
    def _open_settings():
        st = load_tray_settings(controller.cfg)
        dlg = QDialog()
        dlg.setWindowTitle(f"aki-agent v{controller.app_version} 설정")
        dlg.resize(680, 640)
        root_lay = QVBoxLayout(dlg)

        lbl_status = QLabel(format_status_summary(controller.cfg, controller.last_voice_status))
        lbl_status.setWordWrap(True)
        lbl_status.setStyleSheet("color:#2B5B9E; font-weight:bold; padding:4px;")
        root_lay.addWidget(lbl_status)

        tabs = QTabWidget()

        # --- 탭 1: 보이스 · GPT-SoVITS ---
        voice_tab = QWidget()
        voice_form = QFormLayout(voice_tab)

        cb_voice = QCheckBox("목소리 사용 (TTS 전체)")
        cb_voice.setChecked(st.voice_enabled)
        cb_gs = QCheckBox("GPT-SoVITS 우선 사용 (실패 시 edge_tts 폴백)")
        cb_gs.setChecked(st.gpt_sovits_enabled)
        cb_auto = QCheckBox("시작 시 GPT-SoVITS API 서버 자동 기동")
        cb_auto.setChecked(st.server_auto_start)
        cb_play = QCheckBox("대화 응답 자동 재생")
        cb_play.setChecked(st.auto_play)

        def _file_row(initial: str, title: str, filt: str):
            edit = QLineEdit(initial)
            btn = QPushButton("찾아보기")

            def _browse():
                start_dir = str(Path(edit.text().strip()).parent) if edit.text().strip() else ""
                selected, _ = QFileDialog.getOpenFileName(dlg, title, start_dir, filt)
                if selected:
                    edit.setText(selected)

            btn.clicked.connect(_browse)
            row = QHBoxLayout()
            row.addWidget(edit)
            row.addWidget(btn)
            return edit, row

        ed_dir = QLineEdit(st.server_install_dir)
        btn_dir = QPushButton("찾아보기")

        def _browse_dir():
            selected = QFileDialog.getExistingDirectory(dlg, "GPT-SoVITS 폴더 선택", ed_dir.text().strip())
            if selected:
                ed_dir.setText(selected)

        btn_dir.clicked.connect(_browse_dir)
        row_dir = QHBoxLayout()
        row_dir.addWidget(ed_dir)
        row_dir.addWidget(btn_dir)

        ed_py = QLineEdit(st.server_python_exe)
        ed_yaml, row_yaml = _file_row(st.server_yaml, "tts_infer.yaml 선택", "YAML (*.yaml *.yml);;All (*.*)")
        ed_pth, row_pth = _file_row(st.sovits_weights_path, "SoVITS 가중치(.pth) 선택", "SoVITS Weights (*.pth);;All (*.*)")
        ed_ckpt, row_ckpt = _file_row(st.gpt_weights_path, "GPT 가중치(.ckpt) 선택", "GPT Weights (*.ckpt);;All (*.*)")
        ed_ref, row_ref = _file_row(st.ref_audio_path, "레퍼런스 음성(.wav/.mp3) 선택", "Audio (*.wav *.mp3);;All (*.*)")

        cmb_split = QComboBox()
        cmb_split.addItems(["cut1", "cut0", "cut2", "cut3", "cut4", "cut5"])
        cmb_split.setCurrentText(st.text_split_method)
        ed_temp = QLineEdit(str(_normalize_temperature(st.temperature)))

        voice_form.addRow(cb_voice)
        voice_form.addRow(cb_gs)
        voice_form.addRow(cb_auto)
        voice_form.addRow(cb_play)
        voice_form.addRow("GPT-SoVITS 폴더", row_dir)
        voice_form.addRow("Python 실행 파일", ed_py)
        voice_form.addRow("tts_infer.yaml", row_yaml)
        voice_form.addRow("SoVITS (.pth)", row_pth)
        voice_form.addRow("GPT (.ckpt)", row_ckpt)
        voice_form.addRow("레퍼런스 음성", row_ref)
        voice_form.addRow("문장 분할(split)", cmb_split)
        voice_form.addRow("temperature", ed_temp)

        # --- v0.7.2: GPT-SoVITS 서버 상태·자동 기동 진단 + 폴더 자동 찾기 / 지금 서버 실행 ---
        lbl_srv_status = QLabel("")
        lbl_srv_status.setWordWrap(True)
        lbl_srv_status.setStyleSheet(
            "color:#1F2937; font-size:11px; background:#F8FAFC; border:1px solid #E2E8F0; "
            "border-radius:6px; padding:6px 8px;"
        )
        lbl_srv_warn = QLabel("")
        lbl_srv_warn.setWordWrap(True)
        lbl_srv_warn.setStyleSheet(
            "background-color:#FEF3C7; color:#92400E; border:1px solid #F59E0B; "
            "border-radius:6px; padding:6px 8px; font-size:11px;"
        )
        lbl_srv_warn.setVisible(False)
        btn_find_dir = QPushButton("폴더 자동 찾기")
        btn_start_srv = QPushButton("서버 실행")
        btn_start_srv.setToolTip("지금 GPT-SoVITS API 서버를 켜고 학습된 목소리로 말할 수 있게 합니다")
        srv_btn_row = QHBoxLayout()
        srv_btn_row.addWidget(btn_find_dir)
        srv_btn_row.addWidget(btn_start_srv)
        srv_btn_row.addStretch(1)

        def _server_settings_from_fields() -> TraySettings:
            # v0.7.3: 가중치 경로(.pth/.ckpt)까지 실제 입력값을 넘겨야
            # '경로가 비어 있어 서버 기본 가중치로 말합니다' 거짓 경고가 뜨지 않는다.
            return TraySettings(
                server_auto_start=cb_auto.isChecked(),
                server_install_dir=ed_dir.text().strip(),
                server_python_exe=ed_py.text().strip() or "runtime/python.exe",
                server_yaml=ed_yaml.text().strip() or "GPT_SoVITS/configs/tts_infer.yaml",
                sovits_weights_path=ed_pth.text().strip(),
                gpt_weights_path=ed_ckpt.text().strip(),
            )

        def _refresh_server_status(quiet: bool = True) -> dict[str, Any]:
            diag = controller.server_diagnostics(_server_settings_from_fields())
            lbl_srv_status.setText(diag["text"])
            warns = diag["warnings"]
            lbl_srv_warn.setText("\n".join(f"⚠ {w}" for w in warns))
            lbl_srv_warn.setVisible(bool(warns))
            return diag

        for _edit in (ed_dir, ed_py, ed_yaml, ed_pth, ed_ckpt):
            _edit.editingFinished.connect(lambda: _refresh_server_status())

        def _auto_find_dir():
            try:
                found = discover_gpt_sovits_dirs()
            except Exception:
                found = []
            if found:
                ed_dir.setText(str(found[0]))
                _refresh_server_status()
                QMessageBox.information(dlg, "GPT-SoVITS 폴더", f"GPT-SoVITS 폴더를 자동으로 찾았습니다:\n{found[0]}")
            else:
                QMessageBox.information(
                    dlg,
                    "GPT-SoVITS 폴더",
                    "일반적인 위치(다운로드·바탕화면·문서·C:/D:/E:)에서 api_v2.py가 있는 GPT-SoVITS 폴더를 찾지 못했어요.\n'찾아보기'로 직접 선택해 주세요.",
                )

        class _SrvBridge(QObject):
            done = Signal(str)

        srv_bridge = _SrvBridge()

        def _on_server_done(msg: str):
            btn_start_srv.setEnabled(True)
            _refresh_server_status()
            _refresh_status_views()
            QMessageBox.information(dlg, "GPT-SoVITS 서버", msg)

        srv_bridge.done.connect(_on_server_done)

        def _start_server_now():
            btn_start_srv.setEnabled(False)
            lbl_srv_status.setText("GPT-SoVITS 서버를 기동하는 중이에요… 최대 90초 걸릴 수 있어요.")
            st_fields = _server_settings_from_fields()
            override = {
                "auto_start": st_fields.server_auto_start,
                "install_dir": st_fields.server_install_dir,
                "python_exe": st_fields.server_python_exe,
                "yaml": st_fields.server_yaml,
            }

            def _worker():
                try:
                    st_srv = controller.start_server_now(override)
                    msg = st_srv.message
                except Exception as exc:
                    msg = f"서버 기동 실패: {exc}"
                srv_bridge.done.emit(msg)

            threading.Thread(target=_worker, daemon=True).start()

        btn_find_dir.clicked.connect(_auto_find_dir)
        btn_start_srv.clicked.connect(_start_server_now)
        voice_form.addRow("GPT-SoVITS 서버", lbl_srv_status)
        voice_form.addRow(lbl_srv_warn)
        voice_form.addRow(srv_btn_row)
        _refresh_server_status()
        tabs.addTab(voice_tab, "보이스 · GPT-SoVITS")

        # --- 탭 2: 하이브리드 LLM (Ollama / Gemini) ---
        llm_tab = QWidget()
        llm_form = QFormLayout(llm_tab)

        ed_ollama_host = QLineEdit(st.ollama_host or "http://127.0.0.1:11434")
        ed_ollama_model = QLineEdit(st.ollama_model or "qwen2.5:7b")

        # v1.3.0: 설치된 Ollama 모델 원클릭 선택 + 12GB VRAM 경고
        cmb_ollama_pick = QComboBox()
        btn_ollama_refresh = QPushButton("🔄 새로고침")
        lbl_ollama_warn = QLabel("")
        lbl_ollama_warn.setWordWrap(True)
        lbl_ollama_warn.setStyleSheet(
            "background-color:#FEF3C7; color:#92400E; border:1px solid #F59E0B; "
            "border-radius:6px; padding:6px 8px; font-size:11px; font-weight:bold;"
        )
        lbl_ollama_warn.setVisible(False)

        def _update_ollama_warn():
            name = ed_ollama_model.text().strip() or "qwen2.5:7b"
            if needs_vram_warning(name):
                lbl_ollama_warn.setText(vram_warning_ko(name))
                lbl_ollama_warn.setVisible(True)
            else:
                lbl_ollama_warn.setText("")
                lbl_ollama_warn.setVisible(False)

        def _refresh_ollama_choices():
            models, status = controller.list_ollama_models()
            current = ed_ollama_model.text().strip() or "qwen2.5:7b"
            cmb_ollama_pick.blockSignals(True)
            cmb_ollama_pick.clear()
            cmb_ollama_pick.addItem("(설치된 모델 선택)", "")
            names: list[str] = []
            for m in models:
                label = m.name + (f" · {m.size_text}" if m.size_text else "")
                if needs_vram_warning(m):
                    label += " ⚠"
                cmb_ollama_pick.addItem(label, m.name)
                names.append(m.name)
            if current not in names:
                cmb_ollama_pick.addItem(f"{current} (현재 설정)", current)
            idx = cmb_ollama_pick.findData(current)
            if idx >= 0:
                cmb_ollama_pick.setCurrentIndex(idx)
            cmb_ollama_pick.blockSignals(False)
            cmb_ollama_pick.setToolTip(status)

        def _on_pick_ollama_model():
            name = str(cmb_ollama_pick.currentData() or "").strip()
            if name and name != ed_ollama_model.text().strip():
                ed_ollama_model.setText(name)
            _update_ollama_warn()

        cmb_ollama_pick.currentIndexChanged.connect(lambda _idx: _on_pick_ollama_model())
        btn_ollama_refresh.clicked.connect(lambda: _refresh_ollama_choices())
        ed_ollama_model.textChanged.connect(lambda _text: _update_ollama_warn())
        _refresh_ollama_choices()
        _update_ollama_warn()
        row_ollama_pick = QHBoxLayout()
        row_ollama_pick.addWidget(cmb_ollama_pick)
        row_ollama_pick.addWidget(btn_ollama_refresh)

        cb_hybrid = QCheckBox("복합 요청 시 외부 API 자동 에스컬레이션 (hybrid.enabled)")
        cb_hybrid.setChecked(True if st.hybrid_enabled is None else bool(st.hybrid_enabled))
        # v1.6.0: 간결 답변 모드(울트론 ADHD 모드 UX 참고 — 핵심 결론·다음 행동부터 짧게)
        cb_concise = QCheckBox("간결 답변 모드 — 핵심 결론·다음 행동부터 짧게 (brain.concise_mode)")
        cb_concise.setChecked(bool(st.concise_mode))
        cb_concise.setToolTip(
            "켜면 시스템 프롬프트에 '핵심 결론 → 다음 행동 한 줄부터 짧게, 불필요한 서론·장황한 설명 생략' 규칙을 추가합니다."
        )
        cb_fb_en = QCheckBox("외부 API 폴백/에스컬레이션 사용 (fallback_api.enabled)")
        cb_fb_en.setChecked(True if st.fallback_api_enabled is None else bool(st.fallback_api_enabled))
        ed_fb_url = QLineEdit(
            st.fallback_api_base_url or "https://generativelanguage.googleapis.com/v1beta/openai"
        )
        ed_fb_model = QLineEdit(st.fallback_api_model or "gemini-3.5-flash-lite")
        ed_fb_env = QLineEdit(st.fallback_api_key_env or "GEMINI_API_KEY")
        lbl_key_note = QLabel(
            "보안 안내: 실제 API 키 값은 여기 입력하지 말고 Windows 환경 변수(기본 GEMINI_API_KEY)에 설정하세요."
        )
        lbl_key_note.setWordWrap(True)
        lbl_key_note.setStyleSheet("color:#6B7280; font-size:11px;")

        llm_form.addRow("Ollama 엔드포인트", ed_ollama_host)
        llm_form.addRow("Ollama 모델", ed_ollama_model)
        llm_form.addRow("설치된 모델 (원클릭)", row_ollama_pick)
        llm_form.addRow(lbl_ollama_warn)
        llm_form.addRow(cb_hybrid)
        llm_form.addRow(cb_concise)
        llm_form.addRow(cb_fb_en)
        llm_form.addRow("Gemini/외부 API URL", ed_fb_url)
        llm_form.addRow("Gemini/외부 API 모델", ed_fb_model)
        llm_form.addRow("API 키 환경 변수명", ed_fb_env)
        llm_form.addRow(lbl_key_note)
        tabs.addTab(llm_tab, "하이브리드 LLM")

        # --- 탭 3: 자동 업데이트 ---
        upd_tab = QWidget()
        upd_form = QFormLayout(upd_tab)

        cb_upd_en = QCheckBox("시작 시 자동 업데이트 확인")
        cb_upd_en.setChecked(st.updater_enabled)
        ed_upd_url = QLineEdit(st.updater_manifest_url)
        ed_upd_url.setPlaceholderText("https://api.github.com/repos/seabar18lom-alt/aki--Agent-/releases/latest")
        cb_upd_auto = QCheckBox("새 버전 발견 시 묻지 않고 자동 적용 (auto_apply)")
        cb_upd_auto.setChecked(st.updater_auto_apply)
        cb_progress = QCheckBox("작업 진행률 표시 (트레이 툴팁 · 미니 진행 카드 · 호출 팝업)")
        cb_progress.setChecked(True if st.progress_enabled is None else bool(st.progress_enabled))

        upd_form.addRow(cb_upd_en)
        upd_form.addRow("업데이트 URL", ed_upd_url)
        upd_form.addRow(cb_upd_auto)
        upd_form.addRow(cb_progress)

        # v1.15.0: 폰 아키 나전칠기 리모컨(Tailscale + PWA) 주소·토큰 복사 및 Tailscale 안내 1줄
        rinfo = controller.remote_connection_info()
        r_status = "실행 중" if rinfo.get("running") else ("활성 설정" if rinfo.get("enabled") else "꺼짐")
        r_tok = "토큰 있음" if rinfo.get("token_present") else f"토큰 미설정({rinfo.get('token_env', 'AKI_REMOTE_TOKEN')})"
        lbl_remote_url = QLabel(f"{rinfo.get('url', 'http://127.0.0.1:8765')}  ({r_status} · {r_tok})")
        lbl_remote_url.setWordWrap(True)
        btn_copy_remote_cfg = QPushButton("📱 폰 리모컨 주소·토큰 복사")
        lbl_remote_ts = QLabel(TAILSCALE_GUIDE_KO)
        lbl_remote_ts.setWordWrap(True)
        lbl_remote_ts.setStyleSheet("color:#6B7280; font-size:11px;")

        def _on_copy_remote_in_settings():
            _ok, clip_text, notice = controller.remote_pairing_clipboard_text()
            cb_obj = QApplication.clipboard()
            if cb_obj is not None:
                cb_obj.setText(clip_text)
            QMessageBox.information(dlg, "폰 리모컨 복사 완료", notice)

        btn_copy_remote_cfg.clicked.connect(_on_copy_remote_in_settings)
        upd_form.addRow("폰 리모컨 주소", lbl_remote_url)
        upd_form.addRow("", btn_copy_remote_cfg)
        upd_form.addRow(lbl_remote_ts)
        tabs.addTab(upd_tab, "자동 업데이트")

        # --- 탭 4: 음성 호출 ('아키야') ---
        wake_tab = QWidget()
        wake_form = QFormLayout(wake_tab)

        cb_wake_en = QCheckBox('"아키야" 음성 호출 사용 (백그라운드 마이크 대기)')
        cb_wake_en.setChecked(bool(st.wake_word_enabled))
        ed_wake_phrases = QLineEdit(", ".join(st.wake_word_phrases or list(DEFAULT_WAKE_PHRASES)))
        ed_wake_phrases.setPlaceholderText("아키야, 아키아, 아기야, 악기야, 아키, aki")
        ed_wake_hide = QLineEdit(str(st.wake_word_auto_hide_sec if st.wake_word_auto_hide_sec is not None else 15))
        ed_wake_ack = QPlainTextEdit("\n".join(st.wake_word_ack_phrases or list(DEFAULT_ACK_PHRASES)))
        ed_wake_ack.setMaximumHeight(78)
        cmb_wake_stt = QComboBox()
        cmb_wake_stt.addItems(list(STT_BACKEND_CHOICES))
        cmb_wake_stt.setCurrentText(st.wake_word_stt_backend or "auto")

        # v0.7.1: 입력 장치 드롭다운(첫 항목 = 시스템 기본 사용) + 되돌림 장치 경고 배지
        devices_now = list_audio_input_devices()
        cmb_wake_device = QComboBox()
        cmb_wake_device.addItem(DEFAULT_INPUT_DEVICE_LABEL, "")
        selected_device = str(st.wake_word_input_device or "").strip()
        matched_index = 0
        for dev in devices_now:
            cmb_wake_device.addItem(format_device_display_label(dev), dev.name)
            if selected_device and dev.name.casefold() == selected_device.casefold():
                matched_index = cmb_wake_device.count() - 1
        if selected_device and matched_index == 0:
            # 설정에는 있으나 지금 연결되어 있지 않은 장치: 선택은 유지하고 폴백 안내를 보여 준다.
            cmb_wake_device.addItem(format_missing_device_label(selected_device), selected_device)
            matched_index = cmb_wake_device.count() - 1
        cmb_wake_device.setCurrentIndex(matched_index)

        lbl_wake_device_warn = QLabel("")
        lbl_wake_device_warn.setWordWrap(True)
        lbl_wake_device_warn.setStyleSheet(
            "background-color:#FEF3C7; color:#92400E; border:1px solid #F59E0B; "
            "border-radius:6px; padding:6px 8px; font-size:11px; font-weight:bold;"
        )
        lbl_wake_device_warn.setVisible(False)

        bar_wake_level = QProgressBar()
        bar_wake_level.setRange(0, 100)
        bar_wake_level.setValue(0)
        bar_wake_level.setFormat("%p%")
        bar_wake_level.setFixedHeight(20)
        bar_wake_level.setStyleSheet(
            "QProgressBar { border:1px solid #CBD5E1; border-radius:6px; text-align:center; "
            "background:#F1F5F9; color:#0F172A; font-size:11px; } "
            "QProgressBar::chunk { background-color:#0EA5E9; border-radius:5px; }"
        )
        lbl_wake_diag = QLabel("")
        lbl_wake_diag.setWordWrap(True)
        lbl_wake_diag.setMinimumHeight(92)
        lbl_wake_diag.setStyleSheet(
            "color:#374151; font-size:11px; background:#F9FAFB; border:1px solid #E5E7EB; "
            "border-radius:6px; padding:6px 8px;"
        )

        def _update_wake_device_warning():
            requested = str(cmb_wake_device.currentData() or "").strip()
            effective, fell_back = resolve_input_device_name(requested, devices_now)
            shown = effective or requested
            warn = loopback_device_warning(shown)
            # v1.12.1: Voicemod·VB-Cable 등 가상 마이크면 짧은 경고 1줄(장치 자동 변경 없음)
            if not warn:
                warn = virtual_mic_warning(shown)
            if not warn and fell_back and requested:
                warn = f"'{requested}' 장치가 지금 연결되어 있지 않아 시스템 기본 장치로 열 예정이에요."
            if warn:
                lbl_wake_device_warn.setText(f"⚠ {warn}")
                lbl_wake_device_warn.setVisible(True)
            else:
                lbl_wake_device_warn.setText("")
                lbl_wake_device_warn.setVisible(False)
            tip_lines: list[str] = []
            if shown:
                tip_lines.append(f"지금 사용할 입력 장치: {shown}")
            if warn:
                tip_lines.append(f"⚠ {warn}")
            else:
                tip_lines.append("실제 '마이크'로 들어오는 장치를 고르세요. '시스템 기본 사용'은 Windows 기본 입력 장치를 씁니다.")
            cmb_wake_device.setToolTip("\n".join(tip_lines))

        cmb_wake_device.currentIndexChanged.connect(lambda _idx: _update_wake_device_warning())
        _update_wake_device_warning()

        lbl_wake_note = QLabel(
            "· 호출어는 쉼표로, 응답 멘트는 한 줄에 하나씩 입력하세요.\n"
            "· STT auto = SpeechRecognition(가벼운 온라인 한국어 인식) 우선 → faster-whisper(오프라인) 대체.\n"
            "· 아키가 말하는 동안에는 리스너를 자동으로 멈춰 자기 목소리 에코를 막습니다. × 버튼은 팝업만 숨깁니다.\n"
            "· 입력 레벨 막대가 말하는 동안 움직이면 내 목소리가 들어오고 있다는 뜻입니다. 입력 장치 변경은 저장 후 바로 적용돼요.\n"
            "· 호출어 리스너가 오류로 멈추면 워치독이 지수 백오프(1→2→4… 최대 30초)로 자동 재시작하고 logs/wake_word.log에 요약을 남깁니다(원본 오디오 저장 안 함)."
        )
        lbl_wake_note.setWordWrap(True)
        lbl_wake_note.setStyleSheet("color:#6B7280; font-size:11px;")

        # --- v1.4.0: Voice ID (내 목소리 본인 인증) ---
        vcfg_now = VoiceIdConfig.from_agent(controller.cfg)
        vprof_path_now = vcfg_now.resolve_profile_path(controller.base_dir)
        cb_voice_id = QCheckBox("내 목소리 인증 (Voice ID) 사용 — 등록한 내 목소리로 '아키야'를 불렀을 때만 반응")
        cb_voice_id.setChecked(bool(vcfg_now.enabled))
        ed_voice_id_thresh = QLineEdit(f"{vcfg_now.threshold:.2f}")
        ed_voice_id_thresh.setPlaceholderText("0.30 ~ 0.98")
        ed_voice_id_thresh.setMaximumWidth(90)
        lbl_voice_id_thresh_hint = QLabel("0.30~0.98 · 높을수록 엄격(기본 0.70)")
        lbl_voice_id_thresh_hint.setStyleSheet("color:#6B7280; font-size:11px;")
        row_voice_id_thresh = QHBoxLayout()
        row_voice_id_thresh.addWidget(ed_voice_id_thresh)
        row_voice_id_thresh.addWidget(lbl_voice_id_thresh_hint)
        row_voice_id_thresh.addStretch(1)
        lbl_voice_id_status = QLabel("")
        lbl_voice_id_status.setWordWrap(True)
        lbl_voice_id_status.setStyleSheet(
            "color:#374151; font-size:11px; background:#F9FAFB; border:1px solid #E5E7EB; "
            "border-radius:6px; padding:6px 8px;"
        )
        lbl_voice_id_guide = QLabel(VOICE_ID_GUIDE_KO)
        lbl_voice_id_guide.setWordWrap(True)
        lbl_voice_id_guide.setStyleSheet("color:#6B7280; font-size:11px;")
        btn_voice_id_enroll = QPushButton("🎙️ 내 목소리 3문장 등록")
        btn_voice_id_delete = QPushButton("프로필 삭제")
        row_voice_id_btns = QHBoxLayout()
        row_voice_id_btns.addWidget(btn_voice_id_enroll)
        row_voice_id_btns.addWidget(btn_voice_id_delete)
        row_voice_id_btns.addStretch(1)

        def _refresh_voice_id_status():
            info = profile_info(vprof_path_now)
            if info.get("exists"):
                lbl_voice_id_status.setText(
                    f"프로필: 등록됨 · {info.get('sentences', 0)}문장 · {info.get('dim', 0)}차원 · "
                    f"생성 {info.get('created_at', '-')}\n경로: {vprof_path_now}"
                )
            else:
                lbl_voice_id_status.setText(
                    f"프로필: 미등록 — 아직 등록 전이라 켜도 통과 모드로 동작해요.\n경로: {vprof_path_now}"
                )

        def _open_voice_id_enroll():
            sentences = list(
                VoiceIdConfig.from_agent(controller.cfg).enroll_sentences or DEFAULT_ENROLL_SENTENCES
            )[:3]
            edlg = QDialog(dlg)
            edlg.setWindowTitle("내 목소리 3문장 등록 (Voice ID)")
            edlg.resize(560, 440)
            elay = QVBoxLayout(edlg)
            guide = QLabel(
                "조유한 곳에서 평소 '아키야'라고 부르는 목소리로 각 문장을 읽고 녹음 버튼을 누르세요.\n"
                "문장마다 최대 6초까지 녹음하고, 말을 마치고 1초 조용하면 자동으로 멈춥니다. "
                "원본 음성은 저장하지 않고 특징 벡터만 저장해요."
            )
            guide.setWordWrap(True)
            elay.addWidget(guide)
            rec_labels: list[QLabel] = []
            rec_buttons: list[QPushButton] = []
            recorded: list[list[int] | None] = [None, None, None]
            btn_vid_save = QPushButton("등록 저장")
            btn_vid_save.setEnabled(False)

            def _record_one(idx: int):
                rec_buttons[idx].setEnabled(False)
                rec_labels[idx].setText("녹음 중… 문장을 읽어 주세요 (최대 6초)")
                QApplication.processEvents()
                dev_name = str(cmb_wake_device.currentData() or "").strip()
                try:
                    samples = record_voice_samples_sync(dev_name, max_sec=6.0, silence_sec=1.0)
                except Exception as exc:
                    rec_labels[idx].setText(f"녹음 실패: {exc}")
                    rec_buttons[idx].setEnabled(True)
                    return
                dur = len(samples) / float(SAMPLE_RATE)
                if len(samples) < int(DEFAULT_MIN_DURATION_SEC * SAMPLE_RATE):
                    rec_labels[idx].setText(f"녹음이 너무 짧아요({dur:.1f}초) — 다시 녹음해 주세요")
                    rec_buttons[idx].setEnabled(True)
                    return
                recorded[idx] = samples
                rec_buttons[idx].setText(f"🎙️ {idx + 1}번 문장 다시 녹음")
                rec_buttons[idx].setEnabled(True)
                rec_labels[idx].setText(f"녹음 완료 ({dur:.1f}초)")
                btn_vid_save.setEnabled(all(r is not None for r in recorded))

            for i, sentence in enumerate(sentences):
                slbl = QLabel(f"{i + 1}. {sentence}")
                slbl.setWordWrap(True)
                slbl.setStyleSheet("font-weight:bold; color:#1F2937;")
                elay.addWidget(slbl)
                srow = QHBoxLayout()
                rbtn = QPushButton(f"🎙️ {i + 1}번 문장 녹음")
                rlbl = QLabel("녹음 안 됨")
                rlbl.setStyleSheet("color:#6B7280; font-size:11px;")
                rbtn.clicked.connect(lambda _checked=False, idx=i: _record_one(idx))
                srow.addWidget(rbtn)
                srow.addWidget(rlbl, 1)
                elay.addLayout(srow)
                rec_labels.append(rlbl)
                rec_buttons.append(rbtn)

            def _save_voice_id_profile():
                ok, msg = controller.register_voice_id([r for r in recorded if r is not None])
                if ok:
                    _refresh_voice_id_status()
                    cb_voice_id.setChecked(True)
                QMessageBox.information(edlg, "Voice ID 등록", msg)
                if ok:
                    edlg.accept()

            btn_vid_save.clicked.connect(_save_voice_id_profile)
            close_row = QHBoxLayout()
            close_row.addStretch(1)
            close_row.addWidget(btn_vid_save)
            btn_vid_close = QPushButton("닫기")
            btn_vid_close.clicked.connect(edlg.reject)
            close_row.addWidget(btn_vid_close)
            elay.addLayout(close_row)
            _show_app_dialog(edlg, "voice_enroll")

        def _delete_voice_id_profile():
            _ok, msg = controller.delete_voice_id_profile()
            _refresh_voice_id_status()
            QMessageBox.information(dlg, "Voice ID 프로필", msg)

        btn_voice_id_enroll.clicked.connect(_open_voice_id_enroll)
        btn_voice_id_delete.clicked.connect(_delete_voice_id_profile)
        _refresh_voice_id_status()

        wake_form.addRow(cb_wake_en)
        wake_form.addRow("입력 장치", cmb_wake_device)
        wake_form.addRow(lbl_wake_device_warn)
        wake_form.addRow("입력 레벨", bar_wake_level)
        wake_form.addRow("호출어 진단", lbl_wake_diag)
        wake_form.addRow("호출어 (쉼표 구분)", ed_wake_phrases)
        wake_form.addRow("자동 숨김 (초)", ed_wake_hide)
        wake_form.addRow("응답 멘트 (한 줄에 하나)", ed_wake_ack)
        wake_form.addRow("STT 백엔드", cmb_wake_stt)
        wake_form.addRow(cb_voice_id)
        wake_form.addRow("Voice ID 임계값", row_voice_id_thresh)
        wake_form.addRow("Voice ID 프로필", lbl_voice_id_status)
        wake_form.addRow(row_voice_id_btns)
        wake_form.addRow(lbl_voice_id_guide)
        wake_form.addRow(lbl_wake_note)
        tabs.addTab(wake_tab, "음성 호출")

        wake_diag_timer = QTimer(dlg)
        wake_diag_timer.setInterval(150)

        def _refresh_wake_diag():
            listener = controller.wake_listener
            diag_fn = getattr(listener, "diagnostics", None)
            if not callable(diag_fn):
                bar_wake_level.setValue(0)
                lbl_wake_diag.setText(format_input_diagnostics(0, "", [], running=False))
                return
            try:
                diag = diag_fn()
            except Exception:
                return
            level = max(0, min(100, int(diag.get("level", 0) or 0)))
            bar_wake_level.setValue(level)
            active = str(diag.get("active_device") or "").strip()
            if not active:
                requested = str(cmb_wake_device.currentData() or "").strip()
                active, _fell = resolve_input_device_name(requested, devices_now)
                active = active or requested
            lbl_wake_diag.setText(
                format_input_diagnostics(
                    level,
                    active,
                    diag.get("recent") or [],
                    running=bool(diag.get("running")),
                    stt_name=str(diag.get("stt") or ""),
                )
            )

        wake_diag_timer.timeout.connect(_refresh_wake_diag)
        wake_diag_timer.start()
        dlg.finished.connect(lambda _result: wake_diag_timer.stop())
        _refresh_wake_diag()

        root_lay.addWidget(tabs, 1)

        btn_save = QPushButton("저장 및 적용")
        btn_cancel = QPushButton("취소")
        btns = QHBoxLayout()
        btns.addStretch(1)
        btns.addWidget(btn_save)
        btns.addWidget(btn_cancel)
        root_lay.addLayout(btns)

        def _do_save():
            try:
                t_raw = float(ed_temp.text().strip() or "1")
                t_val: float | int = int(t_raw) if t_raw.is_integer() else t_raw
            except ValueError:
                QMessageBox.warning(dlg, "입력 오류", "temperature는 숫자로 입력하세요.")
                return
            try:
                wake_hide_val = float(ed_wake_hide.text().strip() or "15")
                if wake_hide_val < 1:
                    raise ValueError
            except ValueError:
                QMessageBox.warning(dlg, "입력 오류", "자동 숨김 시간은 1 이상의 숫자(초)로 입력하세요.")
                return
            try:
                voice_id_thr_val = clamp_threshold(float(ed_voice_id_thresh.text().strip() or "0.70"))
            except ValueError:
                QMessageBox.warning(dlg, "입력 오류", "Voice ID 임계값은 0.30~0.98 사이 숫자로 입력하세요.")
                return
            wake_phrases = [p.strip() for p in ed_wake_phrases.text().split(",") if p.strip()]
            wake_acks = [line.strip() for line in ed_wake_ack.toPlainText().splitlines() if line.strip()]
            new_st = TraySettings(
                voice_enabled=cb_voice.isChecked(),
                gpt_sovits_enabled=cb_gs.isChecked(),
                server_auto_start=cb_auto.isChecked(),
                server_install_dir=ed_dir.text().strip(),
                server_python_exe=ed_py.text().strip() or "runtime/python.exe",
                server_yaml=ed_yaml.text().strip() or "GPT_SoVITS/configs/tts_infer.yaml",
                sovits_weights_path=ed_pth.text().strip(),
                gpt_weights_path=ed_ckpt.text().strip(),
                ref_audio_path=ed_ref.text().strip() or "assets/18_ref_cut.wav",
                text_split_method=cmb_split.currentText(),
                temperature=t_val,
                auto_play=cb_play.isChecked(),
                updater_enabled=cb_upd_en.isChecked(),
                updater_manifest_url=ed_upd_url.text().strip(),
                updater_auto_apply=cb_upd_auto.isChecked(),
                progress_enabled=cb_progress.isChecked(),
                ollama_host=ed_ollama_host.text().strip() or "http://127.0.0.1:11434",
                ollama_model=ed_ollama_model.text().strip() or "qwen2.5:7b",
                hybrid_enabled=cb_hybrid.isChecked(),
                concise_mode=cb_concise.isChecked(),
                fallback_api_enabled=cb_fb_en.isChecked(),
                fallback_api_base_url=(
                    ed_fb_url.text().strip() or "https://generativelanguage.googleapis.com/v1beta/openai"
                ),
                fallback_api_model=ed_fb_model.text().strip() or "gemini-3.5-flash-lite",
                fallback_api_key_env=ed_fb_env.text().strip() or "GEMINI_API_KEY",
                wake_word_enabled=cb_wake_en.isChecked(),
                wake_word_phrases=wake_phrases,
                wake_word_stt_backend=cmb_wake_stt.currentText(),
                wake_word_auto_hide_sec=wake_hide_val,
                wake_word_ack_phrases=wake_acks,
                wake_word_input_device=str(cmb_wake_device.currentData() or "").strip(),
                voice_id_enabled=cb_voice_id.isChecked(),
                voice_id_threshold=voice_id_thr_val,
            )
            saved = save_tray_settings(controller.base_dir, new_st)
            controller.reload_config()
            controller.progress.set_enabled(bool(new_st.progress_enabled))
            _, wmsg = controller.apply_settings_weights(new_st)
            act_wake_toggle.setChecked(bool(controller.wake_config.enabled))
            _start_wake_runtime(notify_missing=True)
            _refresh_status_views()
            _refresh_server_status()
            QMessageBox.information(dlg, "저장 완료", f"설정을 저장하고 즉시 반영했습니다.\n{saved}\n\n가중치 적용: {wmsg}")
            dlg.accept()

        btn_save.clicked.connect(_do_save)
        btn_cancel.clicked.connect(dlg.reject)
        _show_app_dialog(dlg, "settings")

    # 환경 점검 창
    def _open_env_check():
        dlg = QDialog()
        dlg.setWindowTitle(f"환경 점검 (aki-agent v{controller.app_version})")
        dlg.resize(650, 460)
        lay = QVBoxLayout(dlg)
        out = QPlainTextEdit()
        out.setReadOnly(True)
        out.setPlainText(controller.run_env_check())
        lay.addWidget(out)
        btn = QPushButton("닫기")
        btn.clicked.connect(dlg.accept)
        lay.addWidget(btn)
        _show_app_dialog(dlg, "env_check")

    def _voice_test():
        def _worker():
            try:
                msg = controller.test_voice()
            except Exception as exc:
                msg = f"목소리 테스트 실패: {exc}"
            bridge.notify.emit("aki-agent 목소리 테스트", msg)

        threading.Thread(target=_worker, daemon=True).start()

    bridge.notify.connect(lambda t, m: (_refresh_status_views(), tray.showMessage(t, m, icon, 5000)))
    bridge.server_ready.connect(
        lambda m: (_refresh_status_views(), tray.showMessage(f"aki-agent v{controller.app_version}", m, icon, 5000))
    )
    bridge.update_found.connect(_on_update_found)
    bridge.update_done.connect(_on_update_done)

    # v1.13.0: 디코 대리 모드 런타임(흘려듣기 리스너 ↔ 엔진 ↔ VB-Cable 송출) · 나전칠기 HUD 액션
    discord_rt: dict[str, Any] = {"listener": None, "stt_status": "", "last_error": ""}
    # v1.20.0: 디코 대리 모드 전용 두뇌 캐시(기억 분리·샌드박스 도구)
    proxy_rt: dict[str, Any] = {"brain": None}

    def _stop_discord_proxy_runtime():
        listener = discord_rt.get("listener")
        discord_rt["listener"] = None
        if listener is not None:
            try:
                listener.stop()
            except Exception:  # noqa: BLE001
                pass

    def _proxy_brain() -> Any:
        """v1.20.0: 디코 대리 모드 전용 두뇌(친구들과의 대화 用).

        - 기억을 `memory/discord_proxy/`로 **분리**한다 — 친구들과의 잡담이 하연님 개인 대화기록에 섞이지 않고,
          반대로 하연님의 사적인 최근 대화가 친구에게 프롬프트로 새어 나가지 않는다.
        - 장기 기억(memory_store)·PC 조작(Skydive)·즉답 라우터·외부 유료 API는 끗다(무료 로컬 Ollama만 사용).
        - 도구는 샌드박스 레지스트리로 감싸 무해한 조회 도구만 실행된다.
        """
        brain_cached = proxy_rt.get("brain")
        if brain_cached is not None:
            return brain_cached
        from aki_agent.brain import Brain, DailyCostTracker, LocalMemory
        from aki_agent.discord_proxy import PROXY_SYSTEM_NOTE_KO, SandboxedToolRegistry

        cfg = controller.cfg
        memory = LocalMemory(
            memory_dir=cfg.memory_dir / "discord_proxy",
            max_history=int(cfg.brain.get("max_history_messages", 20)),
            auto_summarize_after=int(cfg.brain.get("auto_summarize_after", 16)),
        )
        brain_cfg = dict(cfg.brain or {})
        fb = dict(brain_cfg.get("fallback_api") or {})
        fb["enabled"] = False  # 친구 질문으로 유료 API를 쓰지 않는다.
        brain_cfg["fallback_api"] = fb
        tracker = DailyCostTracker(cfg.api_usage_file, float(fb.get("daily_cost_limit_usd", 0.5) or 0.5))
        persona = dict(cfg.persona or {})
        notes = list(persona.get("system_prompt_notes") or [])
        notes.append(PROXY_SYSTEM_NOTE_KO)
        persona["system_prompt_notes"] = notes
        inner_registry = None
        try:
            from aki_agent.tool_loop import build_assistant_tool_registry

            inner_registry = build_assistant_tool_registry(
                cfg,
                base_dir=cfg.base_dir,
                stats_provider=getattr(controller, "_stats_provider", None),
            )
        except Exception as exc:  # noqa: BLE001 - 레지스트리 생성 실패해도 대화는 된다(도구만 없음)
            logger.warning("[디코 대리] 도구 레지스트리 생성 실패: %s", exc)
        engine = controller.discord_proxy_engine()
        brain = Brain(
            brain_cfg,
            persona,
            memory,
            tracker,
            skydive_handler=None,
            tool_registry=SandboxedToolRegistry(
                inner_registry,
                on_block=lambda name, _reason: engine.handle_tool_call(name),
            ),
            approval_queue=None,
            memory_store=None,
            persona_tone=getattr(cfg, "persona_tone", "default"),
        )
        brain._instant_router = None
        proxy_rt["brain"] = brain
        return brain

    def _proxy_chat(prompt: str) -> str:
        """디코 대리 모드 대화 — 대화 전용 샌드박스(파일·셸·파일럿·브라우저·업데이트 도구 하드 차단)."""
        try:
            brain = _proxy_brain()
            reply = brain.chat(prompt)
            return str(getattr(reply, "text", "") or "")
        except Exception as exc:  # noqa: BLE001 - 대화 실패가 대리 모드를 멈추게 하지 않는다
            discord_rt["last_error"] = f"대리 모드 대화 실패: {exc}"
            logger.warning("[디코 대리] 대화 실패: %s", exc)
            return ""

    def _proxy_speak(text: str) -> bool:
        """TTS(v3) → VB-Cable 가상 마이크(CABLE Input) 출력 장치로 송출. 에코 방지를 위해 캡처를 잠시 멈춘다."""
        from aki_agent.discord_proxy import play_wav_to_output_device

        engine = controller.discord_proxy_engine()
        speak_dev = str(engine.status().get("speak_device") or "").strip()
        if not speak_dev:
            return False
        listener = discord_rt.get("listener")
        pause = getattr(listener, "pause", None)
        resume = getattr(listener, "resume", None)
        if callable(pause):
            try:
                pause()
            except Exception:  # noqa: BLE001
                pass
        try:
            if not bool(controller.cfg.voice.get("enabled", True)):
                return False
            voice = controller._voice_factory(controller.cfg)
            res = voice.speak(text, play=False)
            out = str(getattr(res, "output_path", "") or "")
            if not out or not Path(out).exists():
                return False
            ok, _msg = play_wav_to_output_device(out, speak_dev)
            return bool(ok)
        except Exception as exc:  # noqa: BLE001 - 송출 실패가 대리 모드를 멈추게 하지 않는다
            discord_rt["last_error"] = f"TTS 송출 실패: {exc}"
            logger.warning("[디코 대리] TTS 송출 실패: %s", exc)
            return False
        finally:
            if callable(resume):
                try:
                    resume(0.25)
                except Exception:  # noqa: BLE001
                    pass

    def _start_discord_proxy_runtime():
        """디코 대리 모드 ON: 엔진 콜백 연결 + '아키야' 전용 흘려듣기 리스너 시작(장치 준비 시)."""
        from aki_agent.discord_proxy import DiscordProxyConfig, build_discord_proxy_wake_config

        _stop_discord_proxy_runtime()
        engine = controller.discord_proxy_engine()
        engine._chat_fn = _proxy_chat
        engine._speak_fn = _proxy_speak
        status = engine.status()
        if not status.get("enabled"):
            return
        if status.get("state") == "device_missing":
            return
        listen_dev = str(status.get("listen_device") or "")
        pcfg = DiscordProxyConfig.from_agent(controller.cfg)
        wcfg = build_discord_proxy_wake_config(controller.wake_config, pcfg, listen_device=listen_dev)
        stt_backend, stt_status = build_stt_backend(wcfg)
        discord_rt["stt_status"] = stt_status
        if stt_backend is None:
            discord_rt["last_error"] = stt_status
            return

        def _on_proxy_result(text: str, _phrase: Any = None) -> None:
            engine.handle_transcript(text)

        listener = WakeWordListener(wcfg, on_result=_on_proxy_result, stt_backend=stt_backend, stt_status=stt_status)
        ok, msg = listener.start()
        if ok:
            discord_rt["listener"] = listener
        else:
            discord_rt["last_error"] = str(msg)

    def _restart_discord_runtime() -> None:
        """설정(호출어·이름·자리비움)을 바꾼 뒤 리스너를 다시 시작해 즉시 반영한다."""
        try:
            engine = controller.discord_proxy_engine()
            if engine.status().get("enabled"):
                _start_discord_proxy_runtime()
        except Exception as exc:  # noqa: BLE001 - 재시작 실패가 HUD를 깨면 안 된다
            logger.warning("[디코 대리] 리스너 재시작 실패: %s", exc)

    def _discord_routing_report() -> dict[str, Any]:
        """v1.20.0: 디코 오디오 라우팅 점검(디스코드 클라이언트는 건드리지 않는다)."""
        from aki_agent.audio_routing import detect_routing, format_routing_report_ko

        try:
            devices = controller.refresh_discord_devices()
        except Exception as exc:  # noqa: BLE001
            devices = {"inputs": [], "outputs": [], "error": str(exc)}
        report = detect_routing(devices)
        report["text"] = format_routing_report_ko(report)
        return report

    def _open_discord_settings_dialog():
        """v1.20.0: 디코 대리 모드 세부 설정 창 — 부르는 이름(닉네임) 추가·삭제, 자리비움 안내, 연속 대화."""
        from aki_agent.discord_proxy import (
            DEFAULT_AWAY_REPLY,
            DEFAULT_FOLLOW_UP_MAX,
            DEFAULT_FOLLOW_UP_SEC,
            DEFAULT_OWNER_DISPLAY_NAME,
            DEFAULT_OWNER_NICKNAMES,
            normalize_nicknames,
        )

        status = controller.discord_proxy_status()
        dlg = QDialog()
        dlg.setWindowTitle("디코 대리 모드 세부 설정 (슈퍼 대리 모드)")
        dlg.resize(620, 620)
        lay = QVBoxLayout(dlg)
        guide = QLabel(
            "디스코드 음성 통화에서 아키가 대신 자리를 지킬 때의 설정이에요.\n"
            "· '아키야'라고 부르면 지금처럼 수다·간단한 조회로 답해요.\n"
            "· 아래 이름을 부르면(예: 희연아) 하연님이 자리를 비웠다고 대신 알려 줘요.\n"
            "· 디스코드 클라이언트·설정 파일은 전혀 건드리지 않아요."
        )
        guide.setWordWrap(True)
        lay.addWidget(guide)

        city_row = QHBoxLayout()
        city_row.addWidget(QLabel("표시 이름"))
        name_edit = QLineEdit(str(status.get("owner_display_name") or DEFAULT_OWNER_DISPLAY_NAME))
        name_edit.setMaxLength(16)
        name_edit.setObjectName("hudLineEdit")
        city_row.addWidget(name_edit, 1)
        lay.addLayout(city_row)

        chk_owner = QCheckBox("하연님 이름을 부를 때도 반응해요 (이름 호출어)")
        chk_owner.setChecked(bool(status.get("owner_wake_enabled", True)))
        lay.addWidget(chk_owner)

        lay.addWidget(QLabel("부르는 이름 목록 (서버 닉네임을 자유롭게 추가·삭제)"))
        name_list = QListWidget()
        name_list.setObjectName("hudList")
        name_list.setMinimumHeight(110)
        for item in normalize_nicknames(status.get("owner_nicknames") or list(DEFAULT_OWNER_NICKNAMES)):
            name_list.addItem(item)
        lay.addWidget(name_list)

        add_row = QHBoxLayout()
        nick_edit = QLineEdit()
        nick_edit.setPlaceholderText("예: 희연, 하연, 김하연")
        nick_edit.setMaxLength(16)
        nick_edit.setObjectName("hudLineEdit")
        btn_add = QPushButton("추가")
        btn_del = QPushButton("선택 삭제")

        def _add_nick() -> None:
            added = normalize_nicknames([nick_edit.text()])
            if not added:
                return
            existing = {name_list.item(i).text() for i in range(name_list.count())}
            if added[0] in existing:
                nick_edit.clear()
                return
            name_list.addItem(added[0])
            nick_edit.clear()

        def _del_nick() -> None:
            row = name_list.currentRow()
            if row >= 0:
                name_list.takeItem(row)

        btn_add.clicked.connect(_add_nick)
        btn_del.clicked.connect(_del_nick)
        add_row.addWidget(nick_edit, 1)
        add_row.addWidget(btn_add)
        add_row.addWidget(btn_del)
        lay.addLayout(add_row)

        chk_away = QCheckBox("이름을 부르면 자리비움이라고 대신 알려 줘요")
        chk_away.setChecked(bool(status.get("away_mode", True)))
        lay.addWidget(chk_away)

        lay.addWidget(QLabel("자리비움 안내 문구 ('{owner}'는 위 표시 이름으로 바뀔어요)"))
        away_edit = QLineEdit(str(status.get("away_reply") or DEFAULT_AWAY_REPLY))
        away_edit.setObjectName("hudLineEdit")
        away_edit.setMaxLength(200)
        lay.addWidget(away_edit)

        follow_row = QHBoxLayout()
        follow_row.addWidget(QLabel("연속 대화(호출어 없이 이어서))"))
        follow_sec = QSpinBox()
        follow_sec.setRange(0, 120)
        follow_sec.setSuffix("초")
        follow_sec.setValue(int(status.get("follow_up_sec", DEFAULT_FOLLOW_UP_SEC) or 0))
        follow_max = QSpinBox()
        follow_max.setRange(0, 10)
        follow_max.setSuffix("회")
        follow_max.setValue(int(status.get("follow_up_max", DEFAULT_FOLLOW_UP_MAX) or 0))
        follow_row.addWidget(follow_sec)
        follow_row.addWidget(follow_max)
        follow_row.addStretch(1)
        lay.addLayout(follow_row)
        tip = QLabel("0초 또는 0회로 두면 호출어를 부를 때만 답해요.")
        tip.setObjectName("hintLabel")
        tip.setWordWrap(True)
        lay.addWidget(tip)

        route_label = QLabel("")
        route_label.setObjectName("hintLabel")
        route_label.setWordWrap(True)
        lay.addWidget(route_label)

        def _show_routing() -> None:
            report = _discord_routing_report()
            route_label.setText(str(report.get("text") or ""))

        btn_route = QPushButton("🎧 디코 장치 점검 (1회 설정 안내)")
        btn_route.clicked.connect(_show_routing)

        def _save() -> None:
            names = [name_list.item(i).text() for i in range(name_list.count())]
            try:
                controller.update_discord_proxy_settings(
                    owner_wake_enabled=bool(chk_owner.isChecked()),
                    owner_nicknames=names,
                    owner_display_name=name_edit.text().strip() or DEFAULT_OWNER_DISPLAY_NAME,
                    away_mode=bool(chk_away.isChecked()),
                    away_reply=away_edit.text().strip() or DEFAULT_AWAY_REPLY,
                    follow_up_sec=int(follow_sec.value()),
                    follow_up_max=int(follow_max.value()),
                )
            except Exception as exc:  # noqa: BLE001 - 저장 오류는 창에 그대로 알린다
                QMessageBox.warning(dlg, "저장 실패", f"설정을 저장하지 못했어요: {exc}")
                return
            proxy_rt["brain"] = None  # 지침·설정이 바뀌었으니 다음 발화부터 새로 만든다
            _restart_discord_runtime()
            route_label.setText("저장했어요. 다음 발화부터 적용돼요.")

        btn_row = QHBoxLayout()
        btn_row.addWidget(btn_route)
        btn_row.addStretch(1)
        btn_save = QPushButton("저장")
        btn_save.clicked.connect(_save)
        btn_close = QPushButton("닫기")
        btn_close.clicked.connect(dlg.reject)
        btn_row.addWidget(btn_save)
        btn_row.addWidget(btn_close)
        lay.addLayout(btn_row)
        _show_app_dialog(dlg, "discord_settings")

    def _open_voice_enroll_dialog():
        """v1.13.0: HUD 음성 탭에서 여는 독립 Voice ID 3문장 등록 창."""
        sentences = list(VoiceIdConfig.from_agent(controller.cfg).enroll_sentences or DEFAULT_ENROLL_SENTENCES)[:3]
        edlg = QDialog()
        edlg.setWindowTitle("내 목소리 3문장 등록 (Voice ID)")
        edlg.resize(560, 440)
        elay = QVBoxLayout(edlg)
        guide = QLabel(
            "조용한 곳에서 평소 '아키야'라고 부르는 목소리로 각 문장을 읽고 녹음 버튼을 누르세요.\n"
            "문장마다 최대 6초까지 녹음하고, 말을 마치고 1초 조용하면 자동으로 멈춥니다. "
            "원본 음성은 저장하지 않고 특징 벡터만 저장해요."
        )
        guide.setWordWrap(True)
        elay.addWidget(guide)
        rec_labels: list[QLabel] = []
        rec_buttons: list[QPushButton] = []
        recorded: list[list[int] | None] = [None, None, None]
        btn_save = QPushButton("등록 저장")
        btn_save.setEnabled(False)
        dev_name = str(controller.wake_config.input_device or "").strip()

        def _record_one(idx: int):
            rec_buttons[idx].setEnabled(False)
            rec_labels[idx].setText("녹음 중… 문장을 읽어 주세요 (최대 6초)")
            QApplication.processEvents()
            try:
                samples = record_voice_samples_sync(dev_name, max_sec=6.0, silence_sec=1.0)
            except Exception as exc:  # noqa: BLE001
                rec_labels[idx].setText(f"녹음 실패: {exc}")
                rec_buttons[idx].setEnabled(True)
                return
            dur = len(samples) / float(SAMPLE_RATE)
            if len(samples) < int(DEFAULT_MIN_DURATION_SEC * SAMPLE_RATE):
                rec_labels[idx].setText(f"녹음이 너무 짧아요({dur:.1f}초) — 다시 녹음해 주세요")
                rec_buttons[idx].setEnabled(True)
                return
            recorded[idx] = samples
            rec_buttons[idx].setText(f"🎙️ {idx + 1}번 문장 다시 녹음")
            rec_buttons[idx].setEnabled(True)
            rec_labels[idx].setText(f"녹음 완료 ({dur:.1f}초)")
            btn_save.setEnabled(all(r is not None for r in recorded))

        for i, sentence in enumerate(sentences):
            slbl = QLabel(f"{i + 1}. {sentence}")
            slbl.setWordWrap(True)
            elay.addWidget(slbl)
            srow = QHBoxLayout()
            rbtn = QPushButton(f"🎙️ {i + 1}번 문장 녹음")
            rlbl = QLabel("녹음 안 됨")
            rbtn.clicked.connect(lambda _checked=False, idx=i: _record_one(idx))
            srow.addWidget(rbtn)
            srow.addWidget(rlbl, 1)
            elay.addLayout(srow)
            rec_labels.append(rlbl)
            rec_buttons.append(rbtn)

        def _save_profile():
            ok, msg = controller.register_voice_id([r for r in recorded if r is not None])
            QMessageBox.information(edlg, "Voice ID 등록", msg)
            if ok:
                edlg.accept()

        btn_save.clicked.connect(_save_profile)
        crow = QHBoxLayout()
        crow.addStretch(1)
        crow.addWidget(btn_save)
        btn_close = QPushButton("닫기")
        btn_close.clicked.connect(edlg.reject)
        crow.addWidget(btn_close)
        elay.addLayout(crow)
        # v1.18.1: 모달 exec() 대신 비모달·최상단으로 띄운다 — HUD/오브를 막지 않고 위에 표시
        _show_app_dialog(edlg, "voice_enroll")

    def _hud_actions() -> dict[str, Any]:
        """v1.13.0: 나전칠기 HUD 5개 탭 액션 콜백 묶음."""

        def _discord_toggle(enabled: bool) -> dict[str, Any]:
            controller.set_discord_proxy_enabled(bool(enabled))
            if enabled:
                _start_discord_proxy_runtime()
            else:
                _stop_discord_proxy_runtime()
            return controller.discord_proxy_status()

        # v1.20.0: 세부 설정 창(부르는 이름·자리비움 안내) + 디코 장치 점검
        def _open_discord_settings() -> dict[str, Any]:
            _open_discord_settings_dialog()
            return controller.discord_proxy_status()

        def _discord_routing() -> dict[str, Any]:
            return _discord_routing_report()

        def _discord_devices() -> dict[str, Any]:
            return controller.refresh_discord_devices()

        def _set_discord_devices(listen_device: str = "", speak_device: str = "") -> dict[str, Any]:
            controller.update_discord_proxy_settings(
                listen_device=str(listen_device or ""), speak_device=str(speak_device or "")
            )
            controller.refresh_discord_devices()
            engine = controller.discord_proxy_engine()
            engine.probe_devices()
            if engine.status().get("enabled"):
                _start_discord_proxy_runtime()
            return controller.discord_proxy_status()

        def _mic_devices() -> list[dict[str, Any]]:
            try:
                devs = list_audio_input_devices()
            except Exception:  # noqa: BLE001
                devs = []
            out: list[dict[str, Any]] = []
            for d in devs:
                name = str(getattr(d, "name", "") or "")
                if not name:
                    continue
                out.append(
                    {
                        "name": name,
                        "is_virtual": bool(is_virtual_mic_name(name)),
                        "is_loopback": bool(getattr(d, "is_loopback", False) or loopback_device_warning(name)),
                    }
                )
            return out

        def _select_mic(name: str) -> dict[str, Any]:
            res = controller.set_wake_input_device(name)
            try:
                _start_wake_runtime()
            except Exception as exc:  # noqa: BLE001
                return {"ok": True, "message": f"{res.get('message', '')} (호출어 재시작 실패: {exc})"}
            return res

        def _restart_wake() -> dict[str, Any]:
            if controller.wake_muted:
                # 수음 중지 상태에서 '호출어 재시작'은 = 마이크 다시 켜기
                return controller.set_wake_muted(False)
            _start_wake_runtime()
            msg = str(controller.last_wake_status or "호출어를 다시 시작했어요.")
            return {"ok": not msg.startswith("[WARN]"), "message": msg}

        def _set_mic_muted(muted: bool) -> dict[str, Any]:
            """v1.19.6: HUD·폰 리모컨 공통 마이크 수음 중지/재개."""
            return controller.set_wake_muted(bool(muted))

        def _open_voice_enroll() -> dict[str, Any]:
            _open_voice_enroll_dialog()
            return {"ok": True, "message": "내 목소리 3문장 등록 창을 열었어요."}

        def _switch_model(name: str) -> dict[str, Any]:
            ok, msg = controller.switch_ollama_model(name)
            return {"ok": bool(ok), "message": msg}

        def _reset_widget_position() -> dict[str, Any]:
            _on_mini_position_reset()
            mini = mini_rt.get("widget")
            if mini is not None:
                try:
                    mini.reset_position()
                except Exception:  # noqa: BLE001
                    pass
            return {"ok": True, "message": "미니 위젯을 화면 위 가운데로 되돌렸어요."}

        def _check_update() -> dict[str, Any]:
            try:
                upd, msg = controller.check_update_detailed()
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "message": f"업데이트 확인 실패: {exc}"}
            if upd is not None and bool(getattr(upd, "has_update", False)):
                return {
                    "ok": True,
                    "has_update": True,
                    "latest_version": str(upd.latest_version),
                    "current_version": str(upd.current_version or controller.app_version),
                    "message": msg,
                    "notes": str(getattr(upd, "release_notes", "") or "")[:1500],
                }
            return {
                "ok": True,
                "has_update": False,
                "latest_version": "",
                "current_version": controller.app_version,
                "message": msg,
                "notes": "",
            }

        def _perform_update() -> dict[str, Any]:
            try:
                upd, msg = controller.check_update_detailed()
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "message": f"업데이트 확인 실패: {exc}"}
            if upd is None or not bool(getattr(upd, "has_update", False)):
                return {"ok": True, "message": msg or "이미 최신 버전입니다."}
            res = controller.perform_update_now(upd)
            if not isinstance(res, dict):
                res = {}
            return {
                "ok": not bool(res.get("error")),
                "message": str(res.get("message") or "업데이트를 준비했어요."),
                "mode": str(res.get("mode", "")),
            }

        def _open_factory() -> dict[str, Any]:
            """v1.14.0: 🧩 새 에이전트 만들기 (Factory) — 5단계 생성 마법사를 연다."""
            win = _get_factory_window()
            win.show_and_raise()
            return {"ok": True, "message": "에이전트 팩토리를 열었어요."}

        def _copy_remote_pairing() -> dict[str, Any]:
            """v1.15.0: 폰 리모컨 주소·페어링 토큰을 클립보드에 복사한다."""
            _ok, clip_text, notice = controller.remote_pairing_clipboard_text()
            cb_obj = QApplication.clipboard()
            if cb_obj is not None:
                cb_obj.setText(clip_text)
            return {"ok": True, "message": notice}

        def _decide_approval(action_id: str, decision: str) -> dict[str, Any]:
            res = controller.decide_approval(str(action_id or ""), str(decision or ""), source="hud")
            return res if isinstance(res, dict) else {"ok": False, "message": "승인 처리 결과를 받지 못했어요."}

        return {
            "discord_toggle": _discord_toggle,
            "open_discord_settings": _open_discord_settings,
            "discord_routing": _discord_routing,
            "discord_devices": _discord_devices,
            "set_discord_devices": _set_discord_devices,
            "mic_devices": _mic_devices,
            "select_mic_device": _select_mic,
            "restart_wake": _restart_wake,
            "set_mic_muted": _set_mic_muted,
            "open_voice_enroll": _open_voice_enroll,
            "switch_model": _switch_model,
            "set_browser_backend": controller.set_browser_backend,
            "reset_widget_position": _reset_widget_position,
            "set_concise_mode": controller.set_concise_mode,
            "set_persona_tone": controller.set_persona_tone,
            "set_voice_output_volume": controller.set_voice_output_volume,
            "check_update": _check_update,
            "perform_update": _perform_update,
            "decide_approval": _decide_approval,
            "open_factory": _open_factory,
            "copy_remote_pairing": _copy_remote_pairing,
        }

    # v1.14.0: Agent Factory 5단계 에이전트 생성 마법사 (트레이 `🧩 새 에이전트 만들기 (Factory)`)
    def _get_factory_window():
        win = factory_rt.get("window")
        if win is None:
            try:
                from aki_agent.factory_window import create_factory_window

                win = create_factory_window(
                    base_dir=controller.base_dir,
                    output_dir=default_factory_output_dir(controller.base_dir),
                    template_dir=controller.base_dir,
                )
            except Exception:  # noqa: BLE001
                # base_dir에 템플릿이 없으면 패키지에 번들된 템플릿으로 폴백한다.
                from aki_agent.factory_window import create_factory_window

                win = create_factory_window(base_dir=controller.base_dir)
            factory_rt["window"] = win
        return win

    def _open_factory():
        win = _get_factory_window()
        win.show_and_raise()

    # v1.4.0: 울트론형 HUD 미니 상태창 (트레이 `📊 HUD 상태창`으로 열고 닫기, 보이스 전용)
    # v1.13.0: 나전칠기 홀로그램 통합 HUD (5탭 사이드 레일 · 전신 로비 · 디코 대리 모드)
    def _get_hud_window():
        hud = hud_rt.get("window")
        if hud is None:
            try:
                controller.refresh_discord_devices()
            except Exception:  # noqa: BLE001
                pass
            hud_cfg_now = controller.hud_settings()
            hud = create_hud_window(
                controller.hud_snapshot,
                refresh_ms=1500,
                on_emergency_stop=lambda: controller.emergency_stop_pilot("manual_stop"),
                actions=_hud_actions(),
                avatar_path=str(hud_cfg_now.get("avatar_path", "") or ""),
                base_dir=controller.base_dir,
                persona_tone=controller.cfg.persona_tone,
            )
            hud.visibility_changed.connect(lambda vis: act_hud.setChecked(bool(vis)))
            hud_rt["window"] = hud
        return hud

    def _on_toggle_hud(checked: bool | None = None):
        hud = _get_hud_window()
        if hud.isVisible():
            hud.close()
            visible = False
        else:
            # 현재 외형 상태·스냅샷을 바로 반영한 뒤 보여 준다.
            try:
                hud.apply_appearance_state(controller.appearance_bridge.last_state)
            except Exception:
                pass
            hud.show_and_raise()
            visible = True
        act_hud.setChecked(bool(visible))

    # v1.11.0: 작업표시줄 시계 위 투명 미니 위젯 (트레이 `🧸 미니 위젯 표시`, 보이스 전용)
    def _on_mini_always_on_top(enabled: bool):
        try:
            controller.update_hud_settings(always_on_top=bool(enabled))
        except Exception:
            pass

    def _on_mini_click_through(enabled: bool):
        try:
            controller.update_hud_settings(click_through=bool(enabled))
        except Exception:
            pass

    def _on_mini_moved(x: int, y: int):
        try:
            controller.update_hud_settings(
                widget_x=int(x), widget_y=int(y), position_version=POSITION_VERSION
            )
        except Exception:
            pass

    def _on_mini_position_reset():
        """v1.12.1: 위젯 위치 초기화·레거시 우하단 좌표 이전 시 저장 좌표를 비우고 버전을 기록한다."""
        try:
            controller.update_hud_settings(
                clear_widget_position=True, position_version=POSITION_VERSION
            )
        except Exception:
            pass

    def _on_mini_hide():
        _hide_mini_widget()
        try:
            controller.update_hud_settings(mini_widget_enabled=False)
        except Exception:
            pass
        try:
            act_mini_widget.setChecked(False)
        except Exception:
            pass

    def _get_mini_widget():
        mini = mini_rt.get("widget")
        if mini is None:
            mini = create_mini_widget(
                config=controller.hud_settings(),
                base_dir=controller.base_dir,
                on_click=lambda: _on_toggle_hud(),
                on_open_approvals=lambda: _open_approvals(),
                pending_approvals=controller.pending_approval_count,
                on_toggle_always_on_top=_on_mini_always_on_top,
                on_toggle_click_through=_on_mini_click_through,
                on_hide=_on_mini_hide,
                on_position_changed=_on_mini_moved,
                on_position_reset=_on_mini_position_reset,
                # v1.19.6: 오브 우클릭 메뉴에서도 마이크 수음을 끌 수 있다.
                on_toggle_mic_muted=lambda muted: controller.set_wake_muted(bool(muted)),
                mic_muted=lambda: bool(controller.wake_muted),
            )
            mini.visibility_changed.connect(lambda vis: act_mini_widget.setChecked(bool(vis)))
            try:
                mini.apply_appearance_state(controller.appearance_bridge.last_state)
            except Exception:
                pass
            if _has_open_app_dialogs():
                try:
                    mini.set_topmost_paused(True)
                except Exception:
                    pass
            mini_rt["widget"] = mini
        return mini

    def _show_mini_widget():
        mini = _get_mini_widget()
        try:
            mini.apply_appearance_state(controller.appearance_bridge.last_state)
        except Exception:
            pass
        if not mini.isVisible():
            mini.show_widget()
        else:
            mini.raise_on_top()

    def _hide_mini_widget():
        mini = mini_rt.get("widget")
        if mini is not None:
            try:
                if mini.isVisible():
                    mini.hide_widget()
            except Exception:
                pass

    def _on_toggle_mini_widget(checked: bool):
        enabled = bool(checked)
        try:
            controller.update_hud_settings(mini_widget_enabled=enabled)
        except Exception:
            pass
        if enabled:
            _show_mini_widget()
        else:
            _hide_mini_widget()
        try:
            act_mini_widget.setChecked(enabled)
        except Exception:
            pass

    def _on_reset_mini_position():
        """v1.12.1: 트레이 `📍 위젯 위치 초기화 (화면 위 가운데)` — 저장 좌표를 지우고 위 가운데로."""
        mini = mini_rt.get("widget")
        if mini is not None:
            try:
                mini.reset_position()
                return
            except Exception:
                pass
        try:
            controller.update_hud_settings(
                clear_widget_position=True, position_version=POSITION_VERSION
            )
        except Exception:
            pass
        if bool(controller.hud_settings().get("mini_widget_enabled", True)):
            _show_mini_widget()

    menu = QMenu()
    act_wake_toggle = QAction('🎙️ "아키야" 음성 호출', menu)
    act_wake_toggle.setCheckable(True)
    act_wake_toggle.setChecked(bool(controller.wake_config.enabled))
    act_wake_open = QAction("🪟 아키 팝업 열기", menu)
    act_wake_test = QAction('🔊 "아키야" 호출 테스트', menu)
    # v1.19.6: 마이크 수음 중지/재개 — 어디서든 바로 끄고 켜는 항목(체크 = 수음 중지)
    act_mic_mute = QAction("🎙 마이크 수음 — 듣는 중", menu)
    act_mic_mute.setCheckable(True)
    act_mic_mute.setChecked(bool(controller.wake_muted))
    act_hud = QAction("📊 HUD 상태창", menu)
    act_hud.setCheckable(True)
    # v1.14.0: Agent Factory 5단계 에이전트 생성 마법사
    act_factory = QAction("🧩 새 에이전트 만들기 (Factory)", menu)
    # v1.15.0: 폰 아키 나전칠기 리모컨(Tailscale + PWA) 주소·페어링 토큰 복사
    act_remote_copy = QAction("📱 폰 리모컨 주소·토큰 복사", menu)
    # v1.11.0: 작업표시줄 시계 위 투명 미니 위젯 표시 토글(always_on_top 설정 연동)
    act_mini_widget = QAction("🧸 미니 위젯 표시", menu)
    act_mini_widget.setCheckable(True)
    act_mini_widget.setChecked(bool(controller.hud_settings().get("mini_widget_enabled", True)))
    # v1.12.1: 미니 위젯 위치 초기화(화면 위 가운데)
    act_mini_reset = QAction("📍 위젯 위치 초기화 (화면 위 가운데)", menu)
    # v1.5.0: Pilot 상태 표시 + 긴급 정지 액션(보이스 전용 — 텍스트 대화창 없음)
    act_pilot_state = QAction("🤖 파일럿: 대기", menu)
    act_pilot_state.setEnabled(False)
    act_pilot_stop = QAction("🛑 파일럿 긴급 정지", menu)
    # v1.10.0: 승인 대기 건수 + 다크 카드 다이얼로그(버튼 전용 — 텍스트 입력칸 없음)
    act_approvals = QAction(format_approval_menu_label(0), menu)
    act_test = QAction("목소리 테스트", menu)
    act_env = QAction("환경 점검", menu)
    act_upd = QAction("업데이트 확인", menu)
    ollama_menu = QMenu("🧠 Ollama 모델 전환", menu)
    act_cfg = QAction("설정", menu)
    act_quit = QAction("종료", menu)

    def _on_pick_ollama_runtime(model_name: str):
        ok, msg = controller.switch_ollama_model(model_name)
        _refresh_status_views()
        tray.showMessage("aki-agent Ollama 모델", msg, icon, 9000 if ok else 6000)

    def _refresh_ollama_menu():
        ollama_menu.clear()
        models, status = controller.list_ollama_models()
        current = controller.current_ollama_model()
        if models:
            for m in models:
                label = ("✓ " if m.name == current else "   ") + m.name
                if m.size_text:
                    label += f" ({m.size_text})"
                if needs_vram_warning(m):
                    label += " ⚠12GB"
                act_m = QAction(label, ollama_menu)
                act_m.setCheckable(True)
                act_m.setChecked(m.name == current)
                act_m.triggered.connect(lambda _checked=False, name=m.name: _on_pick_ollama_runtime(name))
                if needs_vram_warning(m):
                    act_m.setToolTip(vram_warning_ko(m))
                ollama_menu.addAction(act_m)
        else:
            act_none = QAction("Ollama에서 모델 목록을 읽을 수 없어요", ollama_menu)
            act_none.setEnabled(False)
            act_none.setToolTip(status)
            ollama_menu.addAction(act_none)
        ollama_menu.addSeparator()
        act_refresh = QAction("🔄 모델 목록 새로고침", ollama_menu)
        act_refresh.triggered.connect(_refresh_ollama_menu)
        ollama_menu.addAction(act_refresh)

    ollama_menu.aboutToShow.connect(_refresh_ollama_menu)

    def _on_toggle_wake(checked: bool):
        controller.set_wake_word_enabled(bool(checked))
        if checked and controller.wake_muted:
            # 음성 호출을 다시 켜는 명시적 동작이면 수음 중지도 같이 풀린다.
            controller.set_wake_muted(False)
        _start_wake_runtime(notify_missing=True)
        _refresh_status_views()

    def _on_toggle_mic_mute(checked: bool):
        """v1.19.6: 트레이 `🎙 마이크 수음` — 메뉴에서 바로 리스너를 멈추거나 다시 켠다."""
        res = controller.set_wake_muted(bool(checked))
        msg = str(res.get("message") or "")
        if msg:
            tray.showMessage("aki-agent 마이크 수음", msg, icon, 4000)
        _refresh_status_views()
        _sync_mic_menu()

    def _on_pilot_stop():
        """v1.5.0: 트레이 `🛑 파일럿 긴급 정지` — 실행 중인 Pilot을 즉시 중단시킨다."""
        controller.emergency_stop_pilot("manual_stop")
        tray.showMessage(
            "aki-agent 파일럿",
            "긴급 정지했습니다. 실행 중인 파일럿 화면 제어를 즉시 멈춥니다.",
            icon,
            4000,
        )
        _refresh_status_views()

    def _on_copy_remote_pairing():
        """v1.15.0: 트레이 `📱 폰 리모컨 주소·토큰 복사` — 주소/토큰을 클립보드에 복사하고 Tailscale 안내를 띄운다."""
        _ok, clip_text, notice = controller.remote_pairing_clipboard_text()
        cb_obj = QApplication.clipboard()
        if cb_obj is not None:
            cb_obj.setText(clip_text)
        tray.showMessage("aki-agent 폰 리모컨", notice, icon, 7000)

    pilot_menu_rt["state_action"] = act_pilot_state
    pilot_menu_rt["stop_action"] = act_pilot_stop
    approval_menu_rt["action"] = act_approvals
    mic_menu_rt["action"] = act_mic_mute

    def _open_approvals():
        """v1.10.0: `⏳ 승인 대기 (N건)` — 승인/거부 버튼 전용 다이얼로그를 연다.

        v1.18.1: 모달 exec() 대신 비모달·최상단으로 띄워 HUD·오브 드래그를 막지 않는다.
        """
        existing = approval_menu_rt.get("dialog")
        if existing is not None:
            try:
                if existing.isVisible():
                    existing.raise_()
                    existing.activateWindow()
                    return
            except Exception:
                pass
        dlg = create_approval_dialog(controller, on_changed=_refresh_status_views)
        try:
            dlg.setModal(False)
        except Exception:
            pass
        _show_app_dialog(dlg, "approvals")

    act_approvals.triggered.connect(_open_approvals)

    act_wake_toggle.triggered.connect(_on_toggle_wake)
    act_wake_open.triggered.connect(_wake_open_popup)
    act_wake_test.triggered.connect(_wake_call_test)
    act_mic_mute.triggered.connect(_on_toggle_mic_mute)
    act_hud.triggered.connect(lambda checked=False: _on_toggle_hud(checked))
    act_factory.triggered.connect(lambda checked=False: _open_factory())
    act_remote_copy.triggered.connect(lambda _checked=False: _on_copy_remote_pairing())
    act_mini_widget.triggered.connect(lambda checked=False: _on_toggle_mini_widget(checked))
    act_mini_reset.triggered.connect(lambda checked=False: _on_reset_mini_position())
    act_pilot_stop.triggered.connect(_on_pilot_stop)
    act_test.triggered.connect(_voice_test)
    act_env.triggered.connect(_open_env_check)
    act_upd.triggered.connect(_manual_check_update)
    act_cfg.triggered.connect(_open_settings)
    act_quit.triggered.connect(_quit)

    menu.addAction(act_wake_toggle)
    menu.addAction(act_mic_mute)
    menu.addAction(act_wake_open)
    menu.addAction(act_wake_test)
    menu.addAction(act_hud)
    menu.addAction(act_factory)
    menu.addAction(act_remote_copy)
    menu.addAction(act_mini_widget)
    menu.addAction(act_mini_reset)
    menu.addSeparator()
    menu.addAction(act_pilot_state)
    menu.addAction(act_pilot_stop)
    menu.addAction(act_approvals)
    menu.addSeparator()
    menu.addAction(act_test)
    menu.addAction(act_env)
    menu.addAction(act_upd)
    menu.addMenu(ollama_menu)
    menu.addAction(act_cfg)
    menu.addSeparator()
    menu.addAction(act_quit)

    # v1.5.0: 메뉴를 열 때마다 Pilot 상태 문구(대기/실행 중/승인 대기/중단됨)를 최신으로 갱신
    menu.aboutToShow.connect(_refresh_status_views)
    tray.setContextMenu(menu)
    # v1.2.0: 트레이 더블클릭은 텍스트 대화창 대신 '아키야' 호출 팝업을 연다(메뉴 '🪟 아키 팝업 열기'와 동일).
    tray.activated.connect(
        lambda reason: (_refresh_status_views(), _wake_open_popup())
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick
        else None
    )
    tray.show()

    def _start_mini_widget_if_enabled():
        """v1.11.0: 트레이 시작 시 config.hud.mini_widget_enabled(기본 true)면 시계 위 미니 위젯을 띄운다."""
        try:
            if bool(controller.hud_settings().get("mini_widget_enabled", True)):
                _show_mini_widget()
        except Exception:
            pass

    _start_mini_widget_if_enabled()

    def _bg_startup():
        st = controller.startup()
        bridge.server_ready.emit(st.message)
        bridge.wake_startup.emit()
        # v1.19.4: 디코 대리 모드가 설정에서 켜져 있으면 재시작 뒤에도 자동으로 흘려듣기(listening)로 복귀
        bridge.discord_startup.emit()
        # v1.7.0: 리마인더 백그라운드 폴러 시작(설정 reminders.enabled=false면 내부에서 건너뜀)
        controller.start_reminder_scheduler()
        last_err = controller.pop_update_last_error()
        if last_err:
            bridge.notify.emit("aki-agent 업데이트 안내", f"지난 업데이트 적용에 문제가 있었어요: {last_err}")
        if launched_by_launcher():
            # v0.7.2: 부트스트랩 런처가 앱을 띄우기 전에 이미 업데이트를 확인·적용했으므로 중복 확인을 건너뛴다.
            return
        upd = controller.check_update_safe()
        if upd and upd.has_update:
            bridge.update_found.emit(upd)

    threading.Thread(target=_bg_startup, daemon=True).start()
    return app.exec()
