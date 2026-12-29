"""aki-agent v1.14.0 — Agent Factory 5단계 생성 마법사 단독 실행 스크립트.

- 소스 체크아웃(또는 aki-agent-1.14.0.zip)에서 바로 실행:
    `.venv\\Scripts\\python.exe scripts\\run_factory.py`  (Windows)
    `python3 scripts/run_factory.py`                     (Linux/macOS, PySide6 필요)
- 트레이 앱(AkiAgent.exe)을 켠 상태라면 트레이 메뉴의
  `🧩 새 에이전트 만들기 (Factory)` 또는 HUD 설정 탭 버튼으로 같은 마법사를 열 수 있다.
- 인자: `--output <폴더>` (기본: outputs/factory), `--base-dir <aki-agent 폴더>`
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    base_dir = ROOT
    output_dir: str | None = None
    i = 0
    while i < len(args):
        if args[i] == "--output" and i + 1 < len(args):
            output_dir = args[i + 1]
            i += 2
        elif args[i] == "--base-dir" and i + 1 < len(args):
            base_dir = Path(args[i + 1]).expanduser().resolve()
            i += 2
        else:
            i += 1

    try:
        from PySide6.QtWidgets import QApplication
    except Exception as exc:  # noqa: BLE001
        print(f"[오류] PySide6가 필요합니다(install.bat으로 .venv를 만든 뒤 실행해 주세요): {exc}")
        return 1
    from aki_agent.factory_window import create_factory_window

    app = QApplication.instance() or QApplication(sys.argv[:1])
    win = create_factory_window(
        base_dir=base_dir,
        output_dir=output_dir,
        template_dir=base_dir,
    )
    win.show_and_raise()
    return int(app.exec())


if __name__ == "__main__":
    raise SystemExit(main())
