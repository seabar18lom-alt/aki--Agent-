# aki-agent v0.9.1 변경 사항 (2026-12-29)

v0.9.0 원격 자유 작업(`agent.task`) 위에 **① 스크린샷 Google Drive 자동 복사**와 **② 원격 자체 업데이트(`agent.update`)**를 추가했습니다.
기존 7개 화이트리스트 액션과 `config/agent.json`의 사용자 설정은 그대로 보존됩니다.

## 1) 스크린샷 → `remote_jobs_dir/results/` 자동 복사 (`aki_agent/remote_task.py`, `aki_agent/job_watcher.py`)
- `agent.task`·`skydive.task`가 스크린샷 이미지 파일을 만들면(예: Skydive `screenshot` 응답의 `화면 캡처 저장: <경로>`, `결과 화면 저장: <경로>`, 도구 호출의 `saved_images`, `skydive.task` 응답의 `screenshot_path`) 각 파일을 Drive의 `remote_jobs_dir/results/`로 자동 복사합니다.
  - 복사 파일 이름: `<request_id>_<UTC timestamp>_<원본이름>` (예: `shot-task-1_20261229-001122_skydive_m1_20261229-001122.jpg`). 같은 이름이 이미 있으면 `_2`, `_3`을 붙여 **덮어쓰지 않습니다**.
  - 결과 JSON에 `"artifacts": [{"kind": "screenshot", "name": "...", "path": "...", "size_bytes": ..., "sha256": "..."}]`를 기록합니다.
  - 결과 `.md`에 `## 캡처 파일` 섹션과 `[파일이름](파일이름)` Markdown 링크를 추가해 폰 Drive에서 바로 열 수 있게 합니다.
- **안전 한도**
  - 설정된 `skydive.screenshot_dir`(기본 `outputs/skydive`) **안에 있는** `.jpg/.jpeg/.png/.webp` 파일만 허용합니다.
  - 심볼릭 링크가 폴더 밖을 가리키거나, 비이미지 파일(예: `agent.json`, `.txt`)을 가리키면 복사하지 않고 경고만 남깁니다.
  - 25 MB(`DEFAULT_MAX_ARTIFACT_BYTES`)를 넘는 파일은 복사하지 않고 경고합니다.
  - 원본이 없거나 빈 파일이어도 경고만 남기고 작업 전체는 계속 진행합니다.
  - 사용자 요청 원문(`prompt`)에 적힌 경로는 스캔하지 않습니다.
- **복사 실패도 작업을 깨지 않음**: 권한·디스크 오류 등으로 복사가 실패하면 `artifact_warnings`에 한국어 사유를 남기고 작업 결과는 원래대로 `status: "ok"`를 유지합니다. 결과 `.md`에는 `## 캡처 복사 경고` 섹션이 표시됩니다.
- `skydive.task`가 스크린샷을 복사한 경우에도 `results/<request_id>_<시각>.json/.md`를 남깁니다.

## 2) 원격 자체 업데이트 `agent.update` (`aki_agent/job_watcher.py`, `tray_app.py`, `cli.py`)
- `04_원격-작업-요청/inbox`에 아래처럼 보내면 Gemini나 `.bat` 없이도 아키가 스스로 업데이트합니다.
  ```json
  {"request_id": "upd-20261229-1", "action": "agent.update", "payload": {"check_only": false}}
  ```
