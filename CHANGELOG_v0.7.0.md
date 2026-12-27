# aki-agent v0.7.0 변경 사항

## 주요 추가 기능

### 1. "아키야" 호출어(웨이크 워드) 백그라운드 리스너 (`aki_agent/wake_word.py`)
- `config/agent.json`의 `wake_word` 섹션으로 켜고 끄고 조정합니다(기본 `enabled: true`).
  - `phrases`: `["아키야", "아키아", "아기야", "악기야", "아키", "aki"]` — 한국어 STT 흔한 오인식 포함, NFKC·소문자·문장부호 제거 후 토큰/조사 결합(`아키야!`, `아키가`)·띄어쓰기 오인식(`아 키 야`)을 매칭하고 `아키텍처` 같은 무관한 단어는 거부합니다.
  - `stt_backend`: `"auto" | "speech_recognition" | "faster_whisper"` — 가벼운 `SpeechRecognition`(Google 온라인 한국어 인식)을 먼저 쓰고, 없으면 `faster_whisper`(오프라인)를 사용합니다. 패키지가 없으면 크래시 없이 `[WARN]` 안내만 남기고 비활성합니다.
  - `energy_threshold` / `silence_sec` / `max_phrase_sec` / `cooldown_sec` / `auto_hide_sec`(기본 15초) / `ack_phrases` / `resume_delay_sec`(기본 0.4초).
- **무음(VAD) 필터**: `VoiceActivitySegmenter`가 RMS 에너지로 말소리 구간만 잘라 인식합니다. 조용할 때는 STT 호출·네트워크 전송을 하지 않습니다.
- **마이크 캡처**: PySide6에 이미 포함된 `QtMultimedia`의 `QAudioSource`로 16kHz 모노 16bit PCM을 캡처합니다(별도 `sounddevice`/portaudio DLL 불필요, PyInstaller `.exe` 번들 호환).
- **자기 목소리 에코 방지**: TTS 재생 직전 리스너를 `pause()`하고, 재생 중에는 마이크 버퍼를 계속 비우며, 재생 종료 후 0.4초 뒤 `resume()`합니다. 아키가 자기 이름을 부르는 무한 루프를 막습니다.
- `aki_agent/voice.py`의 기존 `STTAdapter` 인터페이스와 호환되는 `STTBackend` 위에 리스너를 구성했습니다.

### 2. 미니 팝업 오버레이 UI (`aki_agent/wake_popup.py`)
- 우측 하단 **frameless + Always-on-Top 라운드 다크 글래스 팝업**(시안/블루 포인트, 그림자, 드래그 이동).
- 상태 배지(`대기` / `듣는 중` / `생각하는 중` / `말하는 중`) + 상태별 색·속도로 움직이는 레벨/파형 애니메이션.
- 아키 아바타(`assets/aki_avatar.png`, 원형 크롭) 표시 — 파일이 없으면 깔끔한 원형 `아키` 이니셜 배지로 대체합니다.
- 마지막 사용자 발화·아키 응답 말풍선, 하단 빠른 텍스트 입력칸(Enter 전송), `🎙️ 말하기` / `대화창 열기` / `📌 핀 고정` / `× 숨기기` 버튼.
- 흐름: `"아키야"` 감지 → 팝업 등장 + `ack_phrases` 중 하나를 현재 TTS(GPT-SoVITS v3 우선, 폴백 `edge_tts`)로 즉시 재생 → 자동으로 연속 질문 듣기 → 질문을 `Brain`에 전달해 말풍선 표시 + 음성 재생 → `auto_hide_sec` 무입력이면 자동 숨김(핀 고정 시 유지) → 백그라운드 호출어 대기로 복귀. `×`는 트레이 종료가 아니라 팝업 숨김입니다.

### 3. 트레이·설정·환경 점검 통합 (`aki_agent/tray_app.py`, `aki_agent/env_check.py`)
- 트레이 메뉴에 `🎙️ "아키야" 음성 호출` 토글, `🪟 아키 팝업 열기`, `🔊 "아키야" 호출 테스트`를 추가했습니다.
- 설정 창에 **음성 호출** 탭(활성화, 호출어 목록, 자동 숨김 초, 응답 멘트, STT 백엔드)을 추가하고 `config/agent.json`의 `wake_word` 섹션에 안전 병합 저장합니다(다른 설정 보존).
- 환경 점검에 `음성 호출('아키야')` 항목을 추가해 STT 백엔드·오디오 입력 장치를 `[OK]/[WARN]`으로 정직하게 표시합니다.
- `requirements.txt`에 `SpeechRecognition`을 추가하고, `AkiAgent.spec`에 `aki_agent.wake_word`, `aki_agent.wake_popup`, `PySide6.QtMultimedia`, SpeechRecognition 데이터·하위 모듈을 번들하도록 반영했습니다.

## 실기기 미확인 항목 (솔직 공지)
- Windows 11 실제 마이크에서의 상시 캡처, 주변 소음 속 호출어 오인식/미인식, Google 온라인 인식의 네트워크 지연은 클라우드 CI 환경에서 직접 측정하지 못했습니다. 단위 테스트는 가짜 오디오 청크·가짜 STT로 VAD·매칭·pause/resume·상태 머신을 검증했습니다.
- 오디오 입력 장치가 없거나 `PySide6.QtMultimedia` 초기화가 실패하면 리스너는 안내 알림(`[WARN]`)만 띄우고 조용히 비활성됩니다. 이 경우에도 `🪟 아키 팝업 열기`와 텍스트 입력 대화는 사용할 수 있습니다.
- `SpeechRecognition`의 Google 인식은 인터넷 연결이 필요합니다. 오프라인 사용을 원하면 `pip install faster-whisper` 후 `wake_word.stt_backend`를 `faster_whisper`로 지정하세요(첫 실행 시 모델을 내려받아 용량이 커집니다).

## 업데이트 방법
- 기존 PC의 `aki-agent` 앱이 자동 업데이트로 `v0.7.0`을 감지합니다(트레이 → `업데이트 확인`). `config/agent.json`·`memory`·`outputs`는 보존되며, 기존 `agent.json`에 `wake_word` 섹션이 없어도 예시 기본값이 자동 병합됩니다.
