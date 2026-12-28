"""aki-agent v1.0.2 — 멀티 모니터 포커스 동기화("on another monitor") 및 open_url 기본 브라우저 직행.

v1.0.2: 실전 Windows 멀티 모니터 테스트(aki-test-006-youtube-ananta-v101)에서 발견된
포커스 모니터 불일치 문제를 수정했다.
1) 멀티 모니터 포커스 동기화: Skydive 응답·오류 JSON·프레임의 `focus.monitor`(없으면 기본 1)를
   추적해 해당 모니터로 fresh screenshot을 동기화하고, `"on another monitor"`·`"Focused window changed"`
   오류 발생 시 `focus.monitor` 번호로 즉시 fresh screenshot 후 1회 자동 재시도한다.
   최종·오류 종료 캡처도 현재 포커스 모니터를 우선 촬영해 `results/`에 복사한다.
2) `open_url` 안정화: `Win+R` 키보드 단축키 대신 `http://`/`https://` 검증 후 Python
   `webbrowser.open(url)`(Windows 기본 브라우저)로 즉시 열고 1.5초 대기 뒤 `focus.monitor`로
   fresh screenshot 1회를 촬영한다.
"""

__version__ = "1.0.2"



