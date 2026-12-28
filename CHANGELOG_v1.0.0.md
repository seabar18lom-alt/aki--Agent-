# aki-agent v1.0.0 변경 사항 (2026-12-28)

v0.9.1 원격 자유 작업·스크린샷 자동 복사·원격 자체 업데이트 위에 **제한된 멀티스텝 Skydive 에이전트 루프(`observe -> plan -> act -> verify`)**를 추가했습니다.
기존 단발 명령("현재 화면 보여줘", "메모장 열어줘", 단순 채팅)의 빠른 경로(fast path)와 사용자 `config/agent.json`은 100% 그대로 보존됩니다.

## 1) 멀티스텝 Skydive 에이전트 루프 (`aki_agent/agent_loop.py`)
- **`observe -> plan -> act -> verify` 루프**
  - `max_steps`: 기본 `8`, 최대 상한 `15`(범위 밖 값은 `1..15`로 자동 보정).
  - **`observe`**: Skydive로 활성 창/앱 목록(`AX` apps), 포커스 AX 요소, 선택적 브라우저 `dom` 텍스트 요약과 마지막 프레임 메타텍스트를 수집합니다(프롬프트 길이 제한 `observe_max_chars` 적용, 이미지 바이너리/base64 미전달).
  - **`plan`**: `brain.py`(`Brain.complete_messages`)로 다음 행동 1개를 JSON으로 결정합니다.
    ```json
    {"action": "open_app|open_url|focus_window|click|type|hotkey|wait|screenshot|done|abort", "args": {...}, "reason": "..."}
    ```
    - 멀티스텝 계획은 **Gemini API 우선**으로 호출하고, **503·할당량 초과(429)·네트워크 오류·비용 상한·키 누락 시 로컬 Ollama로 자동 폴백**합니다.
    - **깨진 JSON** 또는 허용되지 않은 `action` 응답은 **1회 재시도** 후에도 해석하지 못하면 행동을 실행하지 않고 안전 중단(`invalid_plan_json`)합니다.
  - **안전 가드 (`check_goal_safety` / `check_action_safety`)**
    - **결제·송금·비밀번호·로그인·계정 삭제·파일 삭제·셸 실행** 관련 동작은 절대 자동 실행하지 않습니다.
    - 감지 즉시 `needs_approval`로 안전 중단하고 승인 큐(`ApprovalQueue`)에 기록하며, 가능 시 현재 화면 스크린샷을 저장해 결과 폴더로 복사합니다.
  - **`act` & `verify`**: `skydive.py`로 1단계를 실행·검증하고 모든 단계(`step`, 시각, 소요시간 `duration_ms`, `ok`, `reason`, `planner_provider/model`, `verify`, `screenshot_path`)를 `trace`에 기록합니다.
  - **`artifacts`**: v0.9.1의 `copy_screenshot_artifacts()`를 재사용해 루프 중·최종 스크린샷을 `remote_jobs_dir/results/`에 자동 복사하며, `JobWatcher` 중복 복사를 방지합니다.
  - **`results/*.md`, `*.json`**: 단계별 실행 로그(`step 1..N`, `## 단계별 실행 로그`)와 `mode`, `max_steps`, `steps_executed`, `stop_reason`, `trace`를 출력합니다.

## 2) 단발 Fast Path 유지 + 복합 명령 라우팅 (`aki_agent/remote_task.py`, `aki_agent/job_watcher.py`)
- **"현재 화면 보여줘", "메모장 열어줘", 단발 제어, 단순 채팅**은 기존 빠른 경로(`Brain.chat` / `SkydiveBridge.handle_text`)를 그대로 유지합니다.
- **복합 PC/브라우저 명령**(예: `"크롬으로 유튜브 켜서 무한대 검색하고 공식 트레일러 영상 재생중 화면 캡쳐해서 구글드라이브에 저장해줘"`, `"제미나이 켜서 ~물어봐 줘"`) 또는 `payload.mode="multi_step"` 요청만 `AgentLoop`로 라우팅합니다.
- `tray_app.py`, `cli.py`, `RemoteTaskRunner.from_config()`가 선택형 `agent_loop` 설정과 `screenshot_dir`을 자동 연결합니다.

## 3) 설정 호환성 · 버전 · 패키징
- 기존 사용자 `config/agent.json`은 **100% 보존**되며 새로운 필수 키가 없습니다(`agent_loop` 섹션이 없어도 기본값 `enabled: true, max_steps: 8`로 동작).
- `config/agent.example.json`에 선택형 `agent_loop` 섹션(`enabled: true`, `max_steps: 8`)을 추가하고 버전을 `1.0.0`으로 갱신했습니다.
- `aki_agent/__init__.py` `__version__ = "1.0.0"`, `AkiAgent.spec`에 `aki_agent.agent_loop` hiddenimport 추가.

## 4) 테스트
- 신규 `tests/test_v100_agent_loop.py` 추가:
  - (a) 멀티스텝 정상 흐름(크롬/유튜브 -> 검색 -> 대기 -> 캡처 -> `done`, `results/*.json`·`*.md` 단계 로그 및 스크린샷 복사)
  - (b) Gemini 503 / 429 쿼터 초과 -> 로컬 Ollama 자동 폴백
  - (c) 깨진 JSON 1회 재시도 성공 및 2회 연속 실패 시 안전 중단
  - (d) 결제·송금·비밀번호·로그인·계정 삭제·파일 삭제 안전 차단 (`needs_approval` + 자동 실행 0회 + 스크린샷 저장)
  - (e) `max_steps` 기본값(8)·최대 상한(15) 준수 및 초과 시 안전 중단
  - (f) 기존 단발 fast path 회귀("현재 화면 보여줘", "메모장 열어줘", 단순 채팅) 및 `payload.mode="multi_step"` 라우팅
- 기존 전체 테스트 스위트 전원 통과 확인.
