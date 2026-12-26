# CHANGELOG — aki-agent v0.4.1 (2026-12-26)

기준: `aki-agent-v0.4.zip`

## 주요 개선 내역

1. **트레이 `설정` 창 파일 선택(`찾아보기`) 5종 및 무중단 가중치 교체 (`aki_agent/tray_app.py`, `aki_agent/gpt_sovits_server.py`)**
   - `GPT-SoVITS 폴더`, `tts_infer.yaml`, `SoVITS (.pth)`, `GPT (.ckpt)`, `레퍼런스 음성 (.wav/.mp3)` 각각 `QFileDialog` **찾아보기** 버튼을 추가했습니다.
   - `apply_weights()`를 추가해 서버가 켜져 있을 때 `set_sovits_weights` / `set_gpt_weights` API로 재시작 없이 가중치를 교체합니다.
   - 현재 적용된 모델 파일명(`.pth` / `.ckpt`)과 레퍼런스 음성 파일명을 설정 창 상단과 시스템 트레이 툴팁(`format_status_summary()`)에 표시합니다.

2. **레퍼런스 음성 기본값 및 안내 정비 (`config/agent.example.json`, `assets/aki_ref_10s_README.md`)**
   - 기본 `ref_audio_path`를 **`assets/18_ref_cut.wav`**(확정 9.55초)로 갱신하고, 확정 `prompt_text`(두 문장), `text_split_method: "cut1"`, `extra_params: {"temperature": 1}`, 완료된 코랩 v3 가중치(`aki_v3_e12_s1500.pth`, `aki_v3-e30.ckpt`) 정보를 반영했습니다.
   - 패키징 시점 Google Drive에서 `18_ref_cut.wav` 파일이 검색되지 않아 가짜 파일로 덮어쓰지 않았고, 기존 `assets/aki_ref_10s.wav`는 유지한 채 교체 방법을 명시했습니다.

3. **폴백 원인 한국어 표시 & `build_exe.bat` 로그 강화 (`aki_agent/voice.py`, `aki_agent/tray_app.py`, `build_exe.bat`)**
   - `summarize_fallback_reason_ko()`로 `edge_tts` 폴백 원인(서버 미기동/연결 불가, 응답 타임아웃, 레퍼런스 음성 파일 없음, 가중치 경로 오류, 응답 형식 오류, HTTP 오류)을 한국어로 요약해 트레이 툴팁·대화 창 배지·알림에 표시합니다.
   - `build_exe.bat`이 빌드 출력을 `outputs\logs\build_exe.log`에 저장하고, 실패 시 마지막 오류 줄을 콘솔에 출력하도록 강화했습니다.

4. **실행 시 자동 업데이트 시스템 (`aki_agent/updater.py`, `config/agent.example.json`, `aki_agent/tray_app.py`)**
   - 기본값 `updater.enabled: false` (URL 미설정 시 안전하게 건너뜀).
   - `latest.json` 또는 GitHub Releases API JSON 형식 지원 + **`version` 비교 및 SHA-256 해시 검증** 통과 시에만 적용.
   - 기존 `config/agent.json`, `memory/`, `outputs/`, `workspace/`, `client_secrets.json`, `token.json` 등 사용자 데이터 절대 보존.
   - 적용 전 기존 코드 `.backup_prev` 백업 및 실패 시 자동 롤백.
   - 잠긴 Windows `.exe` 교체를 위한 순수 ASCII/CRLF `updater.bat` 생성기(`write_updater_bat`) 포함.

5. **유지된 제약 및 안전 원칙**
   - `video_worker.py`의 `--dim`은 반드시 `int` 타입 유지.
   - YouTube `private` 고정, 아동용 아님, 채널 ID `UC0ddYeG_lC9uwZ_mRhClB-g` 가드, 승인 게이트, `.gitignore` 비밀 보호 유지.
   - `install.bat` · `run.bat` · `build_exe.bat` 순수 ASCII + CRLF + 끝 `pause` 유지.
