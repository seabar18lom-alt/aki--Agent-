"""aki-agent v0.9.1 원격 자유 작업(agent.task / inbox/*.md) · 결과·스크린샷 자동 복사 모듈.

무엇
- Google Drive 동기화 우체통(`04_원격-작업-요청/inbox`)에 올라온 자유 형식 요청을
  아키의 하이브리드 두뇌(`brain.py`: 로컬 Ollama qwen2.5:7b 우선 + Gemini API 선택 에스컬레이션,
  API 503/쿼터 초과 시 로컬 Ollama 자동 폴백)로 처리한다.
- PC/UI 조작 의도가 있는 요청은 `brain.py`가 기존 `skydive.py`(SkydiveBridge)로 넘기며,
  민감 키워드(결제·송금·비밀번호·로그인·삭제·구매 등)는 기존 승인 큐(`approval.py`)를 그대로 거친다.
- 결과는 구조화 JSON과 사람이 읽는 Markdown으로 만들어 `results/`에 기록한다.

지원 입력
1) JSON(`inbox/*.json`):
   - `{"request_id": "...", "action": "agent.task", "payload": {"prompt": "...", "title": "..."}}`
   - 또는 action 없이 최상위/`payload`에 `prompt`만 있어도 `agent.task`로 인식한다.
   - `payload` 대신 README 규격의 `params`도 그대로 받는다(기존 6종 액션 포함).
2) Markdown(`inbox/*.md`):
   - 상단/헤더 줄에 `담당: 아키` 또는 `target: aki` (frontmatter `---` 포함)가 있으면 가져간다.
   - `담당: 제미나이` 처럼 다른 담당이 적힌 파일과 담당 표기가 없는 파일은 건드리지 않고 그대로 둔다.
   - `request_id`가 없으면 파일 내용 해시로 결정적 ID를 만들어 재시작·재동기화에도 중복 실행을 막는다.

보안 원칙
- 임의 셸/결제/영구 삭제/비밀번호·토큰·민감 파일 열람 요청은 JobWatcher의 검증 단계에서 failed/로 거부된다.
- 결과 파일·로그에 API 키·토큰·비밀번호 같은 민감 패턴이 섞이지 않도록 `redact_sensitive_text()`로 가린다.
- 파일 내용을 외부 API로 자동 전송하지 않는다(민감 패턴이 대화에 있으면 brain.py가 외부 API를 차단).
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from aki_agent.brain import SENSITIVE_PATTERNS
from aki_agent.skydive import build_skydive_handler

logger = logging.getLogger("aki_agent.remote_task")

REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
DEFAULT_MAX_PROMPT_CHARS = 8000
REDACTED = "[REDACTED]"

# v0.9.1: 원격 작업이 만든 스크린샷을 results/로 자동 복사할 때의 안전 한도
SCREENSHOT_EXTENSIONS: frozenset[str] = frozenset({".jpg", ".jpeg", ".png", ".webp"})
DEFAULT_MAX_ARTIFACT_BYTES = 25 * 1024 * 1024  # 25 MB
DEFAULT_SCREENSHOT_DIR = "outputs/skydive"

_LABELED_SCREENSHOT_RE = re.compile(r"(?:화면\s*캡처\s*저장|결과\s*화면\s*저장)\s*[:：]\s*(.+)")
_QUOTED_IMAGE_PATH_RE = re.compile(r"[\"']([^\"'\r\n]+?\.(?:jpe?g|png|webp))[\"']", re.IGNORECASE)
_IMAGE_EXT_RE = re.compile(r"\.(?:jpe?g|png|webp)(?:$|[?#])", re.IGNORECASE)
_MARKDOWN_LINK_RE = re.compile(r"^\[[^\]]*\]\(([^)]+)\)$")
_IMAGE_PATH_HINT_KEYS: frozenset[str] = frozenset(
    {
        "image",
        "images",
        "image_path",
        "imagepath",
        "screenshot",
        "screenshot_path",
        "screenshots",
        "saved_images",
        "saved_image",
        "path",
        "file",
        "file_path",
        "files",
    }
)

# 자유 작업 payload에서 요청 본문으로 인정하는 키(우선순위 순).
PROMPT_KEYS: tuple[str, ...] = ("prompt", "text", "task", "message", "request", "question", "내용", "요청")
TITLE_KEYS: tuple[str, ...] = ("title", "subject", "제목")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def redact_sensitive_text(text: Any) -> str:
    """API 키·토큰·비밀번호·주민번호/카드번호 모양을 결과·로그에 남기기 전에 가린다."""
    out = str(text or "")
    if not out:
        return out
    for _name, pattern in SENSITIVE_PATTERNS:
        try:
            out = pattern.sub(REDACTED, out)
        except Exception:
            continue
    return out


def redact_sensitive_obj(obj: Any) -> Any:
    """딕셔너리/리스트 안의 모든 문자열에 redact_sensitive_text를 재귀 적용한다."""
    if isinstance(obj, str):
        return redact_sensitive_text(obj)
    if isinstance(obj, dict):
        return {str(k): redact_sensitive_obj(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact_sensitive_obj(v) for v in obj]
    return obj


# ---------------------------------------------------------------------------
# v0.9.1: 스크린샷 결과 자동 복사(results/로 복사해 폰 Drive에서 바로 보기)
# ---------------------------------------------------------------------------

def _clean_path_token(raw: Any) -> str:
    token = str(raw or "").strip().strip("`").strip()
    token = token.rstrip(",;").strip()
    m = _MARKDOWN_LINK_RE.match(token)
    if m:
        token = m.group(1).strip()
    return token.strip().strip("\"'`").strip()


def extract_screenshot_paths(value: Any) -> list[str]:
    """문자열/딕셔너리/리스트에서 스크린샷 이미지 경로 후보를 추출한다.

    - `화면 캡처 저장: <path>` / `결과 화면 저장: <path>` 라벨 줄
    - 따옴표로 감싼 이미지 경로
    - 경로 구분자(`/`, `\\`)가 있거나 image/screenshot 류 키 아래에 있는 `.jpg/.jpeg/.png/.webp` 문자열
    실제 복사 허용 여부(스크린샷 폴더 안·이미지 확장자·크기 한도)는 `copy_screenshot_artifacts()`가 다시 검사한다.
    """
    found: list[str] = []

    def _add(raw: Any) -> None:
        path = _clean_path_token(raw)
        if path and _IMAGE_EXT_RE.search(path) and path not in found:
            found.append(path)

    def _walk(obj: Any, key_hint: str = "") -> None:
        if isinstance(obj, str):
            for line in obj.splitlines():
                m = _LABELED_SCREENSHOT_RE.search(line)
                if m:
                    _add(m.group(1))
            for m in _QUOTED_IMAGE_PATH_RE.finditer(obj):
                _add(m.group(1))
            s = obj.strip()
            if "\n" not in s and len(s) <= 600 and _IMAGE_EXT_RE.search(s):
                if "/" in s or "\\" in s or key_hint.lower() in _IMAGE_PATH_HINT_KEYS:
                    _add(s)
        elif isinstance(obj, dict):
            for k, v in obj.items():
                _walk(v, str(k))
        elif isinstance(obj, (list, tuple, set)):
            for item in obj:
                _walk(item, key_hint)

    _walk(value)
    return found


def collect_result_screenshot_paths(result: Any) -> list[str]:
    """작업 결과 딕셔너리(tool_calls·response·stdout 등)에서 스크린샷 경로 후보를 모은다.

    요청 원문(prompt)과 이미 기록된 artifacts/artifact_warnings는 제외해 사용자 입력·중복 복사를 피한다.
    """
    if isinstance(result, dict):
        scan: Any = {
            k: v for k, v in result.items() if k not in ("prompt", "artifacts", "artifact_warnings")
        }
    else:
        scan = result
    return extract_screenshot_paths(scan)


def resolve_screenshot_dir(screenshot_dir: str | Path | None = None, base_dir: str | Path | None = None) -> Path:
    """설정된 `skydive.screenshot_dir`(상대 경로면 base_dir 기준)를 절대 경로로 푼다."""
    root = Path(base_dir).resolve() if base_dir else Path(__file__).resolve().parent.parent
    raw = str(screenshot_dir or "").strip() or DEFAULT_SCREENSHOT_DIR
    p = Path(raw).expanduser()
    if not p.is_absolute():
        p = root / p
    return p.resolve()


def _is_within(child: Path, parent: Path) -> bool:
    try:
        rel = os.path.relpath(str(child), str(parent))
    except ValueError:
        return False
    if rel == ".":
        return True
    return not rel.startswith(".." + os.sep) and rel != ".." and not os.path.isabs(rel)


def _safe_artifact_token(text: str, max_len: int = 40) -> str:
    token = re.sub(r"[^A-Za-z0-9._-]+", "_", str(text or "")).strip("._-")
    return token[:max_len] or "file"


def copy_screenshot_artifacts(
    paths: Iterable[str] | None,
    *,
    screenshot_dir: str | Path,
    results_dir: str | Path,
    request_id: str,
    base_dir: str | Path | None = None,
    max_bytes: int = DEFAULT_MAX_ARTIFACT_BYTES,
    now: Callable[[], datetime] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """스크린샷 이미지 파일들을 results/로 안전하게 복사한다.

    - `screenshot_dir` 안의 `.jpg/.jpeg/.png/.webp` 파일만 허용(심볼릭 링크로 밖을 가리켜도 거부).
    - `max_bytes`(기본 25 MB)보다 큰 파일은 복사하지 않고 경고를 남긴다.
    - 복사 실패(권한·디스크 오류·원본 없음)는 예외를 던지지 않고 경고로 돌려줘 작업 전체를 깨지 않는다.
    - 파일 이름은 `<request_id>_<UTC시각>_<원본이름>`으로 만들고, 이미 있으면 `_2`, `_3`을 붙여 덮어쓰지 않는다.

    반환: (artifacts, warnings)
    """
    root = resolve_screenshot_dir(screenshot_dir, base_dir)
    results = Path(results_dir)
    artifacts: list[dict[str, Any]] = []
    warnings: list[str] = []
    seen_sources: set[str] = set()
    stamp_dt = now() if now is not None else datetime.now(timezone.utc)
    stamp = stamp_dt.strftime("%Y%m%d-%H%M%S")
    req_token = _safe_artifact_token(request_id or "task", 40)
    try:
        max_bytes_int = int(max_bytes)
    except (TypeError, ValueError):
        max_bytes_int = DEFAULT_MAX_ARTIFACT_BYTES

    candidates: list[Path] = []
    for raw in paths or []:
        raw_str = _clean_path_token(raw)
        if not raw_str:
            continue
        candidate = Path(raw_str).expanduser()
        if not candidate.is_absolute():
            options: list[Path] = []
            if base_dir is not None:
                options.append(Path(base_dir).resolve() / candidate)
            options.append(root / candidate)
            options.append(root / candidate.name)
            candidate = next((o for o in options if o.exists()), options[0])
        candidates.append(candidate)

    try:
        results.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return [], [f"결과 폴더(results)를 만들지 못해 캡처 파일을 복사하지 못했어요: {exc}"]

    for candidate in candidates:
        name_hint = candidate.name or str(candidate)
        try:
            resolved = candidate.resolve()
        except OSError:
            resolved = candidate
        source_key = str(resolved)
        if source_key in seen_sources:
            continue
        seen_sources.add(source_key)

        if not _is_within(resolved, root):
            warnings.append(f"스크린샷 폴더 밖의 파일이라 복사하지 않았어요: {name_hint}")
            continue
        if resolved.suffix.lower() not in SCREENSHOT_EXTENSIONS:
            warnings.append(f"이미지(jpg·jpeg·png·webp) 파일이 아니어서 복사하지 않았어요: {name_hint}")
            continue
        if not resolved.is_file():
            warnings.append(f"스크린샷 원본 파일을 찾을 수 없어요: {name_hint}")
            continue
        try:
            size = resolved.stat().st_size
        except OSError as exc:
            warnings.append(f"스크린샷 파일 크기를 확인하지 못했어요({name_hint}): {exc}")
            continue
        if size <= 0:
            warnings.append(f"빈 스크린샷 파일이라 복사하지 않았어요: {name_hint}")
            continue
        if size > max_bytes_int:
            limit_mb = max_bytes_int / (1024 * 1024)
            warnings.append(
                f"스크린샷 파일이 너무 커서({size / (1024 * 1024):.1f} MB > {limit_mb:g} MB) 복사하지 않았어요: {name_hint}"
            )
            continue

        dest_name = f"{req_token}_{stamp}_{_safe_artifact_token(resolved.name, 120)}"
        dest = results / dest_name
        counter = 2
        while dest.exists():
            dest = results / f"{Path(dest_name).stem}_{counter}{Path(dest_name).suffix}"
            counter += 1
        try:
            shutil.copy2(resolved, dest)
        except Exception as exc:
            warnings.append(f"스크린샷 복사에 실패했어요({name_hint}): {exc}")
            continue
        copied_size = size
        try:
            copied_size = dest.stat().st_size
        except OSError:
            pass
        digest = ""
        try:
            digest = hashlib.sha256(dest.read_bytes()).hexdigest()
        except OSError:
            digest = ""
        artifacts.append(
            {
                "kind": "screenshot",
                "name": dest.name,
                "path": dest.name,
                "size_bytes": int(copied_size),
                "sha256": digest,
            }
        )
    return artifacts, warnings


# ---------------------------------------------------------------------------
# Markdown 우체통 파서
# ---------------------------------------------------------------------------

_META_KEYS: dict[str, str] = {
    "담당": "assignee",
    "담당자": "assignee",
    "대상": "assignee",
    "할당": "assignee",
    "target": "assignee",
    "assignee": "assignee",
    "to": "assignee",
    "agent": "assignee",
    "request_id": "request_id",
    "requestid": "request_id",
    "id": "request_id",
    "요청id": "request_id",
    "요청아이디": "request_id",
    "요청번호": "request_id",
    "title": "title",
    "제목": "title",
    "subject": "title",
    "from": "from",
    "보낸이": "from",
    "작성자": "from",
    "created_at": "created_at",
    "created": "created_at",
    "생성시각": "created_at",
    "priority": "priority",
    "우선순위": "priority",
    "action": "action",
    "작업": "action",
}


def _norm_meta_key(key: str) -> str:
    return re.sub(r"[\s_]+", "", str(key or "").strip().lower())


_META_KEYS_NORM: dict[str, str] = {_norm_meta_key(k): v for k, v in _META_KEYS.items()}
_META_LINE_RE = re.compile(
    r"^\s*(?:[-*•]\s*)?(?:\*\*|__)?\s*(?P<key>[^:：]{1,30}?)\s*(?:\*\*|__)?\s*[:：]\s*(?P<val>.*?)\s*$"
)
_H1_RE = re.compile(r"^\s*#\s+(.+?)\s*#*\s*$")
_AKI_WORD_RE = re.compile(r"(?<![a-z0-9])aki(?![a-z0-9])")


def _parse_meta_line(line: str) -> tuple[str, str] | None:
    m = _META_LINE_RE.match(line)
    if not m:
        return None
    key = _META_KEYS_NORM.get(_norm_meta_key(m.group("key")))
    if not key:
        return None
    val = m.group("val").strip().strip("*").strip().strip("\"'`").strip()
    return key, val


def assignee_is_aki(value: str) -> bool:
    """담당 표기 값이 아키를 가리키는지 판별한다(`담당: 아키`, `target: aki`, `@aki`, `아키(메타 뮤즈)` 등)."""
    raw = str(value or "").strip().lower()
    if not raw:
        return False
    tokens = [t.strip() for t in re.split(r"[,/|&+;]", raw) if t.strip()]
    for token in tokens:
        # 괄호/대괄호 안 부연은 제외하고 본체만 본다. 예: "아키(메타 뮤즈)" -> "아키"
        primary = re.split(r"[(\[]", token, maxsplit=1)[0].strip().strip(" .@'\"`")
        if "아키" in primary:
            return True
        if _AKI_WORD_RE.search(primary):
            return True
    return False


def derive_markdown_request_id(text: str, filename: str = "") -> str:
    """헤더에 request_id가 없을 때 내용 해시 기반의 결정적 ID를 만든다(재시작·재동기화에도 중복 실행 방지).

    해시는 파일 이름이 아니라 내용만으로 계산하므로, 드라이브가 파일을 복제·개명해도 같은 내용이면
    같은 request_id가 되어 재실행되지 않는다.
    """
    digest = hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()[:16]
    rid = f"md-{digest}"
    return rid[:128]


def parse_markdown_mailbox(text: str, filename: str = "") -> dict[str, Any] | None:
    """Markdown 우체통 파일을 해석한다.

    반환: `{"target": "aki", "request_id": ..., "title": ..., "prompt": ..., "meta": {...}}`
    담당이 아키가 아니거나 담당 표기가 없으면 None을 돌려준다(파일을 건드리지 않기 위함).
    """
    normalized = str(text or "").lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")

    meta: dict[str, str] = {}
    header_idx: set[int] = set()
    title = ""
    idx = 0
    total = len(lines)

    # 1) 선택적 YAML frontmatter (--- ... ---)
    first_nonblank = 0
    while first_nonblank < total and not lines[first_nonblank].strip():
        first_nonblank += 1
    if first_nonblank < total and lines[first_nonblank].strip() == "---":
        close = -1
        for j in range(first_nonblank + 1, min(total, first_nonblank + 60)):
            if lines[j].strip() == "---":
                close = j
                break
        if close != -1:
            for j in range(first_nonblank, close + 1):
                header_idx.add(j)
                if j == first_nonblank or j == close:
                    continue
                parsed = _parse_meta_line(lines[j])
                if parsed is not None:
                    meta.setdefault(parsed[0], parsed[1])
            idx = close + 1

    # 2) frontmatter 뒤(또는 파일 시작)의 헤더 영역: 제목/메타 줄이 이어지는 동안만 읽는다.
    while idx < total:
        raw_line = lines[idx]
        stripped = raw_line.strip()
        if not stripped:
            # 본문 전 빈 줄만 헤더 영역으로 제거한다. 본문이 이미 시작된 뒤의 빈 줄은 유지.
            if title or meta:
                header_idx.add(idx)
                idx += 1
                continue
            idx += 1
            continue
        h1 = _H1_RE.match(raw_line)
        if h1 and not title and not meta:
            title = h1.group(1).strip()
            header_idx.add(idx)
            idx += 1
            continue
        parsed = _parse_meta_line(raw_line)
        if parsed is not None:
            meta.setdefault(parsed[0], parsed[1])
            header_idx.add(idx)
            idx += 1
            continue
        # 메타 줄이 연속으로 나온 뒤의 H1 제목도 허용
        if h1 and not title:
            title = h1.group(1).strip()
            header_idx.add(idx)
            idx += 1
            continue
        break

    assignee_raw = meta.get("assignee", "")
    if not assignee_is_aki(assignee_raw):
        return None

    body_lines = [ln for i, ln in enumerate(lines) if i not in header_idx]
    prompt = "\n".join(body_lines).strip()
    if not title:
        title = meta.get("title", "").strip()
    if not title:
        for ln in prompt.splitlines():
            s = ln.strip().lstrip("#-*• ").strip()
            if s:
                title = s[:80]
                break
    if not title:
        title = Path(filename).stem if filename else "원격 작업"

    rid = meta.get("request_id", "").strip()
    if not rid or not REQUEST_ID_RE.match(rid):
        rid = derive_markdown_request_id(normalized, filename)

    return {
        "target": "aki",
        "request_id": rid,
        "title": title[:120],
        "prompt": prompt,
        "meta": meta,
    }


def build_markdown_job_dict(parsed: dict[str, Any], filename: str = "") -> dict[str, Any]:
    """parse_markdown_mailbox 결과를 JobWatcher가 처리할 작업 딕셔너리로 변환한다."""
    return {
        "request_id": str(parsed.get("request_id") or ""),
        "action": "agent.task",
        "payload": {
            "prompt": str(parsed.get("prompt") or ""),
            "title": str(parsed.get("title") or ""),
            "mailbox": "markdown",
            "source_file": filename,
        },
    }


# ---------------------------------------------------------------------------
# JSON 자유 작업 정규화
# ---------------------------------------------------------------------------

def looks_like_free_form_job(raw_job: dict[str, Any], payload: dict[str, Any]) -> bool:
    """action이 비어 있는 JSON이 자유 형식 프롬프트 작업인지 판별한다."""
    for key in ("prompt", "message", "question"):
        if isinstance(raw_job.get(key), str) and raw_job.get(key, "").strip():
            return True
        if isinstance(payload.get(key), str) and payload.get(key, "").strip():
            return True
    return False


def normalize_agent_task_payload(raw_job: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    """`agent.task` payload를 정규화한다(prompt/title을 payload 안으로 모은다)."""
    out = dict(payload or {})
    prompt = ""
    for key in PROMPT_KEYS:
        val = out.get(key)
        if isinstance(val, str) and val.strip():
            prompt = val
            break
    if not prompt:
        for key in PROMPT_KEYS:
            val = raw_job.get(key)
            if isinstance(val, str) and val.strip():
                prompt = val
                break
    out["prompt"] = prompt

    title = ""
    for key in TITLE_KEYS:
        val = out.get(key)
        if isinstance(val, str) and val.strip():
            title = val.strip()
            break
    if not title:
        for key in TITLE_KEYS:
            val = raw_job.get(key)
            if isinstance(val, str) and val.strip():
                title = val.strip()
                break
    if title:
        out["title"] = title
    for opt_key in ("mode", "max_steps"):
        if opt_key not in out and opt_key in raw_job and raw_job.get(opt_key) not in (None, ""):
            out[opt_key] = raw_job.get(opt_key)
    return out


# ---------------------------------------------------------------------------
# v1.0.0: 단발 fast path vs 복합 멀티스텝 에이전트 루프 라우팅 판별
# ---------------------------------------------------------------------------

_MULTI_STEP_PC_CONTEXT_RE = re.compile(
    r"(?:크롬|엣지|브라우저|유튜브|제미나이|챗지피티|네이버|구글|노션|메모장|계산기|탐색기|카카오톡|카톡"
    r"|화면|스크린\s?샷|캡처|캡쳐|웹\s?사이트|사이트|https?://"
    r"|(?<![A-Za-z0-9_])(?:chrome|msedge|edge|browser|youtube|gemini|chatgpt|google|naver|notion|notepad|screenshot)(?![A-Za-z0-9_]))",
    re.IGNORECASE,
)

_MULTI_STEP_ACTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "open",
        re.compile(
            r"(?:열어서|열고|열어\s*(?:줘|주세요|봐)?|켜서|켜고|켜\s*(?:줘|주세요|봐)?|띄워|띄우고|실행해|실행하고"
            r"|들어가서|들어가고|이동해|접속해|방문해"
            r"|(?<![A-Za-z0-9_])(?:open|launch|go\s+to|visit)(?![A-Za-z0-9_]))",
            re.IGNORECASE,
        ),
    ),
    (
        "search",
        re.compile(
            r"(?:검색해|검색하고|검색한|찾아서|찾아보고|(?<![A-Za-z0-9_])search(?![A-Za-z0-9_]))",
            re.IGNORECASE,
        ),
    ),
    (
        "interact",
        re.compile(
            r"(?:클릭해|클릭하고|눌러서|누르고|선택해|선택하고|재생해|재생하고|재생\s*중|재생중|틀어서|틀고"
            r"|물어봐|물어보고|질문해|질문하고|입력해|입력하고|타이핑해|쳐서|작성해|작성하고|복사해|붙여넣|스크롤"
            r"|(?<![A-Za-z0-9_])(?:click|type|ask|play|scroll)(?![A-Za-z0-9_]))",
            re.IGNORECASE,
        ),
    ),
    (
        "capture",
        re.compile(
            r"(?:캡처|캡쳐|스크린\s?샷|화면\s*(?:찍|저장)|(?<![A-Za-z0-9_])screenshot(?![A-Za-z0-9_]))",
            re.IGNORECASE,
        ),
    ),
    (
        "wait",
        re.compile(
            r"(?:\d+\s*초\s*(?:기다|대기)|기다렸다|대기\s*후|(?<![A-Za-z0-9_])wait(?![A-Za-z0-9_]))",
            re.IGNORECASE,
        ),
    ),
    (
        "save",
        re.compile(
            r"(?:구글\s*드라이브에?\s*저장|드라이브에?\s*저장|results에?\s*저장|저장해\s*(?:줘|주세요)?)",
            re.IGNORECASE,
        ),
    ),
)

_MULTI_STEP_CHAIN_RE = re.compile(
    r"(?:켜서|켜고|열어서|열고|들어가서|들어가고|이동해서|이동하고|접속해서|접속하고"
    r"|검색하고|검색해서|검색한\s*(?:뒤|후)|찾아서|클릭하고|클릭해서|입력하고|입력해서"
    r"|눌러서|누르고|재생하고|재생해서|재생\s*중|재생중|캡처하고|캡쳐하고|캡처해서|캡쳐해서"
    r"|물어보고|물어봐서|한\s*(?:뒤|후|다음)|하고\s*나서|다음에|그리고|->|→"
    r"|(?<![A-Za-z0-9_])(?:and\s+then|then)(?![A-Za-z0-9_]))",
    re.IGNORECASE,
)


def should_use_multi_step(
    prompt: str,
    task: dict[str, Any] | None = None,
    *,
    enabled: bool = True,
) -> tuple[bool, str]:
    """복합 PC/브라우저 명령 또는 `mode='multi_step'`만 에이전트 루프로 라우팅한다.

    "현재 화면 보여줘", "메모장 열어줘", 단순 채팅, 단발 제어 요청은 기존 fast path를 유지한다.
    """
    if not enabled:
        return False, "agent_loop_disabled"

    raw_mode = str((task or {}).get("mode") or "").strip().lower()
    if raw_mode in ("multi_step", "multistep", "agent_loop", "loop"):
        return True, "explicit_mode:multi_step"
    if raw_mode in ("single", "fast", "fast_path", "chat", "direct"):
        return False, f"explicit_mode:{raw_mode}"

    text = str(prompt or "").strip()
    if not text:
        return False, "empty"

    if not _MULTI_STEP_PC_CONTEXT_RE.search(text):
        return False, "no_pc_context"

    matched_cats: list[str] = []
    for name, pat in _MULTI_STEP_ACTION_PATTERNS:
        if pat.search(text):
            matched_cats.append(name)

    if len(matched_cats) >= 2 and _MULTI_STEP_CHAIN_RE.search(text):
        return True, "compound_pc_task:" + "+".join(matched_cats)

    return False, "fast_path"


def _extract_skydive_bridge(handler: Any) -> Any | None:
    """brain._skydive_handler(또는 SkydiveCallRecorder)에서 원본 SkydiveBridge를 추출한다."""
    cur = handler
    for _ in range(4):
        if cur is None:
            return None
        if hasattr(cur, "client") and hasattr(cur, "handle_text"):
            return cur
        bound_self = getattr(cur, "__self__", None)
        if bound_self is not None and hasattr(bound_self, "client") and hasattr(bound_self, "handle_text"):
            return bound_self
        if isinstance(cur, SkydiveCallRecorder):
            cur = cur._handler
            continue
        break
    return None


# ---------------------------------------------------------------------------
# Skydive 호출 기록 래퍼
# ---------------------------------------------------------------------------

class SkydiveCallRecorder:
    """SkydiveBridge.handle_text를 감싸 실제로 수행/승인대기 된 PC 동작을 기록한다."""

    def __init__(self, handler: Callable[[str], Any]) -> None:
        self._handler = handler
        self.calls: list[dict[str, Any]] = []

    def clear(self) -> None:
        self.calls.clear()

    def __call__(self, text: str) -> Any:
        resp = self._handler(text)
        if resp is not None:
            kind = str(getattr(resp, "kind", "") or "")
            ok = bool(getattr(resp, "ok", True))
            needs = bool(getattr(resp, "needs_approval", False))
            aid = str(getattr(resp, "action_id", "") or "")
            raw_text = getattr(resp, "text", "") or ""
            summary = redact_sensitive_text(raw_text)[:500]
            entry: dict[str, Any] = {
                "tool": "skydive",
                "action": kind,
                "ok": ok,
                "needs_approval": needs,
                "approval_action_id": aid,
                "summary": summary,
            }
            saved = extract_screenshot_paths(raw_text)
            if saved:
                entry["saved_images"] = saved
            self.calls.append(entry)
        return resp


# ---------------------------------------------------------------------------
# 자유 작업 실행기
# ---------------------------------------------------------------------------

class RemoteTaskRunner:
    """자유 형식 작업 하나를 Brain(하이브리드) 또는 멀티스텝 AgentLoop로 처리한다."""

    def __init__(
        self,
        brain: Any,
        *,
        progress: Any = None,
        max_prompt_chars: int = DEFAULT_MAX_PROMPT_CHARS,
        agent_loop_cfg: Any = None,
        agent_loop: Any | None = None,
        skydive_client: Any | None = None,
        skydive_bridge: Any | None = None,
        approvals: Any | None = None,
        base_dir: str | Path | None = None,
        screenshot_dir: str | Path | None = None,
    ) -> None:
        from aki_agent.agent_loop import AgentLoopConfig

        self.brain = brain
        self.progress = progress
        try:
            self.max_prompt_chars = max(100, int(max_prompt_chars or DEFAULT_MAX_PROMPT_CHARS))
        except (TypeError, ValueError):
            self.max_prompt_chars = DEFAULT_MAX_PROMPT_CHARS
        if isinstance(agent_loop_cfg, AgentLoopConfig):
            self.agent_loop_cfg = agent_loop_cfg
        else:
            self.agent_loop_cfg = AgentLoopConfig.from_dict(
                agent_loop_cfg if isinstance(agent_loop_cfg, dict) else None
            )
        self._agent_loop = agent_loop
        self._base_dir = Path(base_dir).resolve() if base_dir else None
        self._screenshot_dir = screenshot_dir
        self._approvals = approvals

        self.skydive_recorder: SkydiveCallRecorder | None = None
        handler = getattr(brain, "_skydive_handler", None)
        if callable(handler) and not isinstance(handler, SkydiveCallRecorder):
            self.skydive_recorder = SkydiveCallRecorder(handler)
            try:
                brain._skydive_handler = self.skydive_recorder
            except Exception:
                self.skydive_recorder = None
        elif isinstance(handler, SkydiveCallRecorder):
            self.skydive_recorder = handler

        self._skydive_bridge = skydive_bridge or _extract_skydive_bridge(handler)
        self._skydive_client = skydive_client or (
            getattr(self._skydive_bridge, "client", None) if self._skydive_bridge is not None else None
        )
        if self._approvals is None and self._skydive_bridge is not None:
            self._approvals = getattr(self._skydive_bridge, "_approvals", None)
        if self._base_dir is None and self._skydive_bridge is not None:
            self._base_dir = getattr(self._skydive_bridge, "base_dir", None)

    def _get_agent_loop(self) -> Any:
        if self._agent_loop is not None:
            return self._agent_loop
        from aki_agent.agent_loop import AgentLoop

        approvals = self._approvals
        if approvals is None and self._skydive_bridge is not None and hasattr(self._skydive_bridge, "_get_approvals"):
            try:
                approvals = self._skydive_bridge._get_approvals()
            except Exception:
                approvals = None
        return AgentLoop(
            self.brain,
            self._skydive_client,
            config=self.agent_loop_cfg,
            approvals=approvals,
            progress=self.progress,
            base_dir=self._base_dir,
            screenshot_dir=self._screenshot_dir,
        )

    @classmethod
    def from_config(
        cls,
        cfg: Any,
        *,
        progress: Any = None,
        http_post: Callable[..., Any] | None = None,
        now_provider: Callable[[], datetime] | None = None,
    ) -> "RemoteTaskRunner":
        """AgentConfig에서 Brain(+Skydive 브리지+AgentLoop)과 실행기를 만든다."""
        from aki_agent.approval import ApprovalQueue
        from aki_agent.brain import Brain, DailyCostTracker, LocalMemory

        brain_cfg = dict(getattr(cfg, "brain", {}) or {})
        memory = LocalMemory(
            memory_dir=cfg.memory_dir,
            max_history=int(brain_cfg.get("max_history_messages", 20)),
            auto_summarize_after=int(brain_cfg.get("auto_summarize_after", 16)),
        )
        fb_limit = float((brain_cfg.get("fallback_api") or {}).get("daily_cost_limit_usd", 0.5))
        cost_tracker = DailyCostTracker(cfg.api_usage_file, fb_limit)
        approvals = ApprovalQueue(cfg.pending_actions_file)
        skydive_handler = build_skydive_handler(
            cfg.raw,
            base_dir=cfg.base_dir,
            approvals=approvals,
            tracker=progress,
        )
        brain = Brain(
            brain_cfg,
            cfg.persona,
            memory,
            cost_tracker,
            http_post=http_post,
            now_provider=now_provider,
            skydive_handler=skydive_handler,
        )
        jobs_cfg = getattr(cfg, "remote_jobs", {}) or {}
        raw_cfg = getattr(cfg, "raw", {}) or {}
        sk_cfg = raw_cfg.get("skydive") if isinstance(raw_cfg, dict) else {}
        loop_cfg = raw_cfg.get("agent_loop") if isinstance(raw_cfg, dict) else None
        return cls(
            brain,
            progress=progress,
            max_prompt_chars=int(jobs_cfg.get("max_prompt_chars", DEFAULT_MAX_PROMPT_CHARS) or DEFAULT_MAX_PROMPT_CHARS),
            agent_loop_cfg=loop_cfg,
            approvals=approvals,
            base_dir=cfg.base_dir,
            screenshot_dir=(sk_cfg or {}).get("screenshot_dir") if isinstance(sk_cfg, dict) else None,
        )

    def _base_result(self, request_id: str, title: str, prompt: str, started: str) -> dict[str, Any]:
        return {
            "request_id": request_id,
            "status": "failed",
            "title": title,
            "prompt": redact_sensitive_text(prompt),
            "started_at": started,
            "finished_at": _utc_now(),
            "brain": "",
            "provider": "",
            "model": "",
            "used_fallback": False,
            "escalated": False,
            "routing_reason": "",
            "tool_calls": [],
            "needs_approval": False,
            "approval_action_id": "",
            "response": "",
            "stdout": "",
            "error_code": "",
            "error": "",
            "artifacts": [],
            "artifact_warnings": [],
        }

    def _fail(
        self,
        base: dict[str, Any],
        error_code: str,
        error: str,
    ) -> dict[str, Any]:
        base["status"] = "failed"
        base["error_code"] = str(error_code or "task_failed")
        base["error"] = redact_sensitive_text(error)
        base["finished_at"] = _utc_now()
        return base

    def run(self, task: dict[str, Any]) -> dict[str, Any]:
        """작업 dict(`request_id`, `prompt`, `title`, `source`, 선택 `mode`, `max_steps`)를 실행하고 결과 dict를 반환한다."""
        request_id = str(task.get("request_id") or "").strip()
        title = str(task.get("title") or "").strip()[:120]
        prompt = str(task.get("prompt") or "").strip()
        started = _utc_now()
        base = self._base_result(request_id, title, prompt, started)

        if not prompt:
            return self._fail(base, "empty_prompt", "작업 본문(prompt)이 비어 있습니다. 요청 내용을 적어 주세요.")
        if len(prompt) > self.max_prompt_chars:
            return self._fail(
                base,
                "prompt_too_long",
                f"작업 본문이 너무 깁니다({len(prompt)}자). 최대 {self.max_prompt_chars}자까지 처리할 수 있어요.",
            )

        # v1.0.0: 복합 PC 명령 또는 payload.mode="multi_step"은 AgentLoop로 라우팅 (단발 fast path 유지)
        use_loop, loop_reason = should_use_multi_step(
            prompt,
            task,
            enabled=self.agent_loop_cfg.enabled,
        )
        if use_loop and (
            loop_reason.startswith("explicit_mode:")
            or self._agent_loop is not None
            or self._skydive_client is not None
        ):
            loop = self._get_agent_loop()
            loop_res = loop.run(
                prompt,
                request_id=request_id,
                title=title,
                max_steps=task.get("max_steps"),
                results_dir=task.get("results_dir"),
                screenshot_dir=task.get("screenshot_dir"),
            )
            if isinstance(loop_res, dict) and not loop_res.get("routing_reason"):
                loop_res["routing_reason"] = loop_reason
            return loop_res

        if self.skydive_recorder is not None:
            self.skydive_recorder.clear()

        try:
            reply = self.brain.chat(prompt)
        except Exception as exc:
            code = "brain_error"
            msg = str(exc) or "두뇌 호출에 실패했습니다."
            brain_cfg = getattr(self.brain, "cfg", {}) or {}
            model = str(brain_cfg.get("ollama_model", "")) if isinstance(brain_cfg, dict) else ""
            base["brain"] = "ollama"
            base["provider"] = "ollama"
            base["model"] = model
            base["routing_reason"] = "brain_error"
            return self._fail(base, code, msg)

        provider = str(getattr(reply, "provider", "") or "")
        model = str(getattr(reply, "model", "") or "")
        text = redact_sensitive_text(getattr(reply, "text", "") or "")
        used_fallback = bool(getattr(reply, "used_fallback", False))
        escalated = bool(getattr(reply, "escalated", False))
        routing_reason = str(getattr(reply, "routing_reason", "") or "")

        # 처리 주체 라벨: brief가 요구하는 ollama / gemini_fallback 표기로 매핑
        if provider == "fallback_api":
            brain_label = "gemini_fallback"
        elif provider:
            brain_label = provider
        else:
            brain_label = "unknown"

        tool_calls: list[dict[str, Any]] = []
        if self.skydive_recorder is not None:
            tool_calls = list(self.skydive_recorder.calls)
        if provider == "skydive" and not tool_calls:
            tool_calls = [{"tool": "skydive", "action": model or "pc", "ok": True, "needs_approval": False}]

        needs_approval = any(bool(call.get("needs_approval")) for call in tool_calls)
        approval_action_id = ""
        for call in tool_calls:
            if call.get("approval_action_id"):
                approval_action_id = str(call.get("approval_action_id"))
                break
        failed_call = next((call for call in tool_calls if call.get("ok") is False), None)

        base.update(
            {
                "brain": brain_label,
                "provider": provider,
                "model": model,
                "used_fallback": used_fallback,
                "escalated": escalated,
                "routing_reason": routing_reason,
                "tool_calls": tool_calls,
                "needs_approval": needs_approval,
                "approval_action_id": approval_action_id,
                "response": text,
                "stdout": text,
                "finished_at": _utc_now(),
            }
        )

        if provider == "error_notice":
            return self._fail(base, "brain_error", text or "두뇌 호출에 실패했습니다.")
        if failed_call is not None:
            err = str(failed_call.get("summary") or text or "PC 작업에 실패했습니다.")
            base["status"] = "failed"
            base["error_code"] = "skydive_failed"
            base["error"] = redact_sensitive_text(err)
            return base

        base["status"] = "ok"
        base["error_code"] = ""
        base["error"] = ""
        return base


def render_result_markdown(doc: dict[str, Any]) -> str:
    """결과 JSON 문서를 사람이 읽는 Markdown으로 렌더링한다."""
    status = str(doc.get("status") or "failed")
    if status == "ok":
        status_label = "ok (성공)"
    elif status == "needs_approval":
        status_label = "needs_approval (승인 필요 — 안전 중단)"
    elif status == "tailscale_missing":
        status_label = "tailscale_missing (Tailscale 미감지 — 127.0.0.1로만 열림)"
    else:
        status_label = "failed (실패)"
    lines: list[str] = [
        f"# 아키 원격 작업 결과 — {doc.get('request_id', '')}",
        "",
        f"- **상태**: {status_label}",
        f"- **작업 제목**: {doc.get('title') or '(제목 없음)'}",
        f"- **시작**: {doc.get('started_at', '')}",
        f"- **종료**: {doc.get('finished_at', '')}",
        f"- **처리 뇌**: {doc.get('brain') or '(없음)'}"
        + (f" (provider={doc.get('provider')}, model={doc.get('model')})" if doc.get("provider") else ""),
        f"- **API 폴백 여부**: used_fallback={bool(doc.get('used_fallback'))}, escalated={bool(doc.get('escalated'))}",
    ]
    if doc.get("mode") == "multi_step" or doc.get("trace"):
        steps_exec = doc.get("steps_executed", len(doc.get("trace") or []))
        max_steps = doc.get("max_steps", "")
        stop_reason = doc.get("stop_reason", "")
        lines.append(
            f"- **실행 모드**: {doc.get('mode') or 'multi_step'} "
            f"(실행 단계: {steps_exec}/{max_steps or steps_exec}"
            + (f", 종료 사유: {stop_reason}" if stop_reason else "")
            + ")"
        )
    if doc.get("routing_reason"):
        lines.append(f"- **라우팅 사유**: {doc.get('routing_reason')}")
    if doc.get("needs_approval"):
        lines.append(f"- **승인 필요**: 예 (승인 ID: {doc.get('approval_action_id') or '(없음)'})")
    # v1.1.0: ComfyUI 이미지 생성(comfy.generate) 결과 표시
    if doc.get("action") == "comfy.generate" or doc.get("prompt_id"):
        if doc.get("prompt_id"):
            lines.append(f"- **ComfyUI Prompt ID**: `{doc.get('prompt_id')}`")
        if doc.get("elapsed_sec") is not None:
            try:
                lines.append(f"- **소요 시간**: {float(doc.get('elapsed_sec')):.2f}초")
            except (TypeError, ValueError):
                pass
        if doc.get("template"):
            lines.append(f"- **워크플로 템플릿**: `{doc.get('template')}`")
        applied = doc.get("applied_params") if isinstance(doc.get("applied_params"), dict) else {}
        if applied:
            parts: list[str] = []
            if "seed" in applied:
                parts.append(f"seed={applied['seed']}")
            if "width" in applied or "height" in applied:
                parts.append(f"size={applied.get('width', '?')}×{applied.get('height', '?')}")
            if "steps" in applied:
                parts.append(f"steps={applied['steps']}")
            if "filename_prefix" in applied:
                parts.append(f"prefix={applied['filename_prefix']}")
            if parts:
                lines.append(f"- **적용 파라미터**: {', '.join(parts)}")
    # v1.15.2: 폰 리모컨 1회용 페어링 카드(remote.pair_card) 결과 표시 — 비비밀 값만, PIN은 이미지에서만
    if doc.get("action") == "remote.pair_card":
        if doc.get("tailscale_url"):
            lines.append(f"- **PC 주소**: `{doc.get('tailscale_url')}`")
        if doc.get("bind_host") or doc.get("port"):
            lines.append(f"- **바인딩 주소**: {doc.get('bind_host') or ''}:{doc.get('port') or ''}")
        if doc.get("expires_in_sec"):
            lines.append(
                f"- **유효 시간**: 약 {doc.get('expires_in_sec')}초 (5분 후 자동 닫힘 · 1회 사용 후 즉시 만료)"
            )
        if doc.get("screenshot_file"):
            lines.append(f"- **카드 캡처 파일**: `{doc.get('screenshot_file')}`")
        if doc.get("screenshot_file") or doc.get("expires_in_sec"):
            lines.append("- **1회용 PIN**: 보안상 텍스트로 기록하지 않았어요 — 캡처 이미지에서 확인하세요")
    # v1.15.3: 폰 리모컨 원격 켜기(remote.enable) 결과 표시 — 비밀 아닌 상태 필드만
    if doc.get("action") == "remote.enable":
        lines.append(
            f"- **리모컨 상태**: enabled={bool(doc.get('enabled'))}, "
            f"서버 실행 중={bool(doc.get('server_running'))}, 재기동={bool(doc.get('restarted'))}"
        )
        if doc.get("bind_host") or doc.get("port"):
            lines.append(f"- **바인딩 주소**: {doc.get('bind_host') or ''}:{doc.get('port') or ''}")
        if doc.get("tailscale_url"):
            lines.append(f"- **PC 주소**: `{doc.get('tailscale_url')}`")
        lines.append(
            "- **Tailscale 감지**: "
            + ("예 (100.64.0.0/10)" if doc.get("tailscale_detected") else "아니오 (127.0.0.1 안전 폴백)")
        )
    # v0.9.1: 원격 업데이트(agent.update) 결과 표시
    if "updated" in doc or "latest_version" in doc:
        lines.append(f"- **업데이트 적용**: updated={bool(doc.get('updated'))}, check_only={bool(doc.get('check_only'))}")
        if doc.get("current_version") or doc.get("latest_version"):
            lines.append(
                f"- **버전**: 현재 v{doc.get('current_version') or '(알 수 없음)'}"
                f" → 최신 v{doc.get('latest_version') or '(알 수 없음)'}"
            )
        if doc.get("target_version"):
            lines.append(f"- **업데이트 대상**: v{doc.get('target_version')}")
        if doc.get("sha256_verified"):
            lines.append("- **SHA-256 검증**: 통과")
        if doc.get("restarting"):
            lines.append("- **재시작 예약**: 예 (앱 종료 후 임시 업데이터가 교체·재실행)")
        handover = doc.get("handover") if isinstance(doc.get("handover"), dict) else {}
        if handover:
            lines.append(f"- **업데이터 핸드오버**: spawned={bool(handover.get('spawned'))}")
            if handover.get("error"):
                lines.append(f"  - 오류: {handover.get('error')}")
    # v1.17.0: 우체통 명령 실행(shell.run) 결과 표시
    if doc.get("action") == "shell.run":
        if doc.get("command"):
            lines.append(f"- **실행 명령**: `{doc.get('command')}`")
        if doc.get("cwd"):
            lines.append(f"- **작업 폴더**: `{doc.get('cwd')}`")
        if doc.get("timeout_sec") is not None:
            lines.append(f"- **제한 시간**: {doc.get('timeout_sec')}초")
        if doc.get("returncode") is not None:
            lines.append(f"- **종료 코드**: {doc.get('returncode')}")
        if doc.get("duration_ms") is not None:
            lines.append(f"- **소요 시간**: {doc.get('duration_ms')}ms")
        if doc.get("truncated"):
            lines.append("- **출력 잘림**: 예 (상한 초과분 생략)")
    if status not in ("ok", "needs_approval", "tailscale_missing"):
        lines.append(f"- **오류 코드**: {doc.get('error_code') or '(없음)'}")
        lines.append(f"- **오류**: {doc.get('error') or '(없음)'}")

    # v1.0.0: 멀티스텝 단계별 실행 로그(step 1..N)
    trace = doc.get("trace") or []
    if trace:
        lines.extend(["", "## 단계별 실행 로그", ""])
        for entry in trace:
            if not isinstance(entry, dict):
                lines.append(f"- {entry}")
                continue
            step_no = entry.get("step", "?")
            act = entry.get("action") or ""
            ok_val = entry.get("ok")
            dur = entry.get("duration_ms")
            started_step = entry.get("started_at") or ""
            flags = [f"ok={ok_val}"]
            if entry.get("needs_approval"):
                flags.append("needs_approval")
            if dur is not None:
                flags.append(f"{dur}ms")
            if started_step:
                flags.append(str(started_step))
            planner_p = entry.get("planner_provider") or ""
            planner_m = entry.get("planner_model") or ""
            planner_txt = f" | planner={planner_p}/{planner_m}" if planner_p else ""
            lines.append(f"- **step {step_no}** `{act}` ({', '.join(flags)}){planner_txt}")
            if entry.get("reason"):
                lines.append(f"  - 이유: {str(entry.get('reason')).replace(chr(10), ' ')[:300]}")
            if entry.get("verify") or entry.get("detail"):
                v_txt = str(entry.get("verify") or "").strip()
                d_txt = str(entry.get("detail") or "").replace("\n", " ").strip()[:240]
                if v_txt and d_txt and v_txt != d_txt:
                    lines.append(f"  - 검증: {v_txt} ({d_txt})")
                else:
                    lines.append(f"  - 검증: {v_txt or d_txt}")
            if entry.get("screenshot_path"):
                lines.append(f"  - 스크린샷: `{entry.get('screenshot_path')}`")

    lines.extend(["", "## 도구 호출 / 동작", ""])
    tool_calls = doc.get("tool_calls") or []
    if tool_calls:
        for call in tool_calls:
            if isinstance(call, dict):
                name = call.get("tool") or "tool"
                action = call.get("action") or ""
                extra = []
                if "ok" in call:
                    extra.append(f"ok={call.get('ok')}")
                if call.get("needs_approval"):
                    extra.append("승인 필요")
                if call.get("approval_action_id"):
                    extra.append(f"승인 ID={call.get('approval_action_id')}")
                extra_text = f" ({', '.join(extra)})" if extra else ""
                lines.append(f"- {name}: {action}{extra_text}")
                if call.get("summary"):
                    summary = str(call.get("summary")).replace("\n", " ")
                    lines.append(f"  - {summary[:300]}")
            else:
                lines.append(f"- {call}")
    else:
        lines.append("- (도구 호출 없음 — 두뇌 응답만 수행)")

    # v0.9.1: results/로 복사된 스크린샷 파일 링크
    artifacts = doc.get("artifacts") or []
    if artifacts:
        lines.extend(["", "## 캡처 파일", ""])
        for item in artifacts:
            if not isinstance(item, dict):
                lines.append(f"- {item}")
                continue
            name = str(item.get("name") or item.get("path") or "")
            if not name:
                continue
            kind = str(item.get("kind") or "file")
            try:
                size_text = f"{int(item.get('size_bytes') or 0):,} bytes"
            except (TypeError, ValueError):
                size_text = ""
            suffix = f"{kind}, {size_text}" if size_text else kind
            lines.append(f"- [{name}]({name}) ({suffix})")
    artifact_warnings = doc.get("artifact_warnings") or []
    if artifact_warnings:
        lines.extend(["", "## 캡처 복사 경고", ""])
        for warning in artifact_warnings:
            lines.append(f"- {warning}")

    lines.extend(["", "## 응답", "", str(doc.get("response") or doc.get("stdout") or doc.get("message") or "(응답 없음)"), ""])
    if doc.get("action") == "shell.run":
        if doc.get("stdout"):
            lines.extend(["", "## 표준 출력 (stdout)", "", "```text", str(doc.get("stdout")), "```", ""])
        if doc.get("stderr"):
            lines.extend(["", "## 표준 오류 (stderr)", "", "```text", str(doc.get("stderr")), "```", ""])
    if doc.get("prompt"):
        lines.extend(["## 요청 원문", "", "```text", str(doc.get("prompt")), "```", ""])
    return "\n".join(lines).rstrip() + "\n"

