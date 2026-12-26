# CHANGELOG — aki-agent v0.2.1 (2026-12-23)

v0.2 교차 검증에서 남은 `--dim` 타입 불일치 1건을 수정한 패치 버전입니다.

## 수정 내역

1. **`--dim` 정수 타입 통일 (`aki_agent/cli.py`, `aki_agent/video_worker.py`)**
   - `cli.py`의 `--dim` 인자를 `type=float` → `type=int`로 변경했습니다(`lyricsync.cli` 계약: 0~90 정수 퍼센트).
   - `RenderRequest.dim` 타입을 `float | None` → `int | None`으로 변경했습니다.
   - 명령 조립 시 config `default_dim`·곡 메타데이터에 `30.0` 같은 실수가 들어와도 `str(int(round(...)))`로 `"30"` 정수 문자열을 전달합니다. 숫자로 바꿀 수 없으면 `VideoWorkerError`를 냅니다.
2. **테스트 추가·갱신 (`tests/test_video_worker.py`)**
   - `--dim 30` → `"30"` 전달 검증, `default_dim` 실수(`30.0` → `"30"`, `35.6` → `"36"`) 검증, 잘못된 `--dim` 값 오류 검증, `cli.build_parser()`의 `--dim`이 int로 파싱되고 소수(`30.5`)는 거부되는지 검증을 추가했습니다.
   - 전체 단위 테스트 29개 통과.
3. **버전 문자열 0.2.1 통일** (`aki_agent/__init__.py`, `aki_agent/cli.py`, `aki_agent/config.py`, `aki_agent/automation.py`, `check_env.py`, `config/agent.example.json`, `README.md`, `requirements.txt`, `install.bat`, `run.bat`)
