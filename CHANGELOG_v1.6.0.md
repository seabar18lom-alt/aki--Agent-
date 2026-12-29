# aki-agent v1.6.0 변경 사항 (2026-12-29)

하연님이 2026-12-29 22:07 KST에 승인한 **「말로 다 시키는 연결부 완성 — LLM tool-call 루프 · Pilot 자연어 연결 · 간결 답변 모드」**를 구현했습니다.
오픈울트론(`OpenUltron`)은 **UX 아이디어(간결·ADHD 모드식 짧은 답변, 도구 호출 루프)만 참고**했고 원본 코드는 복사하지 않았습니다.
`v1.2.0` **보이스 전용 규칙은 그대로 유지**합니다 — 텍스트 대화창과 `대화창 열기` 버튼은 부활하지 않았습니다.

## 1) LLM tool-call 루프 — `aki_agent/tool_loop.py`, `aki_agent/brain.py`, `aki_agent/tool_registry.py`

### 흐름
- `Brain.chat` 순서: `Skydive PC 제어` → **`instant_router` 즉답(0.1초 경로 유지)** → **`tool_loop`(v1.6.0)** → 기존 일반 LLM 흐름(로컬 Ollama/하이브리드 외부 API).
- `ToolRegistry.tool_schemas()`를 Ollama `/api/chat`의 **`tools` 파라미터**로 넘기고, 응답의 `message.tool_calls`를 읽어
  `ToolRegistry.invoke(name, args, approval_queue=...)`로 실행한 뒤 결과를 `role="tool"` 메시지로 다시 LLM에 먹여
  최종 한국어 답변을 받는 **멀티턴 tool-call 루프**입니다.
- 클라이언트는 교체 가능합니다: `OllamaToolClient`(기본, `brain.tool_loop.provider="ollama"`),
  `OpenAICompatibleToolClient`(Gemini/OpenAI 호환 `tools`, `provider="fallback_api"`, 민감 정보 패턴은 외부 전송 차단),
  테스트용 모의 클라이언트(`Brain(tool_loop_client=...)`).
- `ToolSpec`에 JSON Schema `parameters` 필드를 추가해 `tool_schemas()`가 실제 인자 형식을 싣습니다.

### 안전 가드 (전부 필수 · 실패 폐쇄)
| 가드 | 동작 |
|---|---|
| 최대 tool-call 라운드 | `brain.tool_loop.max_tool_rounds` **기본 4** (1~8로 클램프). 상한에 닿으면 더 LLM을 부르지 않고 한국어 안내와 함께 `status="max_rounds"`로 안전 종료 |
| 승인 필요 도구 | `ToolRegistry.invoke()`가 `approval_required=True`(고위험 도구·삭제/외부 연락/결제/전원 제한 패턴)를 돌려주면 **자동 실행 0건**, 즉시 루프를 멈추고 `ApprovalQueue`(`tool_call` 항목)의 승인 번호가 담긴 한국어 승인 안내 반환 |
| 미지원·오류·타임아웃 폴백 | 모델이 tool-call을 지원하지 않거나(HTTP 400 등) API 오류·타임아웃·응답 형식 오류면 `ToolLoopUnsupported`/`ToolLoopClientError` → `Brain.chat`이 **기존 일반 채팅 응답으로 안전 폴백** (크래시 없음) |
| 즉답 경로 유지 | 시각·날짜·CPU/RAM/GPU/VRAM·현재 모델 질문은 기존 `instant_router`가 먼저 0.1초 즉답 (tool-call 루프 안 거침) |

### 기본 읽기 전용 도구 `list_directory` (`SafeDirectoryLister`)
- `file_access.allowed_roots`(기본 `workspace`) 안에서만 파일·폴더 **이름·종류·크기** 목록을 반환합니다(파일 내용은 읽지 않음).
- **`..` 경로 탈출**, Windows식 `..\\` 백슬래시 탈출, 허용 루트 밖 절대경로, 허용 루트 밖으로 향하는 심볼릭 링크를 차단합니다.
- **민감 경로·민감 파일 이름**(`.env`, `token.json`, `*.key`, `*.pem`, `*secret*`, `*password*`, `credentials*`, `.git`, `.ssh`, `.gnupg`, `.aws`, `secrets` 등)은 접근 자체를 차단하고 목록에서도 숨깁니다.
- 결과는 `max_list_entries`(기본 200, 최대 500) 안에서만 반환하며 초과 시 `truncated=true`.
- 기존 `time.now`, `system.stats`, `ollama.list_models`, `ollama.switch_model` 도구를 tool-call 스키마와 함께 재사용합니다.

## 2) 음성/Brain → `PilotEngine` 자연어 연결 — `pilot.execute` 도구

- `ToolRegistry`에 **`pilot.execute`** 도구를 등록합니다(`register_pilot_tool`, `build_assistant_tool_registry`).
  LLM이 화면 제어가 필요하다고 판단하면 `pilot.execute(commands=[...])`를 호출하고, 핸들러는 **오직 기존 `PilotEngine.run()`만** 호출합니다.
- **v1.5.0 안전 가드 우회 불가**: 최대 8스텝(`config.pilot.max_steps`), 5분 유휴 타임아웃, `Esc` 두 번·마우스 40px 긴급 정지,
  비밀번호/민감 필드 차단, 위험 버튼·위험 단축키·Enter 제출 승인 게이트, 한 번에 한 실행 모두 그대로 적용됩니다.
  LLM이 인자로 `max_steps`를 넘겨도 **설정값보다 낮출 때만 반영**하고 설정값을 높일 수 없습니다.
