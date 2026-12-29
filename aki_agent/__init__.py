"""aki-agent v1.5.0 — Pilot 1: Skydive 기반 안전 화면 제어 엔진 + 트레이/HUD 상태·긴급 정지 + 원격 pilot.status.

v1.5.0:
1) Pilot 1 안전 화면 제어 엔진 — `aki_agent/pilot_loop.py`, `aki_agent/pilot_adapters.py`:
   - 주 제어 경로는 기존 Skydive 클라이언트(`AX`/`mouse`/`keyboard`). `PilotDriver` 프로토콜로 분리해
     Skydive 미연결 시에도 테스트/시뮬레이션 드라이버로 동작한다.
   - 안전 가드(전부 필수 · 실패 폐쇄): 최대 스텝 기본 8(설정 1~20), 유휴 타임아웃 기본 300초(5분),
     긴급 정지(`Esc` 2회 또는 사용자 마우스 이동 누적 40px 이상, 주입 가능 감지기 + Windows ctypes 폴링),
     비밀번호/민감 필드(`password`·`비밀번호`·`패스워드`·`pin`·`cvc`·`card`·`otp`·`주민번호`·`api_key`·`secret`
     등, `is_password`) 클릭·입력 무조건 차단, `RiskPolicy`/`ApprovalQueue` 승인 게이트(위험 버튼·위험
     단축키 `Ctrl+W`·`Alt+F4`·`Shift+Del`·`Delete` 등·`Enter` 제출·줄바꿈 입력 → `approval_required`,
     승인 후 `execute_approved()`로만 실행).
   - 선택적 UIA/OCR 얇은 어댑터(`uiautomation` 있으면 사용, Windows OCR PowerShell) — 미설치·Linux는
     조용히 비활성 폴백, 무거운 패키지 추가 없음.
   - `AppearanceBridge` 연동: 실행 중 `base="working"`, 종료·중단 시 `base="idle"` 자동 발신.
   - 원격 우체통 읽기 전용 `pilot.status` 추가(11번째 화이트리스트 action, 상태를 바꾸지 않음).
2) 트레이/HUD 최소 연동:
   - HUD 우측 패널 `Pilot` 행(대기 / 실행 중 / 승인 대기 / 중단됨) + 하단 `🛑 긴급 정지` 버튼(텍스트 입력 아님),
     트레이 메뉴 `🤖 파일럿: <상태>`·`🛑 파일럿 긴급 정지`.
3) v1.2.0 보이스 전용 규칙 유지 — 텍스트 대화창·`대화창 열기` 금지.

v1.4.0:
1) 호출어 안정성 — `aki_agent/wake_word.py`, `aki_agent/wake_log.py`, `job_watcher.py`:
   - `WakeWordListener` 워치독: 마이크 열기 실패·읽기 오류·입력 멈춤(stall)으로 세션이 끝나면
     지수 백오프(기본 1→2→4… 최대 30초, `watchdog_backoff_sec`/`watchdog_backoff_max_sec`)로
     자동 재시작한다. 안정 구간(`watchdog_reset_after_sec`)을 지나면 백오프를 초기화하고,
     `on_restart` 콜백으로 트레이 상태를 동기화한다.
   - 회전 파일 로그 `logs/wake_word.log` (`WakeEventLogger`, RotatingFileHandler 512KB×3):
     시작/중지/에러/재시작/마이크 장치/입력 레벨 요약(15초 간격)/인식 결과 요약.
     **원본 오디오(PCM·WAV)는 절대 저장하지 않으며** 전사문은 숫자 마스킹 + 24자 요약만 남긴다.
   - 원격 우체통 `wake.status` 액션(읽기 전용): 리스너 가동 여부·마이크 이름·재시작 횟수·최근 에러 요약.
2) Voice ID(내 목소리 본인인증) — `aki_agent/voice_id.py`:
   - 오픈울트론의 3문장 등록 UX만 참고한 자체 클린 구현(원본 코드·모델 없음, torch/onnxruntime 없음).
   - numpy가 있으면 numpy, 없으면 표준 라이브러리만으로 멜 로그 에너지 + DCT 케프스트럼(c1..c13)
     평균·표준편차 26차원 특징을 뽑아 코사인 유사도로 검증한다.
   - `config.voice_id`: `enabled`(기본 False), `threshold`(0.30~0.98, 기본 0.70), `profile_path`,
     `min_duration_sec`(기본 0.8초 — 더 짧은 발화는 판정 불가로 통과), `enroll_sentences`.
   - 프로필 파일에는 특징 벡터만 저장(원본 오디오 없음). 미등록·비활성 시 기존 호출어 동작에 영향 0.
   - 설정 창 `음성 호출` 탭: 켜기/끄기, 임계값, 3문장 등록 안내·녹음 버튼, 프로필 삭제, 한계 안내.
3) 울트론형 HUD 미니 상태창 + v0.4 외형 슬롯 계약 — `aki_agent/hud_window.py`, `appearance_bridge.py`:
   - 트레이 `📊 HUD 상태창`으로 열고 닫는 다크 HUD(보이스 전용: 텍스트 입력칸·대화창 없음).
   - 좌/중앙에 투명 배경(`#00000000`) 아키 외형 슬롯 예약 + v0.4 pack 전까지 플레이스홀더 오브/링.
   - `AppearanceBridge`: `{"type":"appearance:state","base":"idle|talking|working",
     "emotion":"neutral|happy|sad|angry|surprised|embarrassed","durationMs":4000,"rms":0.0}`
     검증·클램프·프로토타입 키 방어(`constructor`/`__proto__`/`toString`) + 구독·JSON 파일 브리지.
   - 우측 패널: CPU/RAM/GPU/VRAM/현재 Ollama 모델(7b·14b)/호출어 리스너 상태/Voice ID ON·OFF,
     1.5초 주기 비차단 갱신(수집은 워커 스레드), 창을 닫으면 갱신·애니메이션 타이머 정지.
4) v1.2.0 보이스 전용 규칙 유지 — 텍스트 대화창·`대화창 열기` 버튼은 부활시키지 않는다.
"""

__version__ = "1.5.0"
