# aki-agent v1.3.0 변경 사항 (2026-12-29)

오픈울트론(`OpenUltron`)에서 실측으로 확인한 **실용 강점**을 아키(`aki-agent`)에 흡수했습니다.
오픈울트론 원본 코드는 복사하지 않았고, 설계 아이디어만 참고해 자체 클린 코드로 새로 구현했습니다.
**v1.2.0 보이스 전용 규칙은 그대로 유지**합니다 — 텍스트 대화창과 `대화창 열기` 버튼은 부활하지 않았습니다.

## 1) 도구 레지스트리 + 위험 정책 (`aki_agent/tool_registry.py`)
- **`ToolRegistry`**: 도구 메타데이터(`name`, `description`, `risk_level`, `handler`, `timeout_s`, `requires_approval`, `tags`)를 등록·조회하고, 데코레이터(`@registry.tool(...)`)와 `invoke()`/`run_approved()` 실행 경로를 제공합니다.
- **`RiskPolicy`**: 호출 전에 안전한 기본 정책을 평가합니다(실패 폐쇄).
  - `read_only` → 자동 실행 허용.
  - `local_write` → 기본 허용(정책에서 `allow_local_write=False`면 승인 필요).
  - `high_risk` → **항상 자동 실행 금지**, 승인 필요 플래그(`approval_required=True`)를 반환. `ApprovalQueue`가 있으면 `tool_call` 대기 항목을 자동 생성합니다.
  - 위험등급과 무관하게 이름·태그·설명이 **외부 연락(발송·전송·보내기·업로드·댓글), 삭제(delete·remove·삭제·지우기·덮어쓰기), 결제(결제·구매·송금·이체·환불), 전원(종료·재시작)** 패턴에 걸리면 승인 필요로 승격합니다.
  - 알 수 없는 위험등급은 `high_risk`로 간주합니다.
- **안전한 실행 결과**: 미등록(`not_found`), 비활성(`disabled`), 인자 오류(`error`), 시간 초과(`timeout`), 핸들러 예외(`error`)를 크래시 없이 `ToolCallResult`로 돌려줍니다. 시간 초과는 데몬 스레드 + 이벤트 대기로 구현해 프로세스 종료를 막지 않습니다.
- **기본 도구**(`build_default_tool_registry` / `build_default_tool_registry_from_config`): `time.now`(읽기 전용), `system.stats`(읽기 전용), `ollama.list_models`(읽기 전용), `ollama.switch_model`(로컬 쓰기). `config.tools.disabled` 목록의 도구는 `disabled`로 차단됩니다.

## 2) 즉답 라우터 + 실시간 시스템 상태 (`aki_agent/instant_router.py`, `aki_agent/system_stats.py`)
- **LLM 호출 없는 즉답 라우터 `InstantRouter`**: 64자 이하의 짧은 한국어/영어 질문을 정규식으로 감지해 바로 답합니다.
  - 시각/날짜: `지금 몇 시야?`, `오늘 날짜`, `오늘 무슨 요일`, `what time is it`, `today's date` → `time`/`date`/`datetime` 의도.
  - 시스템 상태: `CPU 사용량 알려줘`, `GPU 상태`, `VRAM 남았어?`, `램 얼마나 썼어?`, `시스템 상태` → `stats` 의도. 묻는 항목(CPU/RAM/GPU)만 골라 읽습니다.
  - 현재 Ollama 모델: `지금 무슨 모델 쓰고 있어?`, `which model are you using` → `model` 의도(14b 이상이면 12GB VRAM 경고 포함).
  - 설치된 모델 목록: `ollama에 설치된 모델 목록`, `installed models` → `installed_models` 의도.
  - `몇 시간 걸려?`, `내일 날씨 어때?`, `노래 추천해줘`, 추천·비교·설명·복합 문장 등은 즉답하지 않고 기존 LLM으로 넘깁니다.
- **실시간 시스템 상태 `system_stats.py`** (읽기 전용):
  - RAM/CPU는 `psutil`이 있으면 사용하고, 없으면 Windows `ctypes GlobalMemoryStatusEx` / Linux `/proc/meminfo`·`loadavg` 표준 라이브러리로 폴백합니다.
  - GPU/VRAM은 `nvidia-smi --query-gpu=name,memory.total,memory.used,memory.free --format=csv,noheader,nounits`로 읽습니다. `nvidia-smi`가 없거나 시간 초과·해석 불가여도 예외 없이 `gpu_error` 사유만 남기고 CPU/RAM은 계속 답합니다.
  - `SystemStatsProvider`는 TTL 캐시(기본 2초)로 반복 질문을 빠르게 처리합니다.
