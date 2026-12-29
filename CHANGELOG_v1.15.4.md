# aki-agent v1.15.4 — 🧠 멀티스텝 12라운드 · 반복 루프 방지 · 실행 단계 요약

폰 리모컨에서 `"바탕화면에 게임 폴더랑 프로그램 폴더 만들고 다 하면 캡처 보내줘"` 같은 여러 단계 작업을
시켰을 때 **4라운드 상한에서 멈추던 문제**를 해결했습니다. 최대 tool-call 라운드를 **기본 12**로 늘리고,
같은 도구·인자를 반복하는 루프는 **연속 3회에서 조기 중단**하며, 상한에 닿거나 조기 중단될 때는
**지금까지 성공한 단계 수와 이름을 짧게 요약**해 돌려줍니다. `v1.2.0` 보이스 전용 PC UI 규칙은 그대로입니다.

## 1. `max_tool_rounds` 기본값 4 → 12 (`aki_agent/tool_loop.py`, `aki_agent/brain.py`)
- `DEFAULT_MAX_TOOL_ROUNDS = 4 → 12`, `MAX_TOOL_ROUNDS_LIMIT = 8 → 20` (설정값은 `1..20` 정수로 안전 클램프).
- `Brain._max_tool_rounds()`도 `max_tool_rounds` 키가 없을 때 `DEFAULT_MAX_TOOL_ROUNDS`(12)를 사용합니다.
- `config/agent.example.json`의 `brain.tool_loop.max_tool_rounds`를 `12`로 갱신하고 note에 v1.15.4 규칙을 추가했습니다.
- **사용자 설정 마이그레이션** (`aki_agent/config.py` `_apply_v1154_migrations`): `config/agent.json`에 예전 기본값
  `4`가 그대로 적혀 있고 설정 버전이 `1.15.4` 미만이면 로드 시 `12`로 안전하게 이전합니다(`cfg.migrations`에
  `"brain.tool_loop.max_tool_rounds"` 기록). 사용자가 직접 바꾼 다른 값(예: 6·8)과 v1.15.4 이상 설정의 명시값은 그대로 둡니다.
  또한 다른 설정 저장(`update_remote_api_config`·HUD 설정 등)이 version을 먼저 1.15.4로 올려 이전이 누락되지 않도록,
  저장 시점에도 `_migrate_v1154_rounds_on_save`가 같은 규칙으로 4 → 12를 함께 이전합니다.

## 2. 중복/무한 루프 안전장치
- 같은 도구명 + 정규화된 동일 인자(키 정렬 JSON의 SHA-256 앞 16자리 해시 — 민감 값 원문은 보관하지 않음)로
  **연속 3회** 호출되면 세 번째 호출은 실행하지 않고 조기 중단합니다.
  - 결과: `ToolLoopOutcome.status = "loop_detected"`, `stopped_reason = "duplicate_call"`.
  - 안내 문구: `'{도구}' 도구를 같은 인자로 3번 연속 호출해서 같은 동작이 반복되는 것 같아 여기서 안전하게 멈췄어요.`
    + 지금까지 성공한 단계 요약 + `다른 방법이 있으면 말씀해 주세요.`
  - 다른 도구/다른 인자가 나오면 연속 횟수는 1로 초기화됩니다. 성공·실패를 가리지 않고 같은 호출이 연속 3번이면 중단합니다.

## 3. 상한/조기 중단 시 실행 결과 요약
- `format_progress_summary_ko(trace)` — 지금까지 **성공한 도구 단계 수와 이름만** 짧게 요약합니다.
  - 예: `지금까지 3단계 완료: 1) list_directory 완료 · 2) file.read 완료 · 3) file.write 완료.`
  - 최대 8개까지 보여 주고 나머지는 `외 N개`, 실패가 있으면 `(실패 N건)`만 덧붙입니다.
  - 인자·도구 출력·토큰·긴 텍스트는 넣지 않습니다.
- `format_max_rounds_ko(max_rounds, trace=None)`가 요약을 덧붙입니다:
  `도구 호출이 최대 12라운드 상한에 도달해서 여기서 안전하게 멈췄어요. 지금까지 2단계 완료: 1) ... 완료 · 2) ... 완료. 필요한 내용을 한 번 더 말씀해 주시면 이어서 확인할게요.`
- 조기 중단(`format_loop_detected_ko`)에도 같은 요약을 사용합니다.

