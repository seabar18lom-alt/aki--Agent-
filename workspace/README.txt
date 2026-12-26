aki-agent 로컬 파일 작업 전용 폴더(workspace)입니다.

- 아키(file_worker)는 config/agent.json의 file_access.allowed_roots 안에서만
  파일 목록·읽기·검색·쓰기가 가능합니다. 기본 허용 폴더가 바로 이 workspace 입니다.
- .env, client_secrets.json, token.json, *.key, *.pem, credentials*, *secret*, *password* 같은
  민감 파일은 읽기·쓰기가 모두 차단됩니다.
- 기존 파일 덮어쓰기는 기본적으로 승인 대기(pending_actions.json)로 등록되고,
  `run.bat approvals approve <ID> --execute`로 승인해야 반영됩니다.
  (CLI에서 --overwrite를 명시하면 바로 덮어쓰기 가능)
- 삭제는 기본 비활성(allow_delete=false)이며, 켜더라도 항상 승인 후에만 실행됩니다.
- 이 폴더의 파일 내용은 하이브리드 외부 무료 API(GEMINI_API_KEY)로 자동 전송되지 않습니다.
