"""aki-agent v1.0.0 — 제한된 멀티스텝 Skydive 에이전트 루프 (observe -> plan -> act -> verify).

v1.0.0: 복합 PC/브라우저 작업(또는 `payload.mode="multi_step"`)을 최대 `max_steps`(기본 8, 상한 15) 안에서
observe(Skydive 창/AX/DOM 요약) -> plan(Gemini API 우선, 503/할당량 초과/오류 시 로컬 Ollama 자동 폴백,
깨진 JSON 1회 재시도 후 안전 중단) -> act(Skydive 1단계 실행) -> verify 루프로 수행한다.
결제·송금·비밀번호·로그인·계정 삭제·파일 삭제는 자동 실행을 차단하고 `needs_approval`로 안전 중단하며
가능 시 현재 화면 스크린샷을 저장한다. 루프 중·최종 스크린샷은 v0.9.1의 `copy_screenshot_artifacts`로
`remote_jobs_dir/results/`에 자동 복사되고, `results/*.md`·`*.json`에 단계별 실행 로그(`step 1..N`)를 남긴다.
기존 단발 명령("현재 화면 보여줘", "메모장 열어줘", 단순 채팅)은 빠른 경로(fast path)를 그대로 유지한다.
"""

__version__ = "1.0.0"