## 4. 실기기 버그 2건 동시 수정 — 특수 폴더 경로·한국어 전용 프롬프트 + CLI 승인 셸 실행기
- **바탕화면을 아키 설치 폴더(`.`)로 착각하던 문제** (`aki_agent/tool_loop.py`, `aki_agent/brain.py`):
  실제 사용자 홈(`USERPROFILE` → `Path.home()`) 기준 절대 경로를 시스템 프롬프트에 동적으로 넣습니다.
  `바탕화면 = C:\Users\<사용자>\Desktop · 다운로드 = …\Downloads · 문서 = …\Documents`(한국어 Windows에서도 실제 폴더명은 영문)
  과 `아키 설치 폴더(.·상대경로)를 조회하지 말고 반드시 위 Desktop 절대 경로를 list_directory 등 도구 인자로 넘기세요` 안내입니다.
  `run_tool_loop`은 받은 메시지에 이 안내가 없으면 시스템 메시지들 뒤에 자동으로 넣어 줍니다(중복 삽입 없음).
- **중국어로 답하던 문제**: 시스템 프롬프트와 tool-loop 안내에 `항상 자연스러운 한국어로만 답변하세요. 중국어(간체/번체)나 영어로 답하지 마세요` 규칙을 명시했습니다.
- **`aki_agent/cli.py` `cmd_remote_api`의 `ApprovalRunner`에 `shell_executor`·`config`·`base_dir` 연결**: 트레이 `_build_approval_runner`와 동일하게
  승인된 `shell.exec` 등이 CLI 리모트 API 모드에서도 실제로 실행되도록 했습니다.
- **Windows CI 간헐 실패 수정 (`aki_agent/remote_api.py` `one_time_pin_remaining`)**: 부동소수점 monotonic 오차로 남은 TTL이 발급값을 아주 조금 넘는 값(`300.00000000000006`)을 돌려주지 않도록 `_one_time_pin_ttl` 상한으로 클램프했습니다.

## 5. 버전 범프 & 테스트
- 버전 `1.15.4` 일관 갱신: `aki_agent/__init__.py`(`__version__`·docstring), `config/agent.example.json`,
  `README.md`, `web/index.html`(제목·배지), `web/manifest.json`·`web/manifest.webmanifest`(설명),
  `web/sw.js` 캐시 `aki-remote-najeon-v1154`, 기존 테스트 버전 계약 문자열.
- 기존 테스트 계약 갱신: 버전 문자열 `1.15.3 → 1.15.4`(업데이트 테스트의 "다음 버전" 픽스처는 `1.15.4 → 1.15.5`),
  `max_tool_rounds` 기본값 4 → 12 계약(`tests/test_v160_tool_loop_pilot_link.py`).
- 신규 `tests/test_v1154_tool_rounds_12.py`:
  - `DEFAULT_MAX_TOOL_ROUNDS == 12`, `MAX_TOOL_ROUNDS_LIMIT == 20`, `clamp_max_tool_rounds` 1..20 클램프
  - 5~8라운드 멀티스텝 도구 호출이 정상적으로 `final`에 도달
  - 12라운드 초과 시 `max_rounds`로 안전 중단하고 완료 단계 요약(`1) ... 완료 · 2) ... 완료`) 포함
  - 동일 도구·인자 연속 3회 시 3번째는 실행하지 않고 `loop_detected`로 조기 중단 + 완료 단계 요약
  - 예전 설정 `max_tool_rounds: 4`(버전 1.15.3 이하) → 12 마이그레이션, v1.15.4 이상 명시값·다른 값 보존
  - 시스템 프롬프트·tool-loop 안내에 실제 `Desktop`·`Downloads`·`Documents` 절대 경로와 한국어 전용 규칙 포함
  - cli.py `ApprovalRunner`의 `shell_executor` 연결 확인

## 한계 (솔직히)
- 자동 테스트는 모의 tool-call 클라이언트로 검증했고, 실제 `qwen2.5:7b`가 12라운드 안에 폴더 생성·캡처까지
  마치는지는 실기기에서 확인해야 합니다. 모델이 도구를 전혀 다른 인자로 계속 바꿔 호출하면 루프 감지는 걸리지 않고
  12라운드 상한에서 멈춥니다(이때도 완료 단계 요약은 표시됩니다).