- 동작:
  1. 설정된 `updater.manifest_url`(공식 저장소 `seabar18lom-alt/aki--Agent-` GitHub Releases API)만 사용해 최신 버전을 확인합니다.
  2. 이미 최신이면 `status: "ok"`, `updated: false`, `current_version`, `latest_version`을 `results/`에 기록합니다.
  3. `check_only: true`면 새 버전 유무만 보고하고 **다운로드·적용하지 않습니다**.
  4. 새 버전이 있고 `check_only: false`면 기존 `updater.py`의 `stage_update_for_launcher()`로 다운로드 → **SHA-256 검증** → `.update_staging` 압축 검증·해제 → `.update_pending.json` 예약까지 수행합니다.
     - 사용자 설정 `config/agent.json`, `config/persona.aki.json`, `memory/`, `outputs/`, `workspace/` 등은 보존 목록(`DEFAULT_PRESERVE_PATHS`)으로 추출·적용에서 제외되어 **절대 덮어쓰지 않습니다**.
  5. 핸드오버를 띄우기 **전에** `results/<request_id>_<시각>.json/.md`에 `status: "ok"`, `updated: true`, `target_version`, `sha256_verified: true`, `restarting: true`를 먼저 기록합니다.
  6. 이어서 v0.8.0 자동 업데이트 핸드오버(`spawn_update_handover`: 영구 `AkiAgentLauncher.exe`는 그대로 두고 임시 사본을 `%TEMP%`에 복사해 `--apply-pending-and-relaunch <설치폴더> --wait-pid <PID>`로 detached 실행)를 띄우고, 앱에 재시작 신호를 보냅니다. 트레이 앱은 1.8초 안내 후 조용히 종료되고 임시 업데이터가 교체·재실행합니다.
     - 핸드오버를 띄우지 못하면 같은 결과 파일을 `restarting: false`와 오류 사유로 다시 쓰고, 예약본은 남겨 다음 실행 때 `AkiAgentLauncher.exe`가 적용하게 합니다.
- **보안**
  - payload의 `url`, `manifest_url`, `download_url`, `repo_url`, `repo`, `host`, `endpoint`, `api_url`, `base_url`, `mirror`, `sha256`, `asset_url`, `channel` 등으로 주소·해시를 바꾸려 하면 `untrusted_update_source`로 **즉시 거부**합니다(네트워크 호출 없음).
  - 설정된 `updater.manifest_url` 자체가 공식 저장소의 HTTPS GitHub 주소가 아니어도 거부합니다.
  - 릴리스 자산 `download_url`도 GitHub HTTPS(`github.com`/`*.githubusercontent.com`)만 허용하고, manifest에 SHA-256이 없으면 `update_verification_failed`로 중단합니다.
  - SHA-256 불일치·다운로드 실패 시 `.update_pending.json`도 `.update_staging`도 남지 않으며 핸드오버를 띄우지 않습니다.
- 설정 `updater.enabled=false`이면 `update_disabled`로 실패 기록을 남깁니다.

## 3) 버전 · 설정
- `aki_agent/__init__.py` `__version__ = "0.9.1"`, `config/agent.example.json` `version: "0.9.1"`.
- `config/agent.example.json`의 `remote_jobs` note에 `agent.update`·스크린샷 자동 복사 안내 추가(기존 키 변경 없음, 새 필수 키 없음).
- 기존 `config/agent.json`은 100% 그대로 보존됩니다(새 키를 강제로 넣지 않으며, `agent.update`는 기존 `updater` 설정을 그대로 사용).
- 트레이 앱(`TrayController.start_remote_services`)과 CLI(`watch-jobs`, `remote-api`)가 `skydive.screenshot_dir`, `updater` 설정, 재시작 훅을 JobWatcher에 연결합니다.

## 4) 테스트
- 신규 `tests/test_v091_artifacts_update.py` 17개:
  - (a) `agent.task` 스크린샷 → `results/` 복사 + `artifacts` JSON/ MD 링크
  - (b) 비이미지·폴더 밖·심볼릭 링크 탈출·25MB 초과·원본 없음·빈 파일 거부 + 경고
  - (c) 복사 실패(디스크 오류 모의)에도 `status: ok` 유지 + `artifact_warnings`
  - (d) `skydive.task` 스크린샷 복사 및 결과 `.json/.md`
  - (e) `agent.update` `check_only`, 이미 최신, 새 버전(결과 선기록→핸드오버→재시작 순서 검증), 핸드오버 실패 시 `restarting:false` 재기록
  - (f) URL 강제(payload·설정 manifest·download_url) `untrusted_update_source` 거부, SHA-256 불일치 중단
  - (g) 실제 `stage_update_for_launcher` 경로에서 SHA-256 검증·`config/agent.json`/`persona.aki.json` 보존 확인
- 기존 테스트 스위트 전체 통과(버전 문자열 단언만 `0.9.1`로 갱신).
