# CHANGELOG — aki-agent v0.4.2 (2026-12-26)

기준: `aki-agent-v0.4.1.zip`

## 주요 마감 내역

1. **자동 업데이트 end-to-end 실제 연결 (`aki_agent/updater.py`, `aki_agent/tray_app.py`)**
   - `download_update_zip(url, dest_dir, expected_sha256, timeout_sec)`: 스트리밍 다운로드 + SHA-256 검증 + 실패 시 임시 `.part` / `.zip` 즉시 삭제.
   - `extract_zip_to_staging()`: 잠긴 Windows `.exe` 교체를 위한 스테이징 안전 압축 해제(경로 탈출 차단, 사용자 데이터 제외).
   - `perform_update(upd, target_dir, is_frozen_exe)`: 일반 Python 실행 시 `apply_zip_update()`로 인플레이스 적용(`.backup_prev` 백업 + 실패 시 롤백), Windows `.exe`(`getattr(sys, "frozen", False)`) 시 스테이징 후 `updater.bat` 생성·실행·종료 신호 반환.
   - 트레이 `_on_update_found()`에 실제 다운로드/검증/적용 흐름 연결(`auto_apply: true`면 자동 적용, `false`면 `QMessageBox.question`으로 확인 후 실행).
   - 트레이 메뉴에 **`업데이트 확인`**(수동 즉시 확인) 항목 추가.
   - `설정` 창에 **`updater.enabled`**, **`manifest_url`**, **`auto_apply`** UI 입력칸 추가(JSON 수동 편집 불필요).

2. **확정 레퍼런스 음성 `assets/18_ref_cut.wav` 실제 포함**
   - Google Drive `aki-voice-dataset/18_ref_cut.wav` (`458,478 bytes`, 모노 `24,000Hz` `16-bit PCM`, `9.550초`, SHA-256 `cf488918e5b035bc3c13ebdcd0612b8cff2f2f2b8f93d5684237d5a87fecdb13`)을 다운로드해 `assets/18_ref_cut.wav`로 실제 포함했습니다.
   - `config/agent.example.json` 기본 `ref_audio_path`와 `assets/aki_ref_10s_README.md` 안내를 일치시켰습니다.

3. **모의 HTTP 서버 end-to-end 단위 테스트 (`tests/test_updater_http.py`)**
   - 로컬 `http.server.ThreadingHTTPServer`를 실제로 띄워 `manifest` 조회 → `zip` 다운로드 → SHA-256 불일치 차단 및 임시 파일 삭제 → 인플레이스 적용 + `.backup_prev` + `config/agent.json`·`memory/`·`outputs/`·`client_secrets.json`·`token.json` 보존 → frozen `.exe` 모드 `updater.bat` 생성·호출 → `TraySettings` 업데이터 설정 병합 저장을 모두 검증했습니다.

4. **유지된 제약 및 안전 원칙**
   - `video_worker.py`의 `--dim` 정수(`int`) 계약 유지.
   - 확정 음성 설정(`cut1`, `temperature: 1`, 두 문장 `prompt_text`), `install.bat`·`run.bat`·`build_exe.bat` 순수 ASCII + CRLF + 끝 `pause` 유지.
   - YouTube `private` 고정, 아동용 아님, 채널 ID `UC0ddYeG_lC9uwZ_mRhClB-g` 가드, 승인 게이트, `.gitignore` 비밀 보호 유지.
