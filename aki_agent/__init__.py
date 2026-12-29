"""aki-agent v1.3.0 — 오픈울트론의 실용 강점 흡수: 도구 레지스트리·위험 정책 + 즉답 라우터 + Ollama 모델 원클릭 전환.

v1.3.0:
1) `aki_agent/tool_registry.py` — ToolRegistry + RiskPolicy:
   - 도구 메타데이터(name, description, risk_level: read_only/local_write/high_risk, handler, timeout_s) 등록.
   - 고위험·외부 연락·삭제·결제·전원 패턴은 자동 실행하지 않고 승인 필요 플래그(및 승인 큐 `tool_call`) 반환.
   - 타임아웃·예외·비활성·미등록 도구는 크래시 없이 ToolCallResult로 반환(실패 폐쇄).
2) `aki_agent/system_stats.py` + `aki_agent/instant_router.py` — LLM 없는 즉답 경로:
   - 짧은 한국어/영어 질문(시각·날짜, CPU/RAM/GPU/VRAM, 현재/설치된 Ollama 모델)을 LLM 호출 없이 즉답.
   - psutil(미설치 시 Windows ctypes / Linux /proc/meminfo·loadavg 폴백) + nvidia-smi(없으면 사유만 남김).
   - `Brain.chat`은 Skydive 다음·LLM 앞에서 안전하게 연계하며, 실패·비매칭 시 기존 LLM 흐름으로 폴백.
3) `aki_agent/ollama_models.py` + 트레이/설정 — Ollama 모델 원클릭 스위치:
   - `/api/tags` 우선, 실패 시 `ollama list` 폴백으로 설치 모델 목록을 읽어 `brain.ollama_model`만 교체 저장.
   - 14b 이상 또는 8GB 초과 모델은 RTX 3060 12GB 실측 근거로 경고 표시.
   - 기존 `config/agent.json`의 다른 필드(음성 가중치·호출어·우체통 등)는 보존, 손상 JSON은 덮어쓰지 않음.
4) v1.2.0 보이스 전용 규칙 유지 — 텍스트 대화창·`대화창 열기` 버튼은 부활시키지 않음.
"""

__version__ = "1.3.0"