- 실행 중 `AppearanceBridge`가 **`working` → 완료/승인 대기/중단 시 `idle`**로 전이합니다(엔진의 `finally` 경유).
- 결과는 자연스러운 한국어 한두 문장으로 변환합니다(`format_pilot_result_ko`):
  - `completed` → "화면 제어를 마쳤어요. …"
  - `approval_required` → "승인이 필요한 동작이 있어서 자동으로 실행하지 않고 멈췄어요. 승인해 주시면 실행할게요. (승인 번호: …)" — 루프 즉시 중단
  - `stopped(reason)` → `kill_switch_esc`(긴급 정지 Esc 두 번), `kill_switch_mouse`(마우스 40px), `manual_stop`, `idle_timeout`(5분),
    `max_steps`(최대 스텝 상한), `sensitive_field`(비밀번호 같은 민감 입력칸), `target_not_found`, `target_ambiguous`,
    `skydive_unavailable`, `disabled`, `driver_error` 등 원인별 한국어 안내 — 루프 즉시 중단(LLM이 성공으로 지어내지 않음)
- **트레이 배선**: `TrayController._default_brain`이 기존 `pilot_engine`을 `pilot.execute` 도구에 연결하고
  `list_directory`·`system.stats`·`ollama.list_models`·`ollama.switch_model` 도구 레지스트리와 공용 `ApprovalQueue`를 `Brain`에 넘깁니다.
  CLI `build_components`도 같은 기본 도구 레지스트리(파일럿 제외)를 `Brain`에 연결합니다.

## 3) 간결 답변 모드 — `brain.concise_mode`

- `config.brain.concise_mode` **기본 `false`**. 설정 창 **`하이브리드 LLM`** 탭에 체크박스
  **「간결 답변 모드 — 핵심 결론·다음 행동부터 짧게 (brain.concise_mode)」**를 추가하고 `save_tray_settings`가 `config/agent.json`에 저장합니다.
- 켜면 `build_system_prompt(..., concise_mode=True)`가 시스템 프롬프트에 다음 규칙을 추가합니다:
  **"간결 모드(concise_mode): 핵심 결론 → 다음 행동 한 줄부터 짧고 분명하게 말하고, 불필요한 서론·반복·장황한 설명은 생략하세요."**
- 꺼져 있으면(기본) 기존 프롬프트와 완전히 동일합니다.

## 4) 버전 · 설정 · 패키징 · 테스트 · 한계

- 버전: `aki_agent/__init__.py` `__version__ = "1.6.0"`, `config/agent.example.json` `version: "1.6.0"` +
  `brain.concise_mode`·`brain.tool_loop`(`enabled: true`, `max_tool_rounds: 4`, `provider: "ollama"`) 추가. 기존 `agent.json`은 병합 로드로 호환.
- `AkiAgent.spec` hiddenimports에 `aki_agent.tool_loop` 추가. `requirements.txt` 변경 없음(무거운 패키지 추가 없음).
- 수정/추가 파일:
  - 신규: `aki_agent/tool_loop.py`, `CHANGELOG_v1.6.0.md`, `tests/test_v160_tool_loop_pilot_link.py`
  - 수정: `aki_agent/brain.py`, `aki_agent/tool_registry.py`, `aki_agent/tray_app.py`, `aki_agent/config.py`, `aki_agent/cli.py`,
    `aki_agent/__init__.py`, `config/agent.example.json`, `AkiAgent.spec`, `README.md`, 기존 버전 계약 테스트들(1.6.0으로 갱신)
- 신규 테스트 `tests/test_v160_tool_loop_pilot_link.py`: 정상 tool-call 루프(`time.now`·`system.stats`·`list_directory`),
  Ollama `/api/chat` 요청에 `tools` 포함·`tool_calls` 파싱, `list_directory` 경로 탈출(`..`·절대경로·심볼릭 링크)과 민감 경로 차단,
  고위험 도구·제한 패턴 도구 `approval_required` 즉시 중단과 `ApprovalQueue` 등록(자동 실행 0건), `max_tool_rounds` 상한 안전 종료와 클램프,
  tool-call 미지원·오류·타임아웃 시 일반 LLM 폴백, `pilot.execute` 정상 완료·`working→idle` 전이·위험 동작 승인 대기(실행 0건)·
  민감 필드 차단·긴급 정지 중단·`max_steps` 상향 시도 차단, `TrayController` 배선, `concise_mode` ON/OFF 시스템 프롬프트와 설정 저장,
  `v1.2.0` 보이스 전용 회귀 없음.
- **임시/한계 공개**:
  1. 실제 Ollama 모델(`qwen2.5:7b` 등)의 tool-call 품질과 실제 PC의 Skydive+`PilotEngine` 실기기 동작은 자동 테스트(Linux·모의 클라이언트·`FakeDriver`)로 검증할 수 없어 실기기 확인이 필요합니다. 모델이 tool-call을 지원하지 않으면 일반 채팅으로 조용히 폴백합니다(기능 저하만 있고 크래시 없음).
  2. `pilot.execute` 승인 후 실행은 v1.5.0의 `PilotEngine.execute_approved(action_id)` 경로를 그대로 쓰며, 승인 UI는 아직 CLI 승인 큐(`pending_actions.json`) 수준입니다. 트레이에 별도 승인 버튼 UI는 추가하지 않았습니다.
  3. tool-call 루프는 `Brain.chat`(트레이·호출 팝업·원격 채팅·CLI 대화)에만 연결했고, 멀티스텝 `AgentLoop`/`RemoteTaskRunner`의 `Brain`에는 기본 도구 레지스트리를 붙이지 않았습니다(기존 동작 보존).
  4. `list_directory`는 파일 내용·검색은 하지 않는 이름 목록 전용이며, Windows 실기기 경로 구분자·드라이브 문자 탈출은 POSIX 단위 테스트로만 검증했습니다.
