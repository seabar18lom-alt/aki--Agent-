# aki-agent v1.16.0 — 🔍 정밀 점검 일괄 수정 (P0 5건 + P1 핵심)

`v1.15.4` 전체 정밀 점검(READ-ONLY)에서 확인된 P0 5건과 P1 핵심 UX·안정성 문제, 그리고 실기기 캡처(07:03 KST)로 추가 확인된 결정적 버그 2건(`dir ~/Desktop` 실패·영어 응답 25초 재생)에 대한 일괄 수정입니다. `v1.2.0` 보이스 전용 PC UI 규칙과 Obscura 미번들 유지는 그대로입니다.

## 묶음 A. 승인 후 결과 회신 파이프라인 + 실패 표시 (P0-1, P0-2, P1-8)
- **요청 출처(origin) 기록** — `aki_agent/tool_registry.py` `sanitize_origin` / `ToolRegistry.invoke(..., origin=)`:
  - `channel`(remote_chat·pc_chat 등)·`user_text`(민감 패턴 마스킹·200자 제한)·`want_speak`만 정리해 승인 대기 payload의 `origin`에 저장합니다.
  - `tool_loop.run_tool_loop(..., origin=)` → `Brain.chat(text, origin=...)` 경로로 `TrayController._remote_chat`·`send_chat`이 origin을 넘깁니다.
- **종료 코드 기반 성공/실패 판정** — `aki_agent/approval_runner.py`:
  - `_result_text_for("shell.exec")`: `rc == 0`이면 `명령 실행 완료 (종료 코드 0, Nms) · <stdout 첫 1~2줄(200자 이내)>`, `rc != 0`이면 `명령 실패 (종료 코드 N) · <stderr 첫 1~2줄>`.
  - `_run_checked`: `executed = status == "executed"`, **`ok = success = executed and rc == 0`**. `rc != 0`이면 `error_code = "nonzero_exit"`, `error`에 stderr 발췌를 담습니다.
  - `stdout_excerpt` / `stderr_excerpt`(마스킹·최대 4KB)·`output_excerpt`·`chat_message`(한 줄 한국어 요약)를 결과에 포함합니다.
  - **최근 승인 실행 결과 인박스** `data/approval_results.json`(원자 저장 `tmp` + `os.replace`, Windows `PermissionError` 재시도, 최근 20건 유지, 평문 시크릿 마스킹)에 성공·실패·거부·차단 결과를 기록합니다(`record_approval_result`·`update_approval_result`·`get_approval_result`).
- **API 확장** — `aki_agent/remote_api.py`, `aki_agent/tray_app.py`:
  - `/api/chat` 응답에 `approval_required`, `approval_id` 포함(`_remote_chat`이 `BrainReply.approval_required/approval_id`를 그대로 전달).
  - `/api/approvals/decide` 응답에 `success`, `ok`, `error_code`, `chat_message`, `output_excerpt`, `audio_url`(가능 시 TTS 합성 — 트레이 `_approval_result_audio`), `origin` 포함 + 결과 인박스 업서트.
  - `GET /api/approvals/result/<action_id>` 추가(인증 필수, action_id 형식 검증, 없으면 404).
  - 트레이 `decide_approval`이 승인 결과를 `LocalMemory`에 `[승인 결과] ...` 한 줄로 기록해 대화 맥락을 유지합니다.
- **웹 UI** — `web/app.js`, `web/index.html`, `web/styles.css`:
  - 승인 처리 직후 홈 채팅창 버블(`appendBubble`, 출력은 접기/펼치기 `<pre>` + 복사 버튼)과 `playAuthenticatedAudio(audio_url)` 자동 회신, 승인 탭 결과 카드(`#approvalResults`) 표시.
  - 승인 진행 중인 `action_id`는 `state.deciding`으로 버튼을 잠가 5초 폴링이 버튼을 다시 활성화하지 않습니다.
  - `/api/chat` 응답이 `approval_required: true`면 승인 배지 갱신·배너 강조(`attention`)·안내 문구 강조.

