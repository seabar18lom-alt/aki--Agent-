# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for AkiAgentLauncher.exe (Windows 11, console=False, 표준 라이브러리 전용 부트스트랩)

import sys
from pathlib import Path

root = Path(SPECPATH)

a = Analysis(
    [str(root / "run_launcher.py")],
    pathex=[str(root)],
    binaries=[],
    datas=[],
    hiddenimports=["aki_bootstrap"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "PySide6",
        "shiboken6",
        "requests",
        "edge_tts",
        "speech_recognition",
        "googleapiclient",
        "torch",
        "tensorflow",
        "matplotlib",
        "scipy",
    ],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="AkiAgentLauncher",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
)
