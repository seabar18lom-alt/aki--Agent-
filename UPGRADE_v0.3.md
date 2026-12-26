# aki-agent v0.3.0 업그레이드 안내 (v0.2.1 → v0.3.0)

작성: 2026-12-24 (KST) · 대상: Windows 11 Pro PC (`C:\work\aki-agent` 등)
한 줄 요약: **GPT-SoVITS 목소리 플러그인 + 로컬 Ollama/무료 Gemini 하이브리드 두뇌(민감정보 가드) + 아키 말투 + 안전한 로컬 파일/명령 보조**를 묶었습니다. 기존 `config/agent.json`·`memory`·`outputs`를 지우지 않고 덮어쓰면 됩니다.

---

## ① 5단계 이내 변경 요약

1. **목소리 (GPT-SoVITS v5)**: `aki_agent/gpt_sovits_plugin.py` 추가 — 로컬 `http://127.0.0.1:9880/tts` POST 호출(URL·레퍼런스 경로·언어·문장분할·속도 설정 가능). 서버 꺼짐/타임아웃/5xx/JSON 오류/레퍼런스 누락 시 예외로 죽지 않고 **edge_tts 자동 폴백**(로그·`SynthesisResult.detail`에 표시), edge_tts도 없으면 오프라인 알림음. `assets/aki_ref_10s.wav`(원본 `aki-s03-t1.wav` 0.48~6.00초 + 6.72~13.00초, 무음 0.72초 제거, 11.80초 모노 48kHz)와 `assets/aki_ref_10s_README.md` 포함.
2. **하이브리드 두뇌 + 프라이버시 가드**: `brain.py` — 기본 모델 `qwen2.5:7b` 통일, 설정 가능한 복합 요청 조건(길이 140자↑, 키워드+30자↑, 목록 3줄↑, 물음표 2개↑)에서 **`GEMINI_API_KEY`가 있고 일일 비용 상한 이내일 때만** Gemini OpenAI 호환 API로 에스컬레이션. 키 없음/상한 초과/API 실패 시 로컬 Ollama 유지·폴백. 외부 API 호출 직전 **민감 패턴(API 키·토큰·비밀번호·주민번호/카드번호 모양) 감지 시 로컬 강제 유지**. `config/agent.json`(v0.2.1 기본값 그대로인 항목)은 로드 시 v0.3 기본값으로 자동 이전(사용자 지정값은 유지).
3. **아키 말투**: `build_system_prompt()`와 `config/persona.aki.example.json`에서 "헤드리스 보이스 작업 에이전트·정중한 한국어" 문구를 빼고 차분·친근한 해요체 아키 대화체로 변경. `[확정]` 정체성·확정 전 제안 단정 금지·승인 게이트·민감정보 출력 금지 가드는 유지.
4. **로컬 파일 보조 (`file_worker.py`)**: `file_access.allowed_roots`(기본 `workspace`) 화이트리스트, `..`/심볼릭 링크 탈출 차단, `.env`·`client_secrets.json`·`token.json`·`*.key`·`*.pem`·`credentials*`·`*secret*`·`*password*` 등 읽기·쓰기 차단, 목록·읽기(200KB 상한)·검색·새 파일 쓰기, 기존 파일 덮어쓰기는 `file_overwrite` 승인 대기(또는 `--overwrite` 명시), 삭제는 기본 비활성(`allow_delete=false`)이며 켜도 `file_delete` 승인 필수.
5. **로컬 명령 보조 (`cmd_worker.py`) + CLI 연결**: cwd를 `allowed_roots` 안(기본 `workspace`)으로 고정. `dir`/`echo`/`type`(민감 파일 제외)/`python --version`/`node -v`/`git status`/`git log -n` 등 안전 목록만 즉시 실행, `format`·`diskpart`·`rmdir /s`·`rd /s`·`del /s`·`reg delete`·`netsh`·`shutdown`·`powershell -enc`·`iex`·`curl|sh`·`rm -rf` 등은 **승인과 무관하게 차단**, 그 외 모든 명령은 `cmd_execute` 승인 대기→실행. 타임아웃 30초, 출력 8,000자 제한, 자식 프로세스 환경변수에서 `*KEY*`·`*SECRET*`·`*TOKEN*`·`*PASSWORD*` 제거. CLI `file`/`cmd` 서브커맨드, 메뉴 8·9번, `approvals approve <ID> --execute`가 `file_overwrite`·`file_delete`·`cmd_execute`도 처리. `check_env.py`에 GPT-SoVITS 레퍼런스/서버·GEMINI_API_KEY 점검 추가. 단위 테스트 29 → **74개**.

