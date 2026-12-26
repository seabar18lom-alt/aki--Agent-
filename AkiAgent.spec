# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for AkiAgent.exe (Windows 11, console=False)

from pathlib import Path

root = Path(SPECPATH)

datas = [
    (str(root / "assets"), "assets"),
    (str(root / "web"), "web"),
    (str(root / "config" / "agent.example.json"), "config"),
    (str(root / "config" / "persona.aki.example.json"), "config"),
]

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
    "aki_agent.updater",
    "aki_agent.env_check",
    "aki_agent.job_watcher",
    "aki_agent.remote_api",
    "edge_tts",
]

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