## 묶음 B. 24시간 세션 토큰 디스크 영속화 (P0-3)
- `aki_agent/remote_api.py`:
  - `data/remote_sessions.json`(인자 `session_store_path` 지원, `.gitignore`의 `data/` 대상)에 **평문 토큰 금지** — `sha256(token)` 해시 + 만료 `expires_at`(epoch `time.time()`)만 저장합니다.
  - `__init__`에서 로드 시 만료분을 버리고 남은 초를 `time.monotonic() + remaining`으로 복원, 최대 32개 제한.
  - `issue_session_token()`·만료 정리·`stop()`에서 원자 저장(Windows `PermissionError` 재시도 포함). 쓰기 실패는 로그만 남기고 메모리 동작 유지.
  - 검증은 `hmac.compare_digest(sha256(provided), 저장된 해시)`.
  - PC 앱 업데이트/재시작 및 `remote.enable` 재기동(서버 재생성) 후에도 폰의 24시간 세션 유지. 1회용 PIN(`_one_time_pin`)은 기존처럼 메모리 전용입니다.

## 묶음 C. 경로·`file.mkdir`·PowerShell·읽기 전용 즉답·언어 가드 (P0-4, P0-5, P1-11 + 추가 2건)
- **허용 루트 통일** — `SafeDirectoryLister(file_cfg, base_dir, tools_cfg=...)`: `tools.file_roots` 우선(없으면 `file_access.allowed_roots`, 그것도 없으면 `Path.home()`). 구버전 기본값 `["workspace"]` 하나만 있는 설정은 사용자 홈을 함께 허용하도록 확장(민감 파일명 숨김 유지, 상대경로는 workspace 우선).
- **`file.mkdir`** — `aki_agent/file_tools.py`: local_write(승인 불필요), 허용 루트 안에서 `..`·민감 이름·심볼릭 링크 탈출 차단, 이미 있으면 `created: false, exists: true`, 같은 이름의 파일이 있으면 거부.
- **`shell.exec` PowerShell 자동 감지** — `aki_agent/shell_tool.py`: `New-Item`·`Get-ChildItem`·`Remove-Item` 등 cmdlet이면 `powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand`(UTF-16LE base64)로 실행합니다.
- **홈 경로 자동 치환** — `shell_tool.rewrite_home_paths`: `~/Desktop`·`~\Desktop`·`$HOME`·`%USERPROFILE%` 표기를 실제 `Path.home()` 절대경로로 바꿉니다(`shell.read`·`shell.exec` 공통, 치환 전·후 재앙급 명령 재검사). `dir ~/Desktop`처럼 리눅스 문법을 보내 실패하던 문제를 막습니다.
- **`shell.read` 화이트리스트 확장**: `Get-PSDrive`, `Get-Volume`, `Get-NetIPAddress`, `Get-NetIPConfiguration`, `Get-CimInstance`, `Get-Date`, `fsutil volume diskfree <드라이브:>`·`volume list`, `ipconfig /all`, `netsh wlan show interfaces`(파이프·체이닝 금지 유지).
- **디스크·네트워크·프로세스·배터리** — `aki_agent/system_stats.py`:
  - `collect_disk_stats()`(psutil `disk_partitions/disk_usage` → 없으면 Windows ctypes `GetDiskFreeSpaceExW` / POSIX `shutil.disk_usage` 폴백) + `format_disk_stats_ko()` (`C: 전체 476GB · 사용 252GB · 남음 224GB (53%)`).
  - `collect_network_summary`/`format_network_info_ko`, `collect_top_processes(5)`/`format_top_processes_ko`, `collect_battery_status`/`format_battery_ko`(데스크톱이면 안내).
  - `system.stats` 도구 출력에 `disks` 포함.
- **`InstantRouter`** (`aki_agent/instant_router.py`): `MAX_INSTANT_CHARS` 64 → 96, 저장공간/디스크/드라이브(`intent="disks"`), 활성 IP(`network`), 실행 중 프로세스 Top 5(`processes`), 배터리(`battery`) 즉답. GPU 온도·코어 수·모델명 등 속성 질문은 사용량% 오라우팅을 막기 위해 즉답을 보류합니다. '몇 월 며칠이야' 무접두 날짜 표현 추가.
- **언어 가드(중국어·일본어·영어 공통)** — `aki_agent/tool_loop.py` `is_non_korean_response`·`ensure_korean_text`, `aki_agent/brain.py` `_call_ollama`/`_call_fallback_api`:
  - 코드 블록·인라인 코드·URL·경로·JSON 구조 응답을 제외한 뒤 한자·가나 비율 > 5%, 한글 0자(한자/가나 또는 영어 단어 2개 이상), 또는 영어가 20자·4단어 이상이면서 한글 비율 < 10%면 **1회 "자연스러운 한국어로만 다시 답변하세요"** 재요청, 그래도 실패하면 짧은 한국어 안내(`KOREAN_FALLBACK_NOTICE`)로 대체합니다.
