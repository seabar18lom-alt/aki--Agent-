#!/usr/bin/env python3
"""Obscura v0.3.0 수동 설치 스크립트(사용자가 직접 실행할 때만 동작).

예:
    python scripts/install_obscura.py
    python scripts/install_obscura.py --dest C:/aki-agent/tools/obscura

공식 GitHub `h4ckf0r0day/obscura` v0.3.0에서 `obscura-x86_64-windows.zip`과 `SHA256SUMS`를
내려받아 SHA-256이 일치할 때만 압축을 해제합니다. 자동 업데이트·자동 실행은 하지 않습니다.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from aki_agent.obscura_installer import (  # noqa: E402,F401
    ObscuraInstallError,
    install_obscura,
    main,
    parse_sha256sums,
    sha256_file,
    verify_and_extract_obscura_zip,
)


if __name__ == "__main__":
    raise SystemExit(main())
