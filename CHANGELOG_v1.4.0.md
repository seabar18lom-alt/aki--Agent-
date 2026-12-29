# aki-agent v1.4.0 변경 사항 (2026-12-29)

하연님이 2026-12-29 21:22 KST에 `v1.4.0` 우선순위로 고른 **「Voice 2.0 + HUD 미니 상태창 먼저」**를 구현했습니다.
오픈울트론(`OpenUltron`)은 **UX 아이디어만 참고**했고 원본 코드·모델·가중치는 복사하지 않았습니다.
**v1.2.0 보이스 전용 규칙은 그대로 유지**합니다 — 텍스트 대화창과 `대화창 열기` 버튼은 부활하지 않았고, HUD에도 텍스트 입력칸이 없습니다.

## 1) 호출어 안정성 — 워치독 자동 재시작 · 회전 로그 · 원격 진단

### 워치독 (`aki_agent/wake_word.py`)
- 오늘 게임 중 `"아키야"` 무응답 제보를 해결하기 위한 자동 재시작입니다.
- `WakeWordListener`의 마이크 세션이 **오류로 끝나면**(마이크 열기 실패, 입력 읽기 오류 3회 연속, 입력 스트림이 `watchdog_stall_sec`(기본 20초) 동안 빈 청크만 반환하는 멈춤, 예기치 않은 예외) 리스너 스레드가 **지수 백오프**로 다시 세션을 엽니다.
  - `watchdog_enabled`(예시 설정 기본 `true`) · `watchdog_backoff_sec`(기본 1.0초) · `watchdog_backoff_max_sec`(기본 30.0초, **상한**) · `watchdog_stall_sec`(기본 20초) · `watchdog_reset_after_sec`(기본 60초).
  - `compute_restart_delay(attempt, base, max)` = `min(max, base × 2^(attempt−1))` (1→2→4→8→16→30→30…).
  - 안정 구간(`watchdog_reset_after_sec`) 이상 유지된 세션이 끝나면 백오프 횟수를 초기화합니다.
  - `on_restart(attempt, delay, reason)` 콜백으로 트레이 앱이 상태 문구·툴팁을 동기화합니다(같은 오류 토스트는 60초에 한 번만).
  - 테스트용 스크립트 오디오 소스처럼 정상 스트림 종료(`read_chunk() → None`)는 오류가 아니므로 재시작하지 않습니다.
- 진단 스냅샷(`listener.diagnostics()` / `wake.status`)에 `state`(running/paused/restarting/stopped), `watchdog_enabled`, `restart_count`, `last_restart_reason`, `last_restart_delay`, `restart_history`(최근 10건), Voice ID 검증 횟수·거부 횟수를 추가했습니다.

### 회전 파일 로그 (`aki_agent/wake_log.py` → `logs/wake_word.log`)
- `logging.handlers.RotatingFileHandler`로 **512KB × 백업 3개**까지 회전합니다.
- 기록: `start`(장치·STT·호출어) / `stop` / `error`(요약 200자) / `restart`(시도 횟수·지연·이유·상한) / `device`(실제 열린 장치·요청 장치·폴백 경고) / `level_summary`(15초 간격 표본 수·평균·최대) / `transcript`(길이·호출어 일치 여부·미리보기) / `voice_id`(통과 여부·사유·유사도·임계값).
- **원본 오디오 저장 금지**: 로거 API에 오디오 바이트를 넘기는 인자 자체가 없고, 전사문은 공백 정리 + **숫자 마스킹(`#`) + 최대 24자 미리보기**만 남깁니다. 입력 레벨도 청크마다 쓰지 않고 요약만 기록합니다.

### 원격 우체통 `wake.status` (`aki_agent/job_watcher.py`)
- `ALLOWED_ACTIONS`에 **읽기 전용 `wake.status`** 추가(10번째 액션). 상태를 바꾸지 않고 스냅샷만 반환합니다.
- 응답: `listener_running`, `paused`, `state`, `device`, `requested_device`, `stt`, `watchdog_enabled`, `restart_count`, `last_restart_reason`, `recent_restarts`(최근 5건), `last_error`(200자 요약), `phrase_hits`, `voice_id_enabled/profile/threshold`, `last_wake_status`, `version`, `timestamp`.
- `JobWatcher(wake_status_provider=...)`가 없으면 `available: false`와 안내 문구만 돌려줍니다(크래시 없음). `TrayController.wake_status_snapshot()`을 `start_remote_services()`에서 자동 연결합니다.

## 2) Voice ID — 내 목소리 본인인증 (`aki_agent/voice_id.py`)

