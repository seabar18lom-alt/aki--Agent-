"""aki-agent v1.2.0 — 보이스 전용 전환: 텍스트 대화창(chat_dlg)과 '대화창 열기' 버튼 제거.

v1.2.0:
1) 호출 팝업(`aki_agent/wake_popup.py`):
   - 하단 '대화창 열기' 버튼(`chat_btn`), `open_chat_clicked` 신호, `ghostBtn` QSS 제거.
   - 남는 버튼은 '📌 핀 고정' 하나이며 닫기(×) 버튼은 그대로 유지한다.
   - 듣는 중 부제를 "듣고 있어요 — 말씀해 주세요"로 바꿔 음성 전용으로 안내한다.
2) 트레이 앱(`aki_agent/tray_app.py`):
   - `chat_dlg` QDialog(대화 로그·입력칸·보내기·재생 중지/다시듣기·모델 배지)와 전용 핸들러·시그널·헬퍼 제거.
   - 트레이 메뉴 '대화 창 열기'(act_chat) 제거, 트레이 더블클릭은 '아키야' 호출 팝업(`_wake_open_popup`)을 연다.
   - 호출어 음성 대화(호출어 → 응답 멘트 → STT → Brain.chat → TTS)와 원격 API `/api/chat`는 그대로 유지.
3) 버전·문서:
   - `__version__ = "1.2.0"`, `config/agent.example.json` version 1.2.0, `CHANGELOG_v1.2.0.md`, README 갱신.
"""

__version__ = "1.2.0"
