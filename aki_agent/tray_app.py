"""aki-agent v0.4.2 시스템 트레이 앱 + 대화 창 + 설정 UI + 자동 업데이트 end-to-end 연동.

설계 원칙:
- PySide6는 `run_tray_app()` 내부에서만 지연(lazy) import 한다.
- 설정 저장(`save_tray_settings`)은 `config/agent.json`의 UI 노출 필드만 병합 갱신하고
  기존 사용자의 나머지 설정(youtube, brain, paths, memory 등)은 절대 덮어쓰지 않는다.
- `edge_tts` 폴백 발생 시 원인을 한국어로 요약해 트레이 상태/툴팁/알림에 명확히 표시한다.
- 트레이 메뉴 `업데이트 확인` 및 시작 시 자동 확인을 `perform_update()`에 실제 연결한다.
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from aki_agent.brain import Brain, DailyCostTracker, LocalMemory
from aki_agent.config import AgentConfig, load_config
from aki_agent.gpt_sovits_server import GPTSoVITSServerManager, ServerStatus, apply_weights
from aki_agent.updater import UpdateInfo, check_for_update, perform_update
from aki_agent.voice import VoiceEngine, summarize_fallback_reason_ko


@dataclass(slots=True)
class TraySettings:
    voice_enabled: bool = True
    gpt_sovits_enabled: bool = True
    server_auto_start: bool = True
    server_install_dir: str = ""
    server_python_exe: str = "runtime/python.exe"
    server_yaml: str = "GPT_SoVITS/configs/tts_infer.yaml"
    sovits_weights_path: str = ""
    gpt_weights_path: str = ""
    ref_audio_path: str = "assets/18_ref_cut.wav"
    text_split_method: str = "cut1"
    temperature: float | int = 1
    auto_play: bool = True
    updater_enabled: bool = False
    updater_manifest_url: str = ""
    updater_auto_apply: bool = False


def _short_name(path_str: str, fallback: str = "(기본값)") -> str:
    s = str(path_str or "").strip()
    return Path(s).name if s else fallback


def format_status_summary(cfg: AgentConfig, last_voice_status: str = "") -> str:
    """현재 적용된 모델(.pth/.ckpt)·레퍼런스 음성 파일명과 보이스 상태를 요약한다."""
    gs = (cfg.voice or {}).get("gpt_sovits", {}) or {}
    pth_name = _short_name(gs.get("sovits_weights_path", ""))
    ckpt_name = _short_name(gs.get("gpt_weights_path", ""))
    ref_name = _short_name(gs.get("ref_audio_path", ""), "(미지정)")
    lines = [
        f"SoVITS(.pth): {pth_name}",
        f"GPT(.ckpt): {ckpt_name}",
        f"레퍼런스: {ref_name}",
    ]
    if last_voice_status:
        lines.append(f"보이스 상태: {last_voice_status}")
    return " | ".join(lines)


def load_tray_settings(cfg: AgentConfig) -> TraySettings:
    voice = cfg.voice or {}
    gs = voice.get("gpt_sovits", {}) or {}
    srv = gs.get("server", {}) or {}
    extra = gs.get("extra_params", {}) or {}
    upd = cfg.updater or {}
    temp = extra.get("temperature", 1)
    if isinstance(temp, float) and temp.is_integer():
        temp = int(temp)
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
    )


def save_tray_settings(base_dir: Path, settings: TraySettings) -> Path:
    """config/agent.json의 보이스/서버/가중치/업데이터 항목만 안전하게 병합 저장한다(다른 키 보존)."""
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
    gs["sovits_weights_path"] = str(settings.sovits_weights_path).strip()
    gs["gpt_weights_path"] = str(settings.gpt_weights_path).strip()
    gs["ref_audio_path"] = str(settings.ref_audio_path).strip()
    gs["text_split_method"] = str(settings.text_split_method).strip() or "cut1"
    extra = gs.setdefault("extra_params", {})
    if isinstance(extra, dict):
        temp = settings.temperature
        if isinstance(temp, float) and temp.is_integer():
            temp = int(temp)
        extra["temperature"] = temp

    srv = gs.setdefault("server", {})
    srv["auto_start"] = bool(settings.server_auto_start)
    srv["install_dir"] = str(settings.server_install_dir).strip()
    srv["python_exe"] = str(settings.server_python_exe).strip() or "runtime/python.exe"
    srv["yaml"] = str(settings.server_yaml).strip() or "GPT_SoVITS/configs/tts_infer.yaml"

    upd = data.setdefault("updater", {})
    upd["enabled"] = bool(settings.updater_enabled)
    upd["manifest_url"] = str(settings.updater_manifest_url).strip()
    upd["auto_apply"] = bool(settings.updater_auto_apply)

    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = cfg_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(cfg_path)
    return cfg_path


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
    ) -> None:
        self.base_dir = Path(base_dir).resolve() if base_dir else Path(__file__).resolve().parent.parent
        self.cfg = cfg or load_config(base_dir=self.base_dir, ensure_dirs=True)
        gs_srv = (self.cfg.voice.get("gpt_sovits", {}) or {}).get("server", {}) or {}
        self.server = server_manager or GPTSoVITSServerManager(gs_srv, base_dir=self.base_dir)
        self._brain_factory = brain_factory or self._default_brain
        self._voice_factory = voice_factory or self._default_voice
        self._weights_applier = weights_applier or apply_weights
        self._update_checker = update_checker or check_for_update
        self._update_performer = update_performer or perform_update
        self.last_server_status: ServerStatus | None = None
        self.last_voice_status: str = "대기 중"

    @staticmethod
    def _default_brain(cfg: AgentConfig) -> Brain:
        memory = LocalMemory(
            memory_dir=cfg.memory_dir,
            max_history=int(cfg.brain.get("max_history_messages", 20)),
            auto_summarize_after=int(cfg.brain.get("auto_summarize_after", 16)),
        )
        fb_limit = float(cfg.brain.get("fallback_api", {}).get("daily_cost_limit_usd", 0.5))
        tracker = DailyCostTracker(cfg.api_usage_file, fb_limit)
        return Brain(cfg.brain, cfg.persona, memory, tracker)

    @staticmethod
    def _default_voice(cfg: AgentConfig) -> VoiceEngine:
        return VoiceEngine(cfg.voice, cfg.audio_output_dir, base_dir=cfg.base_dir)

    def startup(self) -> ServerStatus:
        self.last_server_status = self.server.ensure_running()
        if not self.last_server_status.running:
            self.last_voice_status = f"폴백(edge_tts): {self.last_server_status.message}"
        else:
            gs = (self.cfg.voice or {}).get("gpt_sovits", {}) or {}
            pth = str(gs.get("sovits_weights_path", "") or "").strip()
            ckpt = str(gs.get("gpt_weights_path", "") or "").strip()
            if pth or ckpt:
                ok, wmsg = self._weights_applier(self.server.base_url, pth, ckpt)
                self.last_voice_status = wmsg if ok else f"가중치 오류: {wmsg}"
            else:
                self.last_voice_status = "GPT-SoVITS 준비됨"
        return self.last_server_status

    def check_update_safe(self) -> UpdateInfo | None:
        try:
            return self._update_checker(self.cfg.updater, self.cfg.version)
        except Exception:
            return None

    def perform_update_now(self, upd: UpdateInfo, is_frozen_exe: bool | None = None) -> dict[str, Any]:
        return self._update_performer(
            upd,
            self.base_dir,
            is_frozen_exe=is_frozen_exe,
            timeout_sec=float((self.cfg.updater or {}).get("timeout_sec", 60.0)),
            backup_dir_name=str((self.cfg.updater or {}).get("backup_dir", ".backup_prev")),
        )

    def reload_config(self) -> AgentConfig:
        self.cfg = load_config(base_dir=self.base_dir, ensure_dirs=True)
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

    def tooltip_text(self) -> str:
        return f"aki-agent v{self.cfg.version}\n{format_status_summary(self.cfg, self.last_voice_status)}"

    def send_chat(self, text: str, speak: bool | None = None) -> tuple[str, str]:
        brain = self._brain_factory(self.cfg)
        reply = brain.chat(text)
        voice_note = ""
        use_speak = (
            bool(self.cfg.voice.get("enabled", True))
            if speak is None
            else (speak and bool(self.cfg.voice.get("enabled", True)))
        )
        if use_speak:
            try:
                voice = self._voice_factory(self.cfg)
                res = voice.speak(reply.text, play=True)
                reason = summarize_fallback_reason_ko(res.detail, res.adapter_name, res.used_fallback)
                self.last_voice_status = reason if not res.used_fallback else f"폴백({res.adapter_name}): {reason}"
                voice_note = f"{res.adapter_name} · {reason} (재생={res.played})"
            except Exception as exc:
                self.last_voice_status = f"음성 오류: {exc}"
                voice_note = f"음성 오류: {exc}"
        return reply.text, voice_note

    def test_voice(self, sample_text: str = "안녕하세요, 아키예요. 목소리 테스트 중이에요.") -> str:
        if not bool(self.cfg.voice.get("enabled", True)):
            return "설정에 따라 목소리 출력이 꺼져 있어요."
        voice = self._voice_factory(self.cfg)
        res = voice.speak(sample_text, play=True)
        reason = summarize_fallback_reason_ko(res.detail, res.adapter_name, res.used_fallback)
        self.last_voice_status = reason if not res.used_fallback else f"폴백({res.adapter_name}): {reason}"
        return f"완료: {res.adapter_name} / {reason} / fallback={res.used_fallback} / 재생={res.played}"

    def run_env_check(self) -> str:
        script = self.base_dir / "check_env.py"
        if not script.exists():
            return "check_env.py 파일을 찾을 수 없습니다."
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
        if self.server.stop_on_exit:
            return self.server.stop()
        return False


def _create_default_icon():
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap

    pix = QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(QColor("#2B5B9E"))
    painter.setPen(QColor("#F4D35E"))
    painter.drawEllipse(4, 4, 56, 56)
    painter.setPen(QColor("#FFFFFF"))
    font = QFont("Malgun Gothic", 26, QFont.Weight.Bold)
    painter.setFont(font)
    painter.drawText(pix.rect(), Qt.AlignmentFlag.AlignCenter, "A")
    painter.end()
    return QIcon(pix)


def run_tray_app(base_dir: Path | None = None) -> int:
    """콘솔 창 없는 PySide6 시스템 트레이 앱 실행."""
    try:
        from PySide6.QtCore import QObject, Signal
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
            QMenu,
            QMessageBox,
            QPlainTextEdit,
            QPushButton,
            QSystemTrayIcon,
            QTextEdit,
            QVBoxLayout,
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

    controller = TrayController(base_dir=base_dir)
    icon = _create_default_icon()
    tray = QSystemTrayIcon(icon, app)
    tray.setToolTip(controller.tooltip_text())

    class Bridge(QObject):
        notify = Signal(str, str)
        server_ready = Signal(str)
        chat_reply = Signal(str, str)
        update_found = Signal(object)
        update_done = Signal(bool, str, bool)

    bridge = Bridge()

    def _refresh_tooltip():
        tray.setToolTip(controller.tooltip_text())

    def _quit():
        controller.shutdown()
        tray.hide()
        app.quit()

    def _run_update_worker(upd: UpdateInfo):
        def _worker():
            try:
                res = controller.perform_update_now(upd)
                if res.get("requires_exit"):
                    bridge.update_done.emit(
                        True,
                        f"v{upd.latest_version} 업데이트를 시작합니다. 앱이 종료된 뒤 자동 교체·재실행됩니다.",
                        True,
                    )
                else:
                    bridge.update_done.emit(
                        True,
                        f"v{upd.latest_version} 업데이트 적용 완료 ({res.get('applied_count', 0)}개 파일). 앱을 다시 시작하면 반영됩니다.",
                        False,
                    )
            except Exception as exc:
                bridge.update_done.emit(False, f"업데이트 실패: {exc}", False)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_update_found(upd_obj: object):
        upd = upd_obj if isinstance(upd_obj, UpdateInfo) else None
        if upd is None or not upd.has_update:
            return
        if bool((controller.cfg.updater or {}).get("auto_apply", False)):
            tray.showMessage("aki-agent 자동 업데이트", f"새 버전 v{upd.latest_version} 다운로드·적용을 시작합니다.", icon, 4000)
            _run_update_worker(upd)
            return
        ans = QMessageBox.question(
            None,
            "aki-agent 업데이트",
            f"새 버전 v{upd.latest_version}이(가) 있습니다 (현재 v{upd.current_version}).\n"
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
            _quit()

    def _manual_check_update():
        def _worker():
            upd_cfg = controller.cfg.updater or {}
            if not bool(upd_cfg.get("enabled", False)) or not str(upd_cfg.get("manifest_url", "")).strip():
                bridge.notify.emit(
                    "aki-agent 업데이트 확인",
                    "업데이트 채널이 꺼져 있거나 manifest_url이 비어 있습니다. 설정 창에서 입력해 주세요.",
                )
                return
            try:
                upd = check_for_update(upd_cfg, controller.cfg.version)
            except Exception as exc:
                bridge.notify.emit("aki-agent 업데이트 오류", f"확인 실패: {exc}")
                return
            if upd and upd.has_update:
                bridge.update_found.emit(upd)
            else:
                bridge.notify.emit("aki-agent 업데이트 확인", f"현재 최신 버전(v{controller.cfg.version})입니다.")

        threading.Thread(target=_worker, daemon=True).start()

    # 대화 창
    chat_dlg = QDialog()
    chat_dlg.setWindowTitle("아키와 대화하기 (aki-agent v0.4.2)")
    chat_dlg.resize(520, 420)
    chat_layout = QVBoxLayout(chat_dlg)
    chat_log = QTextEdit()
    chat_log.setReadOnly(True)
    chat_input = QLineEdit()
    chat_input.setPlaceholderText("메시지를 입력하고 Enter를 누르세요...")
    speak_cb = QCheckBox("응답을 목소리로 재생")
    speak_cb.setChecked(bool(controller.cfg.voice.get("enabled", True)))
    send_btn = QPushButton("보내기")
    input_row = QHBoxLayout()
    input_row.addWidget(chat_input)
    input_row.addWidget(send_btn)
    chat_layout.addWidget(chat_log)
    chat_layout.addWidget(speak_cb)
    chat_layout.addLayout(input_row)

    def _on_send():
        msg = chat_input.text().strip()
        if not msg:
            return
        chat_input.clear()
        chat_log.append(f"<b>나:</b> {msg}")
        want_speak = speak_cb.isChecked()

        def _worker():
            try:
                reply, vnote = controller.send_chat(msg, speak=want_speak)
                bridge.chat_reply.emit(reply, vnote)
            except Exception as exc:
                bridge.chat_reply.emit(f"[오류] {exc}", "")

        threading.Thread(target=_worker, daemon=True).start()

    def _append_reply(reply: str, vnote: str):
        suffix = f" <span style='color:#666'>[{vnote}]</span>" if vnote else ""
        chat_log.append(f"<b>아키:</b> {reply}{suffix}")
        _refresh_tooltip()

    bridge.chat_reply.connect(_append_reply)
    send_btn.clicked.connect(_on_send)
    chat_input.returnPressed.connect(_on_send)

    # 설정 창 (찾아보기 5종 + 업데이터 설정)
    def _open_settings():
        st = load_tray_settings(controller.cfg)
        dlg = QDialog()
        dlg.setWindowTitle("aki-agent v0.4.2 설정")
        dlg.resize(620, 520)
        form = QFormLayout(dlg)

        lbl_status = QLabel(format_status_summary(controller.cfg, controller.last_voice_status))
        lbl_status.setWordWrap(True)
        lbl_status.setStyleSheet("color:#2B5B9E; font-weight:bold; padding:4px;")
        form.addRow("현재 상태", lbl_status)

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
            btn.clicked.connect(
                lambda: (lambda p: edit.setText(p[0]) if p[0] else None)(
                    QFileDialog.getOpenFileName(dlg, title, "", filt)
                )
            )
            row = QHBoxLayout()
            row.addWidget(edit)
            row.addWidget(btn)
            return edit, row

        ed_dir = QLineEdit(st.server_install_dir)
        btn_dir = QPushButton("찾아보기")
        btn_dir.clicked.connect(
            lambda: (lambda p: ed_dir.setText(p) if p else None)(
                QFileDialog.getExistingDirectory(dlg, "GPT-SoVITS 폴더 선택")
            )
        )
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
        ed_temp = QLineEdit(str(st.temperature))

        cb_upd_en = QCheckBox("시작 시 자동 업데이트 확인")
        cb_upd_en.setChecked(st.updater_enabled)
        ed_upd_url = QLineEdit(st.updater_manifest_url)
        ed_upd_url.setPlaceholderText("https://.../latest.json 또는 GitHub Releases API URL")
        cb_upd_auto = QCheckBox("새 버전 발견 시 묻지 않고 자동 적용 (auto_apply)")
        cb_upd_auto.setChecked(st.updater_auto_apply)

        form.addRow(cb_voice)
        form.addRow(cb_gs)
        form.addRow(cb_auto)
        form.addRow(cb_play)
        form.addRow("GPT-SoVITS 폴더", row_dir)
        form.addRow("Python 실행 파일", ed_py)
        form.addRow("tts_infer.yaml", row_yaml)
        form.addRow("SoVITS (.pth)", row_pth)
        form.addRow("GPT (.ckpt)", row_ckpt)
        form.addRow("레퍼런스 음성", row_ref)
        form.addRow("문장 분할(split)", cmb_split)
        form.addRow("temperature", ed_temp)
        form.addRow(cb_upd_en)
        form.addRow("업데이트 URL", ed_upd_url)
        form.addRow(cb_upd_auto)

        btn_save = QPushButton("저장 및 적용")
        btn_cancel = QPushButton("취소")
        btns = QHBoxLayout()
        btns.addWidget(btn_save)
        btns.addWidget(btn_cancel)
        form.addRow(btns)

        def _do_save():
            try:
                t_raw = float(ed_temp.text().strip() or "1")
                t_val: float | int = int(t_raw) if t_raw.is_integer() else t_raw
            except ValueError:
                QMessageBox.warning(dlg, "입력 오류", "temperature는 숫자로 입력하세요.")
                return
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
            )
            saved = save_tray_settings(controller.base_dir, new_st)
            controller.reload_config()
            _, wmsg = controller.apply_settings_weights(new_st)
            _refresh_tooltip()
            QMessageBox.information(dlg, "저장 완료", f"설정을 저장했습니다.\n{saved}\n\n가중치 적용: {wmsg}")
            dlg.accept()

        btn_save.clicked.connect(_do_save)
        btn_cancel.clicked.connect(dlg.reject)
        dlg.exec()

    # 환경 점검 창
    def _open_env_check():
        dlg = QDialog()
        dlg.setWindowTitle("환경 점검 (check_env.py)")
        dlg.resize(620, 420)
        lay = QVBoxLayout(dlg)
        out = QPlainTextEdit()
        out.setReadOnly(True)
        out.setPlainText(controller.run_env_check())
        lay.addWidget(out)
        btn = QPushButton("닫기")
        btn.clicked.connect(dlg.accept)
        lay.addWidget(btn)
        dlg.exec()

    def _voice_test():
        def _worker():
            try:
                msg = controller.test_voice()
            except Exception as exc:
                msg = f"목소리 테스트 실패: {exc}"
            bridge.notify.emit("aki-agent 목소리 테스트", msg)

        threading.Thread(target=_worker, daemon=True).start()

    bridge.notify.connect(lambda t, m: (_refresh_tooltip(), tray.showMessage(t, m, icon, 5000)))
    bridge.server_ready.connect(lambda m: (_refresh_tooltip(), tray.showMessage("aki-agent v0.4.2", m, icon, 5000)))
    bridge.update_found.connect(_on_update_found)
    bridge.update_done.connect(_on_update_done)

    menu = QMenu()
    act_chat = QAction("대화 창 열기", menu)
    act_test = QAction("목소리 테스트", menu)
    act_env = QAction("환경 점검", menu)
    act_upd = QAction("업데이트 확인", menu)
    act_cfg = QAction("설정", menu)
    act_quit = QAction("종료", menu)

    act_chat.triggered.connect(lambda: (chat_dlg.show(), chat_dlg.raise_(), chat_dlg.activateWindow()))
    act_test.triggered.connect(_voice_test)
    act_env.triggered.connect(_open_env_check)
    act_upd.triggered.connect(_manual_check_update)
    act_cfg.triggered.connect(_open_settings)
    act_quit.triggered.connect(_quit)

    menu.addAction(act_chat)
    menu.addAction(act_test)
    menu.addAction(act_env)
    menu.addAction(act_upd)
    menu.addAction(act_cfg)
    menu.addSeparator()
    menu.addAction(act_quit)

    tray.setContextMenu(menu)
    tray.activated.connect(
        lambda reason: (chat_dlg.show(), chat_dlg.raise_())
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick
        else None
    )
    tray.show()

    def _bg_startup():
        st = controller.startup()
        bridge.server_ready.emit(st.message)
        upd = controller.check_update_safe()
        if upd and upd.has_update:
            bridge.update_found.emit(upd)

    threading.Thread(target=_bg_startup, daemon=True).start()
    return app.exec()
