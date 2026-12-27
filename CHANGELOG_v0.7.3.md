# aki-agent v0.7.3 변경 사항

v0.7.2 업데이트 뒤 사용자 화면에서 보이던 두 가지 오류(보이스 탭 거짓 경고·temperature 빈칸)와 호출 팝업의 불필요한 요소를 수정한 버그픽스 릴리스입니다. 새 기능은 넣지 않았습니다.

## 1. 보이스 탭 "학습 가중치(.pth/.ckpt) 경로가 비어 있어…" 거짓 경고 수정

### 원인
- 설정 창(`aki_agent/tray_app.py`)의 보이스 탭 상태 새로고침이 `_server_settings_from_fields()`를 통해 **서버 항목만** `TraySettings`에 담아 `controller.server_diagnostics(settings)`에 넘겼습니다. `sovits_weights_path`/`gpt_weights_path`는 기본값 `""`로 남아 있었습니다.
- `server_diagnostics()`는 `settings`가 넘어오면 `if settings is not None:`에서 `pth = str(settings.sovits_weights_path or "").strip()`로 **config에 저장된 실제 경로를 빈 문자열로 덮어썼습니다.** 그래서 `if not pth and not ckpt:`가 항상 참이 되어, 설정 칸에 `.pth`/`.ckpt` 경로가 들어 있는데도 "⚠ 학습 가중치(.pth/.ckpt) 경로가 비어 있어 서버 기본 가중치로 말합니다…" 경고가 떴습니다.
- 같은 이유로 `SoVITS (.pth)`/`GPT (.ckpt)` 파일 존재 경고(`파일이 없습니다: …`)도 항상 빈 문자열을 검사해 실제로는 동작하지 않았습니다.

### 수정
- `TraySettings.sovits_weights_path`/`gpt_weights_path`의 기본값을 `None`으로 바꿔 **"이 호출에서 경로를 지정하지 않음(None) → config 값 사용"**과 **"명시적으로 비어 있음("") → 빈 경로 경고"**를 구분했습니다.
- `server_diagnostics(settings)`는 `settings`의 가중치 필드가 `None`이 아니면 그 값으로 진단하고, `None`이면 `config/agent.json`의 기존 경로를 그대로 사용합니다.
- 설정 창의 `_server_settings_from_fields()`가 `ed_pth.text().strip()`·`ed_ckpt.text().strip()`을 함께 넘기도록 고쳐, 화면에 보이는 실제 입력값으로 진단합니다. `.pth`/`.ckpt`/폴더/실행 파일/yaml 입력칸 편집을 마치면 상태·경고가 바로 새로고침됩니다.
- 파일 경로가 있는데 `Path(path).is_file()`이 `False`면 지금처럼 **"SoVITS (.pth) 파일이 없습니다: …"** / **"GPT (.ckpt) 파일이 없습니다: …"** 경고가 나오고, 파일이 실제로 있으면 경고가 0개입니다.
- `save_tray_settings()`는 가중치 필드가 `None`이면 기존 config 값을 덮어쓰지 않고, 빈 문자열 `""`이면 비워 저장합니다.

## 2. temperature 입력칸이 비어 보이는 문제 수정

- `config/agent.json`의 `voice.gpt_sovits.extra_params.temperature`가 `null`이거나 `""`/공백/숫자가 아니면 `load_tray_settings()`가 기본값 **`1`**로 읽어 설정 창 temperature 칸에 `1`이 보입니다. `_normalize_temperature()`가 정수형 실수(`1.0`→`1`)는 정수로, `0.6` 같은 기존 값은 소수 그대로 유지합니다.
- `save_tray_settings()`도 temperature를 같은 규칙으로 정리해 저장하므로, 설정 창에서 저장하면 config에 `1`로 정리됩니다. `temperature=0.6` 같은 정상 값은 그대로 유지됩니다.

## 3. 호출 팝업: 인사(ack) 말풍선 제거 · '🎙️ 말하기' 버튼 제거