- **프롬프트 안내** — `brain.build_system_prompt`·`tool_loop.build_tool_loop_guidance_ko`: Windows에서는 `~/Desktop` 대신 절대경로, `shell.exec`은 호출마다 새 프로세스라 `cd`가 지속되지 않으니 절대경로 사용, 폴더 생성은 `file.mkdir` 사용 안내 추가.

## 묶음 D. 모바일 리모컨 / Android P1 핵심 UX (+ TTS 발음 정규화)
- **TTS 발음 정규화** — `aki_agent/voice.py` `normalize_ko_tts_text()`: 화면 텍스트는 그대로 두고 합성 입력만 한글 발음으로 변환(`CPU→씨피유`, `GPU→지피유`, `VRAM→브이램`, `RAM→램`, `SSD→에스에스디`, `HDD→에이치디디`, `IP→아이피`, `URL→유알엘`, `PIN→핀`, `OK→오케이`, `API→에이피아이`, `GB→기가바이트`, `MB→메가바이트`, `TB→테라바이트`, `KB→킬로바이트`, `NVIDIA GeForce→엔비디아 지포스`, `RTX 3060→알티엑스 삼공육공` 등 단어 경계 기준). `VoiceEngine.speak()`이 모든 합성 경로(기본·폴백·오프라인)에 적용합니다.
- **웹 UI** — `web/app.js`, `web/index.html`, `web/styles.css`:
  - `fetchStatus` 실패 시 `연결 끊김` 배지 명시, 401 시 `authCard.scrollIntoView()` + 상단바 `position: sticky`.
  - `sendChat` 전송 중 `state.sending` 가드(Enter 중복 전송 방지).
  - 캡처 이미지 탭 시 라이트박스 확대 + 뷰포트 핀치 줌 허용(`maximum-scale` 제거), `captured_at`을 KST/로컬 포맷(`formatKstTime`)으로 표시.
  - APK(UA `AkiRemoteAndroid`) 감지 시 하단 안전 여백(`html.apk body`).
- **Android** — `MainActivity.java`, `activity_main.xml`:
  - `injectTokenThenFinish`: 웹 localStorage의 토큰이 비어 있지 않고 prefs와 다르면 `verifyToken`으로 유효성을 확인해, 유효하면 **prefs를 웹의 최신 토큰으로 동기화**(옛 prefs 토큰으로 덮어쓰지 않음)해 재실행 시 401 재발을 막습니다.
  - 설정 화면에서 뒤로 복귀 시 `resumeWebView()`로 재로드 없이 기존 웹 화면(채팅 로그 유지)으로 돌아갑니다.
  - WebView UA에 `AkiRemoteAndroid/1.16` 추가, 플로팅 칩 `alpha=0.82`로 완화.
- **캡처 실패 사유 노출 · 트레이 캡처 핸들러** — `aki_agent/remote_api.py` `_default_capture_screen`이 Skydive 실제 오류 사유와 Pillow 오류를 메시지에 포함하고, `TrayController._remote_capture_screen`(Skydive 타임아웃 최대 8초 → PySide6 `QScreen` 폴백)을 `capture_handler`로 배선했습니다.

## 버전 · 테스트
- 버전 `1.16.0` 일관 갱신 (`aki_agent/__init__.py`, `config/agent.example.json`, `README.md`, `web/index.html`, `web/manifest*.json`, `web/sw.js` = `aki-remote-najeon-v1160`).
- 신규 `tests/test_v1160_audit_fixes.py` — 묶음 A·B·C·D 핵심 회귀 테스트 전부 + `~/Desktop` 치환·영어 응답 한국어 1회 재요청·TTS 가독성 변환·Android 소스 계약 검증.
- Android `android/` 변경은 별도 APK 빌드가 필요합니다(`aki-remote-android-v1.0.1` 후속 태그 권장, Windows 최신 릴리스 `v1.16.0`은 그대로 유지).
