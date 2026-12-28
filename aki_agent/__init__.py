"""aki-agent v1.0.1 — 제한된 멀티스텝 Skydive 에이전트 루프 상태 동기화 및 반복 루프 방지.

v1.0.1: 실전 Windows 테스트(aki-test-005-youtube-ananta)에서 발견된 2건을 수정했다.
1) Skydive 상태 동기화: 루프 시작 시 및 `open_app`/`open_url`/`focus_window` 성공 직후
   fresh screenshot 1회로 Skydive `previous screenshot` 상태를 갱신하고,
   `"No previous screenshot"` 또는 `"Foreground window changed"` 오류 발생 시 즉시
   fresh screenshot 1회 촬영 후 같은 행동을 1회 자동 재시도한다(중간 동기화 캡처는 `results/`에 과다 복사하지 않음).
2) 반복 루프 방지 & 웹 검색 직행: 동일한 `action+args`가 연속 2회 반복되면 플래너 프롬프트에
   강제 경고(`[반복 경고]`)를 주입하고, YouTube 등 웹 검색은 `open_url` 검색 결과 URL 직행 및
   입력 후 `Enter` 수행을 안내한다. `max_steps` 도달 또는 오류 종료 시에도 종료 화면 스크린샷 1장을
   저장해 `results/`로 복사한다.
"""

__version__ = "1.0.1"