- **오픈울트론 원본 코드 복사 금지 / exe 용량 폭증 방지**: `torch`·`onnxruntime`·`resemblyzer`를 추가하지 않았습니다. `numpy`가 이미 있으면 numpy FFT로, 없으면 **표준 라이브러리만**(자체 radix-2 FFT)으로 동작합니다. PyInstaller hiddenimports에 모듈만 추가했습니다.
- **특징 벡터(경량 MFCC 유사)**: 32ms 프레임(16kHz 512샘플, 홉 16ms) + pre-emphasis + Hamming 창 → FFT → 포만트 구간(60~3500Hz) 20개 멜 대역 로그 에너지 → 프레임 평균 제거 → DCT-II 케프스트럼 c1..c13의 **평균·표준편차 26차원** → L2 정규화. 말소리 구간만 사용합니다.
- **등록(3문장)**: 설정 창 → `음성 호출` 탭 → `🎙️ 내 목소리 3문장 등록` → 문장 3개를 하나씩 녹음(최대 6초, 말 끝난 뒤 1초 조용하면 자동 종료, 0.8초 미만은 다시 녹음 안내) → `등록 저장` → `config/voice_profile.json`에 **특징 벡터만** 원자적으로 저장(원본 오디오 없음). `프로필 삭제` 버튼도 있습니다.
- **검증**: 호출어(`아키야` 등)가 인식됐을 때만 그 발화의 오디오로 코사인 유사도를 계산해 등록 문장 임베딩·중심 벡터와의 최댓값이 임계값 이상이면 통과, 아니면 무시합니다(연속 대화 중 질문 문장은 그대로 통과).
  - 프로필 없음 → 통과(`no_profile`), 0.8초 미만 → 판정 불가 통과(`too_short`), 말소리 없음 → 통과(`no_speech`), 검증 예외 → 통과(무응답 방지).
  - 설정: `config.voice_id` = `{enabled: false(기본), threshold: 0.70(0.30~0.98 클램프), profile_path: "config/voice_profile.json", min_duration_sec: 0.8, enroll_sentences: [3문장]}`.
  - **기본 꺼짐(`enabled=false`)** — 미등록·미사용 시 기존 호출어 동작에 영향이 전혀 없습니다.
- **UI**: 설정 `음성 호출` 탭에 켜기/끄기 체크박스, 임계값 입력(0.30~0.98), 프로필 상태(등록됨/미등록·문장 수·차원·생성 시각·경로), `🎙️ 내 목소리 3문장 등록`·`프로필 삭제` 버튼, 한국어 3문장 등록 안내를 추가했습니다.
- **한계(솔직히 안내)**: 신경망 화자 모델(오픈울트론은 WeSpeaker ResNet34 ONNX 사용)이 아니라 고전 스펙트럼 통계 특징이라 **정확도가 낮고 녹음 환경·마이크·목 상태가 바뀌면 유사도가 흔들릴 수 있습니다.** 같은 마이크·조용한 환경에서 등록하고, 임계값을 조정하거나 다시 등록해야 할 수 있습니다. 이 한계는 설정 UI 안내문과 README에도 적었습니다.

## 3) 울트론형 HUD 미니 상태창 + v0.4 외형 슬롯 계약

### `aki_agent/appearance_bridge.py`
- 2026-12-29 확정 신호 규격 그대로: `{"type":"appearance:state","base":"idle|talking|working","emotion":"neutral|happy|sad|angry|surprised|embarrassed","durationMs":4000,"rms":0.0}`.
- `AppearanceBridge`: `emit(...)` / `dispatch(JSON 또는 dict)` / `subscribe(cb)` / `emit_wake_state(wake_state)`(idle·listening→idle, thinking→working, speaking→talking) / `to_json()`. 선택적 `state_path`(`outputs/hud/appearance_state.json`)에 원자적으로 한 줄 JSON 기록.
- **프로토타입 키 방어**: `constructor`·`__proto__`·`prototype`·`toString`·`valueOf`·`hasOwnProperty` 등이 `base`/`emotion` 값으로 들어와도 뚫리지 않고 각각 `idle`/`neutral`로 대체합니다. 화이트리스트(`tuple`/`frozenset`)만 통과.
- `rms`는 숫자만 허용(bool·NaN·Inf·문자열 → 0.0) 0.0~1.0 클램프, `durationMs`는 유한한 숫자만 허용(0 이하는 ‘유지’=0, 잘못된 값은 기본 4000ms).