### ⚠️ 무료 Gemini API 프라이버시 안내 (기본 정책)

- **무료 Gemini API는 입력이 서비스 개선·모델 학습에 활용될 가능성이 있습니다.** 비밀번호·API 키·주민등록번호·카드번호·계약서 원문 등 민감 정보를 절대 넣지 마세요.
- **가드 적용**: `brain.py`가 외부 API 전송 직전에 대화(사용자 메시지·최근 기록·요약)의 민감 패턴을 검사해 감지 시 **외부 API 호출을 취소하고 로컬 Ollama로 강제 유지**합니다(`routing_reason: sensitive_guard_local`). 단순 요청에서 Ollama가 꺼져 API 폴백을 시도할 때도 같은 가드가 막습니다.
- **로컬 파일 원문 기본 정책**: `file_worker.py`로 읽은 파일은 콘솔/파일 작업에만 쓰이며 **하이브리드 외부 API로 자동 전송되지 않습니다**(`file_access.never_send_to_external_api: true`, 코드상 연결 없음). 파일 내용을 사용자가 직접 `chat`에 붙여넣는 경우에만 위 가드를 거친 복합 요청 조건에 따라 전송 후보가 됩니다. 원문을 외부로 보내고 싶지 않으면 붙여넣지 마세요.
- `api_usage.json`에는 일자별 추정 비용만 저장하며, 키 값은 어디에도 저장하지 않습니다. 환경 변수 `GEMINI_API_KEY`로만 지정하세요.

---

## ② 임시·가짜 처리 및 취약 지점 3곳

> 아래는 실제 한계를 숨기지 않기 위한 기록입니다.

1. **GPT-SoVITS 실서버 응답은 모킹으로만 검증됨**
   - `gpt_sovits_plugin.py`는 표준 `api_v2.py` `/tts` POST JSON(`text`, `text_lang`, `ref_audio_path`, `prompt_text`, `prompt_lang`, `text_split_method`, `media_type` 등)을 가정합니다. GPT-SoVITS v5/v5Pro의 실제 필드명·응답 Content-Type이 다르면 오류로 처리되어 **edge_tts로 폴백**됩니다(죽지 않음). 실기기에서 첫 `tts` 테스트로 반드시 확인 필요.
   - 레퍼런스 컷은 노래(무반주 보컬) 구간이라 말하기 억양이 살짝 묻어날 수 있고, `prompt_text`가 실제 발음과 어긋나면 품질이 떨어집니다. 원본 0.48~6.00초/6.72~13.00초 컷과 텍스트는 자동 무음 분석 후 수동 경계 확인으로 정했지만, 사람이 직접 들어 확정한 것은 아닙니다.
2. **민감정보 가드·파일/명령 차단은 패턴 기반 방어선(완전 샌드박스 아님)**
   - 민감 패턴은 알려진 키 형식·번호 모양 중심이라 새 형식의 키, base64/암호화 값, 띄어쓰기 변형은 놓칠 수 있고, `password manager` 같은 무해한 문장이 걸려 에스컬레이션만 막힐 수 있습니다.
   - `cmd_worker`는 cwd 고정·블랙리스트·환경변수 제거만 하고 **OS 수준 격리(컨테이너/제한 계정)는 아닙니다.** 승인된 명령(예: 승인된 Python 스크립트)은 OS 권한 범위에서 허용 폴더 밖 파일에도 접근할 수 있어, 승인 전에 명령 문자열을 꼭 확인해야 합니다. 블랙리스트도 우회 가능한 표현(변수 조합·인코딩)을 모두 막지는 못합니다. 또한 `pending_actions.json`의 `file_overwrite` 승인 payload에는 덮어쓸 **파일 내용이 평문**으로 저장되니, 이 파일을 외부에 공유하지 마세요.
   - Linux 샌드박스에서는 Windows cmd 내장 `type`/`dir` 실행을 그대로 재현할 수 없어 분류·인자 검증 로직만 단위 테스트했고, 실제 실행은 Windows PC에서 확인해야 합니다.
