# CHANGELOG — aki-agent v0.5.0 (2026-12-26)

기준: `v0.4.2`

## 주요 마감 내역

1. **트레이 앱 · 대화 창 UX 완성 (`aki_agent/tray_app.py`, `aki_agent/voice.py`, `run_tray.py`)**
   - **대화 창 개선**:
     - 멀티라인 입력(`QPlainTextEdit` 기반 `Enter` 전송 / `Shift+Enter` 줄바꿈)으로 전환.
     - 응답 대기 중 상태 표시(`아키가 생각 중이에요...`) 및 중복 전송 방지, HTML 이스케이프 말풍선 렌더링, 새 메시지 시 로그 자동 하단 스크롤 적용.
     - 대화 창 상단에 현재 사용 중인 SoVITS(`.pth`) · GPT(`.ckpt`) · 레퍼런스(`.wav`) · 보이스 상태 배지 표시 및 설정 저장/응답 직후 실시간 갱신.
   - **실시간 음성 재생 중지 / 다시듣기**:
     - `AudioPlaybackController`를 추가해 스레드 안전하게 재생 프로세스를 추적하고, 대화 창의 **`재생 중지`** / **`다시듣기`** 버튼을 실제 로컬 재생 제어에 연결.
   - **설정 창 탭 구성 및 하이브리드 LLM 설정 연동**:
     - `보이스 · GPT-SoVITS`(찾아보기 5종: GPT-SoVITS 폴더, `tts_infer.yaml`, `.pth`, `.ckpt`, 레퍼런스 `.wav`), `하이브리드 LLM`(Ollama 엔드포인트·모델, `hybrid.enabled`, Gemini/외부 API `enabled`·`base_url`·`model`·`api_key_env`), `자동 업데이트`(`enabled`, `manifest_url`, `auto_apply`) 3개 탭으로 정리.
     - 저장 시 기존 사용자 키(youtube, paths 등)를 보존하면서 `config/agent.json`에 병합 저장하고, `TrayController.reload_config()`가 `GPTSoVITSServerManager` 설정·배지·툴팁·다음 대화 엔진까지 즉시 반영하도록 연결.
   - **frozen `.exe` 경로 해석 보완 (`run_tray.py`)**:
     - `dist/AkiAgent.exe` 위치에서 실행할 때 상위 폴더에 `config/`가 있으면 패키지 루트를 `base_dir`로 자동 인식하도록 보완.

2. **자동 업데이트 실전 엣지 케이스 보완 (`aki_agent/updater.py`, `aki_agent/tray_app.py`)**
   - 패키지 버전(`aki_agent.__version__`)과 설정 파일 버전 중 더 높은 값을 기준으로 비교(`effective_app_version`)해, 업데이트 후 `config/agent.json`이 보존되어도 무한 재업데이트 루프가 발생하지 않도록 방지.
   - 네트워크 타임아웃/연결 실패/HTTP 403·404/JSON 파싱 오류를 친절한 한국어 `UpdateError`로 변환.
   - 이미 최신 버전일 때 다운로드를 건너뛰고 `up_to_date` 결과를 반환, 빈 `sha256` 또는 빈 다운로드 스트림은 즉시 차단하고 임시 파일 정리.
   - GitHub Releases `assets`에서 `aki-agent*.zip` 우선 선택 및 `digest`가 비어 있거나 형식 오류일 때 릴리즈 본문 `sha256: <HEX>` 폴백 처리 강화.
   - `updater.bat`에 `AkiAgent.exe` 종료 대기 루프(`tasklist` 최대 12회), `robocopy /R:5 /W:2`, 실패 시 `.backup_prev` 복원, 스테이징 정리, 한글 경로에서도 순수 ASCII+CRLF를 유지하는 `%~dp0` 상대 경로 적용.

3. **로컬/하이브리드 에이전트 안정화 및 통합 환경 점검 (`aki_agent/brain.py`, `aki_agent/file_worker.py`, `aki_agent/env_check.py`, `check_env.py`)**
   - `brain.py`: Ollama 미기동/타임아웃/모델 미설치(404), Gemini 키 미설정/인증 오류(401·403)/호출 한도(429) 시 친절한 한국어 안내 메시지 제공 및 예외로 죽지 않는 `Brain.chat_safe()` 추가.
   - `file_worker.py` / `cmd_worker.py`: `agent.json`·`persona.aki.json` 민감 파일 목록 추가, POSIX/Windows 교차 백슬래시 경로 탈출 차단 및 승인 게이트 재검증.
   - `check_env.py` / `aki_agent/env_check.py`: Python · FFmpeg/FFprobe · Ollama(설정 모델 설치 여부 포함) · GPT-SoVITS 서버 · `assets/18_ref_cut.wav` 및 가중치 경로 · `GEMINI_API_KEY` 환경 변수(값 비노출) · 업데이트 채널 연결 상태를 한 번에 점검해 한국어로 출력. frozen `.exe` 트레이의 `환경 점검` 메뉴에서도 동일 로직이 콘솔 창 없이 동작하도록 통합.

4. **기본 설정 유지 (`config/agent.example.json`)**
   - `version: "0.5.0"`으로 갱신하고, `updater.enabled: true`, `manifest_url: "https://api.github.com/repos/seabar18lom-alt/aki--Agent-/releases/latest"`, `auto_apply: false`, `ref_audio_path: "assets/18_ref_cut.wav"`, `text_split_method: "cut1"`, `extra_params.temperature: 1` 기본값을 그대로 유지.

## 임시 처리 / 미완성 / Windows 실기기 미확인 항목 (솔직한 안내)

- **Windows 실기기 UI·오디오·exe 교체 육안 확인 미실시**: 본 릴리즈의 코드 검증과 단위 테스트는 Linux 원격 환경 + GitHub Actions `windows-latest` 빌드 환경에서 수행되었습니다. Windows 11 실기기에서의 PySide6 트레이/대화 창 실화면 레이아웃, PowerShell `SoundPlayer`/`MediaPlayer` 재생 중지 체감, 로컬 GPT-SoVITS 서버 실기동, `AkiAgent.exe` 실행 중 `updater.bat`을 통한 실제 프로세스 종료·교체·재실행은 실기기에서 최종 확인이 필요합니다.
- **STT(마이크 음성 입력)**: 기존과 동일하게 `voice.stt.enabled: false` 스캐폴딩 상태이며, v0.5.0에서는 텍스트 입력 + TTS 출력 흐름 완성에 집중했습니다.
- **트레이 UI 자동화 테스트 범위**: 헤드리스 Linux 테스트 환경에는 PySide6 GUI 디스플레이가 없어, 트레이 백엔드(`TrayController`, 설정 로드/저장/즉시 반영, 말풍선 HTML/배지 포맷, 재생 중지/다시듣기 컨트롤러, 업데이트 HTTP/배치 생성)는 단위 테스트로 검증하고 PySide6 위젯 이벤트 루프 실화면 동작은 Windows 실행 시 확인 대상입니다.
