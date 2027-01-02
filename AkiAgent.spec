# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for AkiAgent.exe (Windows 11, console=False)

from pathlib import Path

root = Path(SPECPATH)

try:
    from PyInstaller.utils.hooks import collect_data_files, collect_submodules

    # v0.7.0: SpeechRecognition의 FLAC 변환기 동봉 데이터와 인식기 하위 모듈을 번들한다.
    sr_datas = collect_data_files("speech_recognition")
    sr_hidden = collect_submodules("speech_recognition")
except Exception:
    sr_datas = []
    sr_hidden = []

datas = [
    # v1.11.1: assets/ 트리 전체(aki_mini_avatar.png 공식 아키 초상 포함)를 _MEIPASS/assets로 번들한다.
    (str(root / "assets"), "assets"),
    (str(root / "web"), "web"),
    (str(root / "config" / "agent.example.json"), "config"),
    (str(root / "config" / "persona.aki.example.json"), "config"),
] + sr_datas

# v1.11.1: 미니 위젯 공식 아키 초상이 빠진 채 빌드되지 않도록 여기서 확인한다.
if not (root / "assets" / "aki_mini_avatar.png").is_file():
    raise SystemExit("v1.11.1 build requires assets/aki_mini_avatar.png")

hiddenimports = [
    "aki_agent.gpt_sovits_plugin",
    "aki_agent.gpt_sovits_server",
    "aki_agent.tray_app",
    "aki_agent.brain",
    "aki_agent.voice",
    "aki_agent.video_worker",
    "aki_agent.youtube_worker",
    "aki_agent.file_worker",
    "aki_agent.cmd_worker",
    "aki_agent.automation",
    "aki_agent.approval",
    "aki_agent.approval_runner",
    "aki_agent.updater",
    "aki_agent.env_check",
    "aki_agent.job_watcher",
    "aki_agent.remote_task",
    "aki_agent.agent_loop",
    "aki_agent.comfy_worker",
    "aki_agent.remote_api",
    # v1.19.0: 「PC 리모컨」 PC 데크(볼륨·미디어·잠금·절전·버튼판) + 에이전트 블루프린트 로더
    "aki_agent.pc_deck",
    "aki_agent.remote_blueprint",
    # v1.21.0: 🌙 밤 조용 모드(모니터 끄기/켜기 + 시스템 음소거)
    "aki_agent.quiet_mode",
    "aki_agent.wake_word",
    "aki_agent.wake_popup",
    "aki_agent.skydive",
    "aki_agent.progress",
    "aki_agent.tool_registry",
    "aki_agent.system_stats",
    "aki_agent.instant_router",
    "aki_agent.ollama_models",
    "aki_agent.wake_log",
    "aki_agent.voice_id",
    "aki_agent.appearance_bridge",
    "aki_agent.hud_window",
    "aki_agent.discord_proxy",
    "aki_agent.topmost",
    "aki_agent.mini_widget",
    "aki_agent.pilot_loop",
    "aki_agent.pilot_adapters",
    "aki_agent.tool_loop",
    "aki_agent.memory_store",
    "aki_agent.reminder_scheduler",
    "aki_agent.file_tools",
    "aki_agent.shell_tool",
    "aki_agent.browser_tools",
    # v1.18.0: 화면 보기(비전) 도구 screen.look — 비전 모델 API 호출·이미지 축소
    "aki_agent.vision_tools",
    # v1.14.0: Agent Factory 5단계 에이전트 생성 마법사(순수 빌더 + 나전칠기 Qt 창)
    "aki_agent.factory_builder",
    "aki_agent.factory_window",
    # v1.12.0: Obscura 초경량 브라우저 CLI 드라이버 + 수동 설치 헬퍼.
    # 73MB Obscura 바이너리 자체는 여기서 번들하지 않는다(사용자가 tools/obscura에 선택 설치).
    "aki_agent.obscura_driver",
    "aki_agent.obscura_installer",
    "PySide6.QtMultimedia",
    "edge_tts",
] + sr_hidden

a = Analysis(
    [str(root / "run_tray.py")],
    pathex=[str(root)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["torch", "tensorflow", "matplotlib", "scipy"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="AkiAgent",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
)