3. **하이브리드 비용 추정·라우팅·자동 설정 이전의 한계**
   - 비용은 실제 청구가 아니라 **토큰 추정치**(한글 약 2.5자=1토큰, 출력 `max_output_tokens=300`)이며, 무료 한도·모델 가격·데이터 학습 정책은 Google이 바꿀 수 있습니다. 무료 등급에서는 예상 비용이 0으로 청구될 수도 있지만 상한 계산은 보수적으로 유지합니다.
   - 복합 요청 판정은 길이·키워드 기반이라 미탐(짧지만 어려운 질문은 로컬) 또는 오탐(긴 잡담이 외부 API로)이 가능합니다. `brain.hybrid`에서 조정하세요.
   - v0.2.1→v0.3 자동 이전은 "예전 기본값과 똑같은 항목"만 바꿉니다. 예전에 일부러 `fallback_api.enabled`를 false로 두었다면 이번 자동 이전으로 true가 되므로, 원치 않으면 `config/agent.json`에서 false로 되돌리세요. 반대로 `GEMINI_API_KEY`가 없으면 외부 호출 자체가 일어나지 않습니다.

---

## ③ 테스트 표 (정상 2 · 예외 3 + 실행 결과)

실행 환경: Linux · Python 3.12.16 (`python3 -m unittest discover -s tests -v`) → **74/74 OK** (기존 29 + 신규 45), 전 `.py` `python3 -W error -m py_compile` 통과, `install.bat`·`run.bat` ASCII+CRLF 확인.

| 구분 | 시나리오 | 입력·조건 | 기대 결과 | 관련 테스트(결과) |
|---|---|---|---|---|
| 정상 1 | GPT-SoVITS 서버 정상 음성 합성 | 모킹 `/tts`가 RIFF WAV 반환 | `gpt_sovits`, `used_fallback=False`, WAV 저장, payload에 `ref_audio_path`·`prompt_text`·`text_lang=ko` | `test_success_calls_local_tts_api_and_writes_wav` (OK) |
| 정상 2 | 하이브리드 에스컬레이션 | 복합 요청 + `TEST_GEMINI_KEY` + 상한 내 | `fallback_api`로 호출, `escalated=True`, 비용 기록 | `test_complex_request_escalates_to_api_when_key_and_under_cap` (OK) |
| 정상 2-1 | 아키 말투 시스템 프롬프트 | 예시 페르소나 로드 | "차분하고 친근한", "해요체", 승인 게이트·확정 전 제안 가드 포함, "헤드리스/정중한 한국어" 없음 | `test_system_prompt_uses_natural_aki_tone_and_keeps_guards` (OK) |
| 예외 1 | GPT-SoVITS 서버 꺼짐·타임아웃 | 연결 거부 / Timeout / HTTP 500·JSON 오류 / 레퍼런스 없음 | 예외로 죽지 않고 `edge_tts` 자동 폴백, 로그 경고, `used_fallback=True` | `test_connection_error_falls_back_to_edge_tts`, `test_timeout_falls_back_to_edge_tts`, `test_http_error_and_json_error_fall_back`, `test_missing_ref_audio_falls_back` (모두 OK) |
| 예외 2 | 하이브리드 불가·민감정보 | ① 키 없음 ② 일일 상한 초과 ③ API 실패 ④ `AIza...`·주민번호 포함 ⑤ 단순 요청+Ollama 꺼짐+민감정보 | 모두 외부 API 대신 로컬 Ollama 유지(⑤는 BrainError로 차단), 외부 호출 0건 | `test_complex_without_key_stays_on_local_ollama`, `test_complex_over_daily_cap_stays_on_local_ollama`, `test_complex_api_failure_falls_back_to_local_ollama`, `test_sensitive_guard_blocks_escalation_and_keeps_local`, `test_sensitive_guard_blocks_simple_api_fallback_when_ollama_down`, `test_contains_sensitive_data_patterns` (모두 OK) |
| 예외 3 | 파일/명령 탈출·차단 | ① `../outside`, 절대경로 밖, 심볼릭 링크 ② `.env`·`token.json`·`*.key`·`*secret*`·`*password*` ③ `format c:`·`powershell -enc`·`curl|sh`·`rm -rf` ④ 안전 목록 외 명령 | ①②③ 전부 차단(`FileAccessError`/`CmdBlockedError`), ④ 승인 대기 후 승인 실행만 가능, 승인돼도 블랙리스트는 재차단 | `test_path_escape_and_outside_absolute_blocked`, `test_symlink_escape_blocked`, `test_sensitive_files_blocked_for_read_and_write`, `test_blocked_patterns_always_blocked`, `test_unknown_command_needs_approval_then_executes_after_approve` (모두 OK) |
| 추가 | 파일 쓰기/삭제 승인, 크기 상한, cwd 탈출, 타임아웃, 환경변수 비밀 제거, 출력 잘림, v0.2.1 설정 자동 이전 | 각 단위 테스트 | 기대대로 동작 | `test_file_worker.py`, `test_cmd_worker.py`, `test_hybrid.py` 전체 OK |