- **`Brain.chat` 연계**: Skydive PC 제어 다음, LLM 앞에서 `_try_instant()`를 호출합니다. 즉답에 성공하면 `provider="instant"`, `model=<intent>`, `routing_reason="instant:<intent>"`로 반환하고 대화 메모리에 기록합니다. 매칭 실패·라우터 예외·빈 응답은 전부 기존 Ollama/Gemini LLM 흐름으로 폴백합니다.
- **설정**: `brain.instant_router.enabled`(예시 설정 기본 `true`), `system_stats_cache_ttl_sec`, `nvidia_smi_timeout_sec`, `ollama_list_timeout_sec`. `brain.instant_router` 키가 없는 기존 `config/agent.json`이나 직접 생성한 `Brain`은 기존 LLM 동작 그대로입니다.

## 3) Ollama 모델 원클릭 스위치 (`aki_agent/ollama_models.py`, 트레이·설정 UI)
- **모델 목록**: 로컬 Ollama `http://127.0.0.1:11434/api/tags` 우선, 실패하면 `ollama list` CLI 폴백으로 설치된 모델 이름·크기를 읽습니다. 둘 다 실패하면 예외 없이 빈 목록과 사유를 반환합니다.
- **원클릭 전환**:
  - **트레이 메뉴 `🧠 Ollama 모델 전환`** 서브메뉴: 설치 모델 목록(현재 모델 `✓`, 14b 이상 `⚠12GB` 표시, VRAM 경고 툴팁)을 클릭하면 즉시 `config/agent.json`의 `brain.ollama_model`을 교체·저장하고 설정을 다시 불러옵니다.
  - **설정 창 → 하이브리드 LLM 탭**: `설치된 모델 (원클릭)` 콤보박스 + `🔄 새로고침` 버튼 + 12GB VRAM 경고 배너 추가. 기존 `Ollama 모델` 입력칸은 그대로 유지합니다.
  - `config/agent.json`이 없으면 예시 설정을 기초로 새로 만들고, **기존 JSON이 손상돼 있으면 `ConfigError`를 내고 원본을 덮어쓰지 않습니다.**
  - 저장 시 `brain.ollama_model`만 바꾸며 음성 가중치·호출어·우체통 등 다른 필드는 그대로 보존하고 원자적 쓰기(`os.replace`)를 사용합니다.
- **12GB VRAM 경고**: 모델 이름/파라미터가 **14b 이상**이거나 **파일 크기 8GB 초과**면 경고합니다. 근거는 RTX 3060 12GB 실측입니다 — `qwen2.5:14b-instruct-q4_K_M`은 적재 시 여유 VRAM 79 MiB · 약 31 tok/s, `qwen2.5:7b`는 여유 VRAM 3,816 MiB · 약 61 tok/s. 게임·GPT-SoVITS 동시 실행 주의 문구를 포함합니다.

## 4) 버전 · 설정 · 패키징 · 테스트
- `aki_agent/__init__.py` `__version__ = "1.3.0"`, `config/agent.example.json` `version: "1.3.0"` + `brain.instant_router` + `tools.disabled` 추가(기존 `agent.json`은 병합 로드라 그대로 호환).
- `AkiAgent.spec` hiddenimports에 `aki_agent.tool_registry`, `aki_agent.system_stats`, `aki_agent.instant_router`, `aki_agent.ollama_models` 추가. `requirements.txt`에 가벼운 `psutil` 추가(미설치 환경도 표준 라이브러리 폴백으로 동작).
- 기존 버전 계약 테스트들을 `1.3.0`으로 갱신하고, 신규 테스트 `tests/test_v130_tool_registry_router.py`를 추가했습니다(정상 + 예외: 고위험/삭제/결제/외부연락 차단·승인 큐, 타임아웃, 비활성, `nvidia-smi` 없음/시간초과/쓰레기 출력, `psutil` 없음 폴백, Ollama 미응답·CLI 폴백, 즉답 라우터 오매칭 방지, Brain LLM 폴백, 설정 손상 방지, v1.2.0 보이스 전용 회귀 없음).
- 전체 테스트 통과 확인.
