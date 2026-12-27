"""aki-agent v0.7.2 부트스트랩 런처 진입점 (AkiAgentLauncher.exe, 콘솔 창 없음).

사용자가 이 실행 파일(또는 바로가기)을 켜면:
1) 이미 AkiAgent.exe가 떠 있는지 확인(떠 있으면 중복 실행으로 종료)
2) 앱 내 예약 업데이트(.update_pending.json) 또는 GitHub 최신 릴리즈를 먼저 확인·적용
3) AkiAgent.exe가 떠 있지 않은 상태에서 파일 교체(사용자 데이터 보존, 실패 시 백업 롤백)
4) 그다음 AkiAgent.exe 실행

표준 라이브러리만 사용한다(`aki_bootstrap.py`).
"""

from __future__ import annotations

from aki_bootstrap import main


if __name__ == "__main__":
    raise SystemExit(main())