### `aki_agent/hud_window.py`
- 트레이 메뉴 **`📊 HUD 상태창`**(체크형)으로 열고 닫습니다. 어두운 다크 테마(`#0B1220`), 보이스 전용 — **텍스트 입력칸·대화창·QLineEdit/QTextEdit/QPlainTextEdit 없음**.
- **좌/중앙 아키 외형 슬롯**: `APPEARANCE_SLOT_BG = "#00000000"` 투명 배경 예약 영역(자동 채우기 끔, `WA_TranslucentBackground`). `v0.4.zip` 외형 팩이 들어오기 전까지 상태별 색(idle 하늘·talking 앰버·working 바이올렛)과 `rms`·감정 오버레이에 반응하는 미니 오브/링 플레이스홀더를 그립니다. 아직 TTS 실측 RMS가 연결되지 않아 `talking` 중에는 합성 맥동으로 자리 표시합니다(외형 팩 연결 시 `AppearanceBridge`의 실제 `rms`를 그대로 받음).
- **우측 컴팩트 패널**: CPU · RAM · GPU · VRAM · 현재 Ollama 모델(`7b`/`14b` 표기 + 이름) · 호출어 리스너 상태(대기/일시정지/재시작/꺼짐, 재시작 횟수, 마이크) · Voice ID ON·OFF(프로필 등록 여부·임계값). `system_stats.SystemStatsProvider`(v1.3.0, TTL 2초)와 `ollama_models`·`wake_status_snapshot`을 재사용합니다.
- 갱신은 **1.5초 주기 비차단**: 수집(`nvidia-smi` 포함)은 워커 스레드에서 돌고 Qt 시그널로 UI에 전달합니다. 창을 닫으면 갱신 타이머와 오브 애니메이션 타이머를 모두 정지합니다.
- 호출 팝업 상태가 바뀔 때마다 `AppearanceBridge`로 `appearance:state`가 브리지되어 HUD 배지·오브·상태 파일이 함께 갱신됩니다.

## 4) 버전 · 설정 · 패키징 · 테스트 · 수정 파일

- 버전: `aki_agent/__init__.py` `__version__ = "1.4.0"`, `config/agent.example.json` `version: "1.4.0"` + `wake_word` 워치독 키 5개 + `voice_id` 섹션 추가(기존 `agent.json`은 병합 로드라 그대로 호환).
- `AkiAgent.spec` hiddenimports: `aki_agent.wake_log`, `aki_agent.voice_id`, `aki_agent.appearance_bridge`, `aki_agent.hud_window` 추가. `requirements.txt` 변경 없음(경량 유지).
- 수정/추가 파일:
  - 신규: `aki_agent/wake_log.py`, `aki_agent/voice_id.py`, `aki_agent/appearance_bridge.py`, `aki_agent/hud_window.py`, `CHANGELOG_v1.4.0.md`, `tests/test_v140_voice2_hud.py`
  - 수정: `aki_agent/wake_word.py`, `aki_agent/job_watcher.py`, `aki_agent/config.py`, `aki_agent/tray_app.py`, `aki_agent/__init__.py`, `config/agent.example.json`, `AkiAgent.spec`, `README.md`, 기존 버전 계약 테스트들(1.4.0으로 갱신)
- 신규 테스트 `tests/test_v140_voice2_hud.py`: 워치독 재시작·지수 백오프 상한·안정 구간 리셋·비활성 모드, 회전 로그(회전·원본 오디오 미저장·숫자 마스킹·레벨 요약), `wake.status` 화이트리스트·응답·공급자 없음, Voice ID 등록·본인 매칭·타인 거부·짧은 발화 통과·미등록 기본 통과·임계값 클램프·프로필 손상/삭제, AppearanceBridge 정규화·RMS 클램프·duration 검증·프로토타입 키 방어·파일 브리지, HUD 패널 문구·비대화(텍스트 입력 없음)·타이머 정지(Qt offscreen), 트레이 `📊 HUD 상태창` 메뉴·보이스 전용 회귀 없음.
- **임시/한계 공개**:
  1. Voice ID는 경량 스펙트럼 특징 기반(신경망 아님) — 위 2절 한계 참고.
  2. HUD 중앙 슬롯은 `v0.4.zip` 외형 팩 받기 전까지 플레이스홀더 오브/링이며, `talking` RMS는 합성 맥동입니다.
  3. 워치독은 “빈 청크 지속”으로 멈춤을 감지합니다. 드라이버가 아예 다른 방식으로 고착되면 사용자가 트레이 토글/재실행으로 복구해야 할 수 있습니다.
  4. 실제 마이크·Windows에서의 녹음 품질/워치독 동작은 자동 테스트가 불가능해(오프스크린·가짜 소스만 검증) 실기기 확인이 필요합니다.
