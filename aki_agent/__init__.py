"""aki-agent v0.9.1 — 원격 스크린샷 Drive 자동 복사 + 원격 자체 업데이트(agent.update).

v0.9.1: 원격 작업(`agent.task`·`skydive.task`)이 만든 스크린샷 이미지(.jpg/.jpeg/.png/.webp, 25MB 이하,
설정된 `skydive.screenshot_dir` 안)를 Google Drive의 `remote_jobs_dir/results/`로 자동 복사해
폰에서 바로 볼 수 있게 한다. artifacts 메타데이터·Markdown 링크를 결과에 남기고, 복사 실패는
작업 전체를 깨지 않고 `artifact_warnings`로 알린다.
또한 화이트리스트 원격 액션 `agent.update`를 추가해 `04_원격-작업-요청/inbox`만으로
GitHub Releases 최신 버전 확인·SHA-256 검증·v0.8.0 자동 업데이트 핸드오버
(`--apply-pending-and-relaunch`)를 실행할 수 있다(사용자 config/agent.json·persona.aki.json은 보존).
"""

__version__ = "0.9.1"
