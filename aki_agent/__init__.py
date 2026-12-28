"""aki-agent v0.9.0 — 원격 자유 명령 연결(Google Drive 우체통 agent.task · 담당: 아키 inbox/*.md → 하이브리드 두뇌/Ollama 폴백 · Skydive · 결과 기록).

v0.9.0: 기존 화이트리스트 6종 액션은 그대로 두고, 자유 형식 원격 작업(`agent.task` JSON 및
`담당: 아키`/`target: aki` markdown 우체통)을 아키의 하이브리드 두뇌(로컬 Ollama qwen2.5:7b
우선, Gemini API 503/쿼터 초과 시 자동 로컬 폴백)와 Skydive PC 제어로 처리한다.
결과는 `done/`·`failed/` 기록과 함께 `results/`의 사람이 읽는 `.md`와 구조화 `.json`으로 남긴다.
"""

__version__ = "0.9.0"
