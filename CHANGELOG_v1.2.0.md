# aki-agent v1.2.0 변경 사항 (2026-12-29)

아키와의 대화를 **보이스 전용**으로 전환했습니다. 호출 팝업의 `대화창 열기` 버튼과 트레이 메뉴 `대화 창 열기`, 텍스트 대화창(`chat_dlg`)을 모두 제거해, 호출어 대화는 음성(호출어 → 응답 멘트 → STT 질문 → 두뇌 응답 → TTS)으로만 진행됩니다.
기존 `config/agent.json`은 변경 없이 100% 호환되며, 호출어·음성 대화·원격 API `/api/chat`(폰 리모컨)·PC 조작·자동 업데이트 기능은 회귀 없이 유지됩니다.

## 1) 호출 팝업 정리 (`aki_agent/wake_popup.py`)
- **'대화창 열기' 버튼 제거**: 하단 버튼 줄에서 `chat_btn`(`QPushButton("대화창 열기")`), `open_chat_clicked` 신호, `ghostBtn` QSS를 제거했습니다. 남는 버튼은 **`📌 핀 고정` 하나**뿐이며(폭을 전체로 채움), 닫기(×) 버튼과 아키 응답 말풍선은 그대로 유지합니다.
- **듣는 중 부제 문구**: `"듣고 있어요 — 말하거나 대화창에서 입력하세요"` → `"듣고 있어요 — 말씀해 주세요"`로 바꿔 음성 전용으로 안내합니다. `POPUP_SUBTITLES`의 다른 상태 문구에는 대화창·입력 안내가 없습니다.
- 모듈 문서화(`docstring`)를 v1.2.0 보이스 전용 기준으로 갱신했습니다.

## 2) 트레이 앱 텍스트 대화창 제거 (`aki_agent/tray_app.py`)
- **`chat_dlg` QDialog 제거**: 대화 로그(`QTextEdit`), 모델 배지(`.pth`/`.ckpt`/`.wav`/보이스 상태), 응답을 목소리로 재생 체크박스, `재생 중지`/`다시듣기` 버튼, 입력칸(`_ChatInputEdit`), `보내기` 버튼과 전용 핸들러(`_scroll_chat_bottom`, `_on_send`, `_append_reply`, `_on_stop_audio`, `_on_replay_audio`, `_on_audio_status`)를 제거했습니다.
- **연동 제거**: `wake_popup.open_chat_clicked` 연결, `Bridge.chat_reply`·`Bridge.audio_status` 신호, `chat_busy`, `format_chat_bubble_html`(`import html` 포함), 입력 위젯 클래스 `_ChatInputEdit`, 설정 저장 후 `speak_cb` 갱신을 제거했습니다.
- **트레이 메뉴**: 맨 위 `대화 창 열기`(`act_chat`) 메뉴 항목과 앞 구분선을 제거했습니다. `🎙️ "아키야" 음성 호출`, `🪟 아키 팝업 열기`, `🔊 "아키야" 호출 테스트`, `목소리 테스트`, `환경 점검`, `업데이트 확인`, `설정`, `종료`는 그대로입니다.
- **트레이 더블클릭**: 텍스트 대화창 대신 `_wake_open_popup()`으로 **호출 팝업**을 엽니다(메뉴 `🪟 아키 팝업 열기`와 동일).
- `_refresh_status_views()`는 이제 트레이 툴팁 갱신만 담당합니다(`tray.setToolTip(controller.tooltip_text())`).
- **유지한 경로**: `WakeConversation`(호출어 → 응답 멘트 → STT → `TrayController.wake_chat_text` → `Brain.chat` → `speak_for_wake` TTS), `TrayController.send_chat`, `stop_audio`/`replay_last_audio`, 원격 API `/api/chat`(`chat_handler=self._remote_chat`) 및 `remote_api.py`의 채팅 핸들러, `JobWatcher`·PC 조작·자동 업데이트는 UI가 아니므로 손대지 않았습니다.

## 3) 버전 · 문서 · 테스트
- `aki_agent/__init__.py` `__version__ = "1.2.0"`, `config/agent.example.json` `version: "1.2.0"`, README를 v1.2.0 보이스 전용 내용으로 갱신했습니다.
- 기존 테스트 정리: `tests/test_v072_popup_layout.py`, `tests/test_v073_fixes.py`, `tests/test_v070_wake_word.py`, `tests/test_v080_progress.py`에서 제거된 `chat_btn`·`open_chat_clicked`·`대화창` 문구 참조를 `pin_btn`·음성 전용 문구 기준으로 수정했습니다. `tests/test_v050_features.py`에서 대화창 전용 `format_chat_bubble_html` 테스트를 제거했고, 버전 계약 테스트들을 `1.2.0`으로 올렸습니다.
- 신규 테스트 `tests/test_v120_voice_only.py` 추가:
  - 버전/예시 설정/체인지로그/README 계약(`1.2.0`, 보이스 전용 문구)
  - 호출 팝업에 `chat_btn`·`open_chat_clicked`·`ghostBtn`·`대화창 열기`가 없고 `pin_btn`·`close_btn`이 유지되는지(소스 AST + offscreen UI)
  - 듣는 중 부제에 `대화창`/`입력`/`채팅`이 없고 `말씀해 주세요`가 있는지
  - `tray_app.py`에 `chat_dlg`·`act_chat`·`_ChatInputEdit`·`QTextEdit`·`chat_reply`/`audio_status` 등이 없고, 트레이 메뉴 `🪟 아키 팝업 열기`·더블클릭 `_wake_open_popup()`·호출어 음성 대화 경로·원격 `/api/chat` 핸들러가 유지되는지
  - offscreen PySide6에서 핀 고정 버튼 레이아웃(겹침 없음)과 호출어 → 응답 멘트 → STT 질문 → Brain 응답 → TTS 흐름 종단 검증
- 기존 테스트 포함 전체 테스트 통과 확인.
