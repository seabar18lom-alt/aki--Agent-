"""aki-agent v0.4 단일 실행(콘솔 창 없는 트레이 상주) 진입점."""

from __future__ import annotations

import sys
from pathlib import Path

from aki_agent.tray_app import run_tray_app


def _resolve_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


if __name__ == "__main__":
    raise SystemExit(run_tray_app(base_dir=_resolve_base_dir()))
