# CHANGELOG — aki-agent v0.2 (2026-12-23)

`aki-agent-v0.1-AUDIT_REPORT.md` 검수 결과를 반영한 패치 버전입니다.

## 주요 수정 내역

1. **[치명적 1] `--preview` CLI 계약 수정 (`video_worker.py`, `cli.py`, `README.md`, `tests/test_video_worker.py`)**
   - boolean `--preview` 플래그를 실제 `lyricsync.cli` 계약인 `--preview <png 경로>` + `--preview-time <초>`로 변경했습니다.
   - 문서·도움말 문구를 "짧은 미리보기"에서 "대표 프레임 1장 미리보기"로 정정했습니다.
   - `RenderRequest`에 `preview_path`, `preview_time` 필드를 추가하고 단위 테스트를 갱신했습니다.

2. **[치명적 2] 영상 렌더 Python 인터프리터 자동 탐지 및 `PySide6` 점검 (`video_worker.py`, `check_env.py`, `README.md`)**
   - `video.python_executable` 미지정 시 `repo_path/.venv/Scripts/python.exe`(Linux/macOS는 `.venv/bin/python`)를 우선 자동 탐지합니다.
   - `check_env.py`에서 탐지된 인터프리터로 `import PySide6.QtGui` 가능 여부를 실제 점검해 한국어로 안내합니다.

3. **[치명적 3] 상대경로 절대경로화 (`video_worker.py`, `cli.py`)**
   - `cwd=repo_path`로 `lyricsync.cli`를 호출하기 전에 `audio`, `output`, `lyrics`, `background`, `preview_path`를 절대경로로 `resolve()`합니다.

4. **[기능 4] `RenderRequest` / CLI 렌더 옵션 확장 (`video_worker.py`, `cli.py`, `config/agent.example.json`)**
   - `--title`, `--artist`, `--template`, `--color-theme`, `--dim`, `--accent`, `--lyrics-offset` 옵션을 추가해 `lyricsync.cli`로 전달합니다.

5. **[기능 5] 자동화 루프 추가 (`aki_agent/automation.py`, `cli.py`)**
   - `run-once`, `watch` 서브커맨드 및 대화형 메뉴 7번을 추가했습니다.
   - 소스 폴더 감시 → 렌더·`ffprobe` 검증 → 업로드 승인 큐 적재 → 신규 댓글 조회(페이지네이션) → `brain` 답글 초안 생성 → 댓글 답글 승인 큐 적재 → Windows 알림/음성 안내 흐름을 구현했습니다(자동 업로드/자동 게시 금지 원칙 유지).

6. **[기능 6] 보이스 실제 재생 및 메뉴 연동 (`cli.py`, `voice.py`)**
   - `chat --speak` 실행 시 `voice.speak(..., play=True)`로 실제 오디오 재생을 호출합니다.
   - 대화형 메뉴 1번(대화)·2번(음성 테스트)에 음성 재생 선택을 추가했습니다.
   - 마이크 입력(STT)은 `STTAdapter` 인터페이스만 포함된 선택/스캐폴딩 상태로 명확히 표기했습니다.

7. **[문서·설치·안정성 7]**
   - `install.bat`: `py -3.11` 우선 탐지(Win11 MS Store 스텁 회피) 및 `check_env.py` 실행 전 `chcp 65001` / `PYTHONUTF8=1` / `PYTHONIOENCODING=utf-8` 적용(순수 ASCII + CRLF + 끝 `pause` 유지).
   - `requirements.txt`: `edge-tts==7.4.2`로 버전 고정(7.0.0 403 이슈 회피).
   - `youtube_worker.py`: `fetch_comments`의 `nextPageToken` 페이지네이션 구현, API/네트워크 예외 한국어 메시지 변환(`format_youtube_error`), 업로드 실패 시 `retryable` 상태 유지(`approval.py` 연동).
   - `README.md`: OAuth 테스트 모드 7일 `refresh_token` 만료·프로덕션 게시 안내 및 기존 `token.json`(`youtube.force-ssl` 미포함) 삭제 후 재로그인 안내 추가.

8. **[원칙 8]**
   - 비공개(`private`) 기본값, 아동용 아님(`false`), 채널 ID(`UC0ddYeG_lC9uwZ_mRhClB-g`) 가드, 승인 게이트, `.gitignore` 비밀 보호를 그대로 유지했습니다.
