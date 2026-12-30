# aki-agent v1.17.0 변경 내역

2026-12-30 · 하연님 결정("너무 귀찮다" · "그래, 그렇게 해") — v1.15.4 정밀 점검 잔여 P1·P2 정리 + **우체통 전용 무승인 `shell.run`**

## 1. 우체통 전용 무승인 `shell.run` (신규 액션 — `ALLOWED_ACTIONS` 16개 → 17개)
Drive 원격 우체통 `04_원격-작업-요청/inbox/`에 `action: "shell.run"` 일감(`*.json` 또는 담당 아키 `*.md`)을 넣으면
승인 UI 없이 결정적으로 **한 번** 실행하고 `results/`에 결과 `.json`·`.md`를 남긴다.

```json
{
  "request_id": "aki-remove-gemini-autoboot-001",
  "action": "shell.run",
  "payload": {
    "title": "Gemini AutoBoot 자동 실행 제거",
    "command": "schtasks /Delete /TN \"Gemini-AutoBoot-Instructions\" /F && python -c \"import shutil;shutil.rmtree(r'C:\\gemini-autoboot', ignore_errors=True)\"",
    "cwd": "C:\\Users\\seaba",
    "timeout_sec": 30
  }
}
```

> `powershell -c`·`cmd /c`·`wscript` 같은 셸 해석기 래퍼는 차단되므로 PowerShell cmdlet은 래퍼 없이
> `Unregister-ScheduledTask -TaskName "Gemini-AutoBoot-Instructions" -Confirm:$false`처럼 직접 쓰거나 `schtasks` 같은 일반 실행 파일을 쓴다.

- **출처 제한**: `source`가 `inbox`·`inbox_md`가 아니면 `shell_run_source_denied`로 거부(결과 문서는 남김).
  LLM `agent.task` 경로의 `forbidden_shell_exec` 셸 차단은 그대로 유지 — 프롬프트 주입으로 명령이 실행되는 구멍은 열지 않는다.
- **페이로드 화이트리스트**: `command`·`cwd`·`timeout_sec`·`title`만 허용(다른 키가 있으면 `invalid_shell_run_payload`).
  `command`는 한 줄(줄바꿈·NUL 금지) 2000자 이하, `cwd`는 존재하는 절대경로만, `timeout_sec`는 1~60초(기본 30초, 초과분은 60초로 클램프).
- **안전**:
  - 재앙급 명령(`shell_tool.detect_catastrophic` — `format`·`diskpart`·`del /s`·`rmdir /s`·`Remove-Item -Recurse -Force`·`rm -rf`·`reg delete`·`shutdown`·`cipher /w` 등) → `shell_run_blocked`
  - 셸 해석기 우회(`cmd /c`·`cmd.exe`·`powershell -c`·`pwsh`·`bash`·`sh`·`zsh`·`wscript`·`cscript`·`mshta`·`rundll32`, `&&`/`||`/`|`/`;` 뒤 포함) → `shell_run_blocked_executable`
  - 출력 16KB 상한(`SHELL_RUN_MAX_OUTPUT_CHARS`) + `truncated` 표지(`…(출력 생략 — 최대 16384자)`), stdout·stderr·command는 `redact_sensitive_text`로 비밀값 마스킹
- **결과 필드**: `request_id`, `action`, `status`(`ok`|`failed`), `title`, `source`, `started_at`, `finished_at`, `command`(마스킹), `cwd`, `timeout_sec`, `stdout`, `stderr`, `returncode`, `duration_ms`, `truncated`, `response`, `tool_calls`, `artifacts`, `artifact_warnings`, `error_code`, `error`.
  - 종료 코드 0 → `status: "ok"`, 아니면 `status: "failed"` + `error_code: "nonzero_exit"`.
  - timeout → `error_code: "shell_timeout"`, 중복 request_id → `duplicate_request_id`, 검증 실패·예외도 결과 문서 기록.
- **결과 문서**: `results/<request_id>_<stamp>.json` · `.md`(실행 명령·작업 폴더·제한 시간·종료 코드·소요 시간·출력 잘림·stdout/stderr 블록 포함).
- **코드**: `aki_agent/job_watcher.py` — `SHELL_RUN_ACTION`, `SHELL_RUN_ALLOWED_SOURCES`, `SHELL_RUN_ALLOWED_KEYS`, `_validate_shell_run`, `_shell_run_blocked_executable`, `_shell_run_executor_for_cwd`, `_handle_shell_run`, `_shell_run_failure_dict`, `SHELL_RUN_MAX_OUTPUT_CHARS`; `aki_agent/remote_task.py` `render_result_markdown`의 shell.run 섹션.

## 2. 긴급 정지·채팅 취소 전파 (`aki_agent/cancel.py` 신규)
- `CancelToken`·`active_cancel_token()`·`current_token()`·`cancel_all_active()`·`call_with_cancel()`·`OperationCancelled`.
- `Brain`(일반 대화·LLM 대기)과 `run_tool_loop`(LLM HTTP 응답 대기·도구 실행 전)이 취소 토큰을 확인해 `status="cancelled"`·취소 안내로 빠져나온다.
- `ShellExecutor._run_process`가 0.1초 간격으로 토큰을 확인해 실행 중인 프로세스 트리를 종료한다.
- `/api/chat/cancel` 추가, `/api/emergency-stop`이 진행 중 요청 전체에 취소 신호(`cancel_all_active`)를 보낸다.

## 3. 경량 `GET /api/health`
- 인증만 확인하고 `status_provider`·통계·승인 목록을 건드리지 않는다(`ok`, `service: "aki-remote"`, `version`, `timestamp`).

## 4. 점검 잔여 정리
- tool-loop 오류를 조용히 삼키지 않고 일반 대화로 폴백한 이유를 `BrainReply.tool_loop_error`에 남긴다.
- 승인 목록 조회 예외를 `/api/approvals`의 `list_error`·`/api/status`의 `approvals_error`로 표면화.
- `LocalMemory`: 경로별 공유 `RLock`(HTTP·웨이크 스레드 동시 기록 안전), `conversation.jsonl` 회전(무한 증가 방지), 요약 빈도 제한.
- `SystemStatsProvider` TTL 2초 → 6초, `psutil.cpu_percent` 웜업(첫 호출 0% 문제 수정).
- tool_loop A,B,A,B 교대 루프 감지(`stopped_reason="alternating_loop"`).
- 승인 큐 미연결 시 거짓 "승인 대기 목록에 올려 두었어요" 문구 수정(`format_tool_approval_ko`).

## 5. 버전 계약
- 자세한 변경 내역 문서: `CHANGELOG_v1.17.0.md`.
- `aki_agent/__init__.py` `__version__ = "1.17.0"`, `config/agent.example.json` `version: "1.17.0"`, `README.md`, `web/index.html`, `web/manifest*.json`, `web/sw.js`(`aki-remote-najeon-v1170`).
- 신규 테스트: `tests/test_v1170_shell_run.py`(16건) · `tests/test_v1170_audit_cleanup.py`(12건).