> 실기기(Windows·실제 GPT-SoVITS 서버·실제 Gemini API·실제 Ollama) 검증은 이 샌드박스에서 불가하며, 아래 5분 체크리스트로 확인합니다.

---

## ④ Windows PC 5분 체크리스트

0. **처음 3단계**: ① 압축을 기존 `aki-agent` 폴더에 덮어쓰기 해제 → ② GPT-SoVITS의 API 서버(`api_v2.py`, `http://127.0.0.1:9880`) 실행 → ③ `setx GEMINI_API_KEY "무료키"` 입력 후 새 명령 창 열기.
- [ ] `install.bat` 실행 → `check_env.py`에서 `GPT-SoVITS 레퍼런스: 확인됨 (aki_ref_10s.wav)`, `하이브리드 외부 API 키: 환경 변수 GEMINI_API_KEY 설정됨`, `GPT-SoVITS API 서버: 실행 중`(서버 켰을 때) 확인
- [ ] **목소리**: `run.bat tts "안녕하세요, 아키예요." --play` → `[어댑터] gpt_sovits / fallback=False` 확인. GPT-SoVITS 서버를 끄고 다시 실행 → `[보이스 폴백] ... → edge_tts로 자동 폴백합니다` 로그와 `fallback=True` 확인
- [ ] **말투·하이브리드**: `run.bat chat -m "안녕 아키, 오늘 기분 어때?"` → 로컬 `qwen2.5:7b`의 차분·친근한 해요체 응답 확인. 이어 긴 기획 요청(140자↑ 또는 "기획/분석" 포함 30자↑) → `[두뇌] fallback_api/gemini-2.5-flash, 외부 API 에스컬레이션` 확인. `AIza...` 같은 키 모양을 넣은 긴 요청 → `[두뇌] ollama/... (sensitive_guard_local)`로 로컬 유지 확인
- [ ] **파일 읽기/쓰기**: `run.bat file write notes\테스트.txt --text "아키 파일 테스트"` → `run.bat file read notes\테스트.txt`에 내용 출력 → `run.bat file write notes\테스트.txt --text "수정 내용"` → `[pending_approval]` + `run.bat approvals list`에 `file_overwrite` ID 확인 → `run.bat approvals approve <ID> --execute` → 다시 `file read`로 "수정 내용" 확인. `run.bat file read ..\config\agent.json` → 차단 메시지 확인
- [ ] **명령 실행**: `run.bat cmd "echo 안녕"` 즉시 실행 확인 → `run.bat cmd "format c:"` `[차단]`(exit 2) 확인 → `run.bat cmd "pip list"` → `[승인 대기]` ID 확인 → `run.bat approvals approve <ID> --execute` 실행 결과 확인
- [ ] **테스트**: `.venv\Scripts\python.exe -m unittest discover -s tests -v` → 74개 전부 OK 확인

### 되돌리기

- 새 버전을 지우고 v0.2.1 폴더로 되돌리면 됩니다. `config/agent.json`은 덮어쓰기 zip에 포함되지 않아 그대로 남고, v0.3에서 자동 이전은 메모리 상에서만 적용되어 파일을 수정하지 않습니다.
- `GEMINI_API_KEY`를 더 이상 쓰지 않으려면 `setx GEMINI_API_KEY ""` 또는 `config/agent.json`의 `brain.fallback_api.enabled`를 `false`로 두세요.
