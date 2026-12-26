# CHANGELOG — aki-agent v0.4.0 (2026-12-26)

기준: `aki-agent-v0.3-voice-hybrid.zip` (v0.3 기능 전체 유지: GPT-SoVITS 플러그인, Ollama·무료 Gemini 하이브리드 두뇌, 민감정보 가드, 아키 말투, `file_worker`, `cmd_worker`, `--dim` 정수 계약, YouTube 안전 가드).

## 주요 변경 내역

1. **단일 실행 · 시스템 트레이 상주 (`run_tray.py`, `aki_agent/tray_app.py`, `run.bat`)**
   - 명령 프롬프트 창 두 개(`api_v2.py`, `run.bat`)를 따로 켜던 방식을 하나로 통합했습니다.
   - 인자 없이 `run.bat`을 실행하면 `dist\AkiAgent.exe`(빌드된 경우) 또는 `.venv\Scripts\pythonw.exe run_tray.py`로 **콘솔 창 없이** 시스템 트레이에 상주합니다. 인자를 주면 기존 CLI 모드(`aki_agent.cli`)로 동작합니다.
   - 트레이 메뉴: **대화 창 열기 / 목소리 테스트 / 환경 점검 / 설정 / 종료**.
   - `PySide6`는 `run_tray_app()` 내부에서만 지연 import 되므로 헤드리스 CLI 및 단위 테스트 환경에서도 안전하게 동작합니다.

2. **GPT-SoVITS API 서버 자동 생명주기 관리 (`aki_agent/gpt_sovits_server.py`)**
   - 시작 시 `http://127.0.0.1:9880` 헬스체크를 먼저 수행해 이미 실행 중이면 그대로 재사용(`owned=False`)합니다.
   - 꺼져 있고 `voice.gpt_sovits.server.auto_start=true`이며 `install_dir`/`python_exe`/`api_v2.py`가 존재하면 Windows `CREATE_NO_WINDOW`로 백그라운드 기동하고, 로그는 `outputs/logs/gpt_sovits_server.log`에 저장합니다.
   - 종료 시 **자기가 직접 기동한 프로세스(`owned=True`)만** 안전하게 종료합니다. 외부에서 켜 둔 서버는 건드리지 않습니다.
   - 기동 실패·타임아웃 시 예외로 죽지 않고 기존 `edge_tts` 자동 폴백을 유지합니다.

3. **설정 UI (트레이 메뉴 → 설정)**
   - 목소리 on/off, GPT-SoVITS 우선 사용, 서버 자동 기동, 대화 응답 자동 재생, `install_dir`, `python_exe`, `yaml`, `ref_audio_path`, `text_split_method`, `temperature`를 창에서 보고 저장할 수 있습니다.
   - 저장 시 `config/agent.json`의 해당 필드만 병합 갱신해 `youtube`, `brain`, `paths`, `memory` 등 다른 사용자 설정을 보존합니다.

4. **v0.4 확정 음성 설정 반영 및 안전한 자동 이전**
   - `text_split_method`: `"cut5"` → **`"cut1"`** (쉼표마다 0.3~0.5초 빈틈 완화).
   - `extra_params`: **`{"temperature": 1}`**.
   - `ref_audio_path`: `"assets/aki_ref_10s.wav"` (기존 파일 유지, 9.55초 `18_ref_cut.wav` 교체 시 동일 경로 사용).
   - `prompt_text`: `"창문을 열어 보니까 바람이 차갑고 공기가 아주 맑더라고요. 오전에는 밀린 일을 정리하고, 점심에는 따뜻한 국밥을 먹었어요."`
   - `config.py`의 `_apply_v04_migrations()`는 예전 v0.3 기본값 그대로인 항목만 안전하게 이전하고 사용자가 직접 바꾼 값은 건드리지 않습니다.

5. **Windows `.exe` 빌드 키트 (`AkiAgent.spec`, `build_exe.bat`)**
   - 제작 환경이 Linux(Wine/PyInstaller/PySide6 미설치)여서 Windows `.exe`를 직접 크로스빌드하지는 않았으며, 가짜 `.exe`는 포함하지 않았습니다.
   - Windows 11 PC에서 `build_exe.bat` 한 번으로 콘솔 없는 `dist\AkiAgent.exe`를 빌드할 수 있도록 `AkiAgent.spec`과 스크립트를 완비했습니다.

6. **한국어 패치 가이드 (`docs/GPT_SOVITS_KOREAN_PATCH.md`)**
   - GPT-SoVITS `korean.py` 백업·UTF-8·`g2pk2`/`jamo` 점검 및 `start_api_v2.bat` 권장 예시를 문서화했습니다.

7. **기존 제약·안전 원칙 유지**
   - `video_worker.py`의 `--dim`은 반드시 `int`(0~90 정수 퍼센트)로 유지.
   - YouTube 업로드 기본값 `private`, 아동용 아님(`false`), 채널 ID(`UC0ddYeG_lC9uwZ_mRhClB-g`) 가드, 승인 게이트, `.gitignore` 비밀 보호 유지.