- **인사(ack) 말풍선 제거**: `'아키야'`로 부를 때마다 고정 인사 문구(`응, 불렀어?`, `네, 여기 있어요!`, `응, 무슨 일이야?`)가 `assistant_bubble`에 떠서 상시 문구·데모 화면처럼 보이던 문제를 없앴습니다. `WakeConversation.handle_wake()`/`_reack()`은 이제 ack 문구를 `on_assistant_text`로 내보내지 않고 말풍선을 비웁니다(`""`). **ack 음성 재생과 설정의 응답 멘트(`wake_word.ack_phrases`)는 그대로 유지**되고, `assistant_bubble`은 실제 LLM 응답이 올 때만 표시됩니다.
- **'🎙️ 말하기' 버튼 제거**: 팝업 하단의 `mic_btn`(`QPushButton("🎙️ 말하기")`), `mic_clicked` 신호, 관련 QSS(`QPushButton#micBtn`), 상태별 활성/비활성 처리, `tray_app.py`의 `mic_clicked` 연결을 제거했습니다. 하단 버튼은 **`대화창 열기`·`📌 핀 고정` 두 개**만 남았고 두 버튼이 폭을 나눠 채웁니다. 레이아웃 높이 자동 계산은 `mic_btn` 없이 그대로 동작합니다(겹침 없음 테스트 통과).
- 듣는 중 부제 문구를 `듣고 있어요 — 말하거나 대화창에서 입력하세요`로 다듬었습니다.
- `WakeConversation.force_listen()`은 호환용 API로 남아 있습니다(팝업 버튼과 연결되지 않음).

## 테스트
- 새 테스트 `tests/test_v073_fixes.py` 13개를 추가해 기존 215개와 함께 **총 228개 테스트 전부 통과**(Linux 로컬, `QT_QPA_PLATFORM=offscreen`, PySide6 팝업 테스트 포함):
  - 가중치 경로가 설정에 있고 파일이 실제로 있으면 경고 0 / settings 미전달·가중치 필드 `None`이면 config 경로 사용 / 명시적 `""`면 빈 경로 경고 / 없는 파일이면 `파일이 없습니다` 경고 / 저장 시 `None` 보존·`""` 비움.
  - temperature `null`·`""`·공백 → 로드 `1`·저장 `1`, `0.6`·`"0.8"` 유지, `None` 저장 시 `1` 정리.
  - 웨어 호출 시 ack 문구가 `on_assistant_text`(팝업 말풍선)로 나오지 않고 실제 질문 응답은 그대로 나오는지(대화 흐름 + 실제 팝업 위젯 연동), 재호출(`_reack`)에서도 새지 않는지.
  - 팝업에서 `mic_btn`·`mic_clicked`·`micBtn` QSS 제거, 듣는 중 부제에 "대화창" 안내·"말하기" 없음, 설정 대화상자가 `.pth`/`.ckpt` 입력값을 넘기는지 소스 계약 고정.
- v0.7.2 팝업 레이아웃 테스트와 v0.7.0 팝업 스모크 테스트는 `mic_btn` 제거·버튼 2개 레이아웃·ack 비표시에 맞게 갱신했고, 버전 계약 테스트는 `0.7.3`으로 갱신했습니다.

## 실기기 미확인 항목 (솔직 공지)
- Windows 11 실기기에서 업데이트 후 설정 창의 보이스 탭 경고가 사라지는 화면과 temperature 칸에 `1`이 보이는 화면은 클라우드 Linux 환경에서 직접 띄우지 못했고, `server_diagnostics`·`load/save_tray_settings` 단위 테스트와 소스 계약 테스트로 검증했습니다.
- 팝업 버튼 2개 레이아웃·말풍선 표시는 offscreen 렌더 스크린샷과 위젯 기하 테스트로 확인했습니다.

## 업데이트 방법
- 기존 v0.7.2 런처(`dist\AkiAgentLauncher.exe`)를 실행하면 최신 릴리즈(`v0.7.3`)를 자동으로 확인 → SHA-256 검증 → 교체합니다(`config/agent.json`·`memory/`·`outputs/` 유지).
