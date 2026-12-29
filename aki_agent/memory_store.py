"""aki-agent v1.7.0 — 장기 기억 저장소 (로컬 SQLite · stdlib only).

무엇
- 사용자가 "기억해 줘"라고 한 **사실(fact)·선호(preference)·메모(note)** 를 로컬 SQLite 한 파일
  (`data/aki_memory.db` 기본)에 저장·검색·목록·삭제한다(`remember`, `search`, `list_recent`, `forget`).
- 한국어/영어 키워드 검색: `LIKE` 후보 조회 + 토큰 점수(구문 일치·내용 가중·태그 가중) 정렬.
  임베딩·torch·외부 패키지는 쓰지 않는다(표준 라이브러리 `sqlite3`만).
- **민감정보 보호(실패 폐쇄)**: 비밀번호·API 키·주민번호·카드번호·OTP·계좌번호 등 패턴이 감지되면
  저장을 거부한다(`SensitiveMemoryError`). 저장된 원문을 오류 메시지에 다시 싣지 않는다.
- `format_memory_context(query, limit=3)` 헬퍼: 질문과 관련된 기억을 짧게(기본 최대 400자·최대 3개) 골라
  `Brain` 시스템 프롬프트에 주입할 문맥 문자열로 만든다. 관련 기억이 없으면 빈 문자열.
- 중복 저장은 같은 정규화 내용을 새 행으로 쌓지 않고 `updated_at`만 갱신한다.
- `max_entries`(기본 500) 상한을 넘으면 가장 오래 갱신되지 않은 기억부터 정리한다.
"""

from __future__ import annotations

import logging
import re
import sqlite3
import threading
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from aki_agent.brain import SENSITIVE_PATTERNS

logger = logging.getLogger("aki_agent.memory_store")

DEFAULT_MEMORY_DB_RELATIVE = "data/aki_memory.db"
DEFAULT_MAX_ENTRIES = 500
DEFAULT_MAX_CONTENT_CHARS = 500
DEFAULT_CONTEXT_LIMIT = 3
DEFAULT_CONTEXT_MAX_CHARS = 400
HARD_MAX_CONTENT_CHARS = 2000
HARD_MAX_ENTRIES = 5000

VALID_KINDS: tuple[str, ...] = ("fact", "preference", "note")
KIND_LABELS_KO: dict[str, str] = {"fact": "사실", "preference": "선호", "note": "메모"}
_KIND_ALIASES: dict[str, str] = {
    "fact": "fact",
    "사실": "fact",
    "preference": "preference",
    "선호": "preference",
    "note": "note",
    "memo": "note",
    "메모": "note",
    "기억": "note",
}

# brain.SENSITIVE_PATTERNS(비밀번호·API 키·주민번호·카드번호·토큰 등)에 더해 기억 저장에서 추가로 막는 패턴.
_EXTRA_SENSITIVE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "otp_code",
        re.compile(
            r"(?:otp|one[- ]?time|인증\s*(?:번호|코드)|보안\s*코드|verification\s*code)\D{0,6}\d{4,8}",
            re.IGNORECASE,
        ),
    ),
    (
        "card_number_labeled",
        re.compile(r"(?:카드\s*번호|card\s*(?:number|no\.?))\D{0,6}(?:\d[-\s]?){12,19}", re.IGNORECASE),
    ),
    (
        "rrn_labeled",
        re.compile(r"(?:주민\s*(?:등록)?번호)\D{0,6}\d{6}\s?[- ]?\s?\d{7}", re.IGNORECASE),
    ),
    (
        "bank_account",
        re.compile(r"(?:계좌\s*번호|account\s*(?:number|no\.?))\D{0,4}\d[\d\s-]{6,}", re.IGNORECASE),
    ),
)

MIN_MEMORY_SCORE = 1.5
_MAX_SEARCH_LIMIT = 20
_MAX_CANDIDATES = 300

_TOKEN_RE = re.compile(r"[0-9a-z가-힣]+")
_WS_RE = re.compile(r"\s+")
_KO_SUFFIXES: tuple[str, ...] = (
    "에서는",
    "에서",
    "으로는",
    "으로",
    "까지",
    "부터",
    "에게",
    "한테",
    "이랑",
    "랑",
    "와",
    "과",
    "은",
    "는",
    "이",
    "가",
    "을",
    "를",
    "의",
    "에",
    "도",
    "만",
    "야",
    "아",
)


class MemoryStoreError(ValueError):
    """기억 저장소 입력·조회 오류."""


class SensitiveMemoryError(MemoryStoreError):
    """민감정보 패턴이 감지되어 저장을 거부했을 때."""


def detect_sensitive_memory(text: str) -> str:
    """민감정보로 보이는 텍스트면 걸린 규칙 이름을, 아니면 빈 문자열을 돌려준다."""
    value = str(text or "")
    if not value:
        return ""
    for name, pattern in SENSITIVE_PATTERNS:
        if pattern.search(value):
            return name
    for name, pattern in _EXTRA_SENSITIVE_PATTERNS:
        if pattern.search(value):
            return name
    return ""


def normalize_kind(raw: Any, default: str = "note") -> str:
    key = str(raw or "").strip().lower()
    if not key:
        return default
    if key not in _KIND_ALIASES:
        raise MemoryStoreError(
            f"올바르지 않은 기억 종류입니다: {raw!r} (허용: fact, preference, note)"
        )
    return _KIND_ALIASES[key]


def _normalize_content(content: Any) -> str:
    """표시용 내용: 앞뒤 공백 제거 + 연속 공백을 한 칸으로."""
    return _WS_RE.sub(" ", str(content or "").strip())


def _norm_key(content: str) -> str:
    """중복 판정용 정규화 키: 소문자 + 연속 공백 한 칸."""
    return _WS_RE.sub(" ", content.casefold()).strip()


def _normalize_tags(tags: Any) -> tuple[str, ...]:
    if tags is None:
        return ()
    if isinstance(tags, str):
        raw_items: Iterable[Any] = re.split(r"[,\n]", tags)
    elif isinstance(tags, (list, tuple, set)):
        raw_items = tags
    else:
        raw_items = [tags]
    out: list[str] = []
    for raw in raw_items:
        tag = _WS_RE.sub(" ", str(raw or "").strip()).casefold()[:32]
        if tag and tag not in out:
            out.append(tag)
        if len(out) >= 8:
            break
    return tuple(out)


def _tokenize(text: str) -> list[str]:
    """검색 토큰: 단어 + 한국어 조사가 붙은 경우 조사를 뗀 어간을 함께 만든다."""
    base = [t for t in _TOKEN_RE.findall(str(text or "").casefold()) if t]
    out: list[str] = []
    seen: set[str] = set()
    for token in base:
        candidates = [token]
        for suffix in _KO_SUFFIXES:
            if len(token) > len(suffix) + 1 and token.endswith(suffix):
                candidates.append(token[: -len(suffix)])
                break
        for cand in candidates:
            if cand and cand not in seen:
                seen.add(cand)
                out.append(cand)
        if len(out) >= 24:
            break
    return out


def _like_escape(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@dataclass(slots=True)
class MemoryEntry:
    """저장된 기억 한 건."""

    id: int
    kind: str
    content: str
    tags: tuple[str, ...] = ()
    source: str = ""
    created_at: str = ""
    updated_at: str = ""
    score: float = 0.0
    # remember() 결과에서만 의미 있는 임시 표시
    deduplicated: bool = False
    pruned: int = 0

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.id,
            "kind": self.kind,
            "kind_label": KIND_LABELS_KO.get(self.kind, "메모"),
            "content": self.content,
            "tags": list(self.tags),
            "source": self.source,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }
        if self.score:
            out["score"] = round(float(self.score), 3)
        if self.deduplicated:
            out["deduplicated"] = True
        if self.pruned:
            out["pruned"] = int(self.pruned)
        return out


def _row_to_entry(row: sqlite3.Row, *, score: float = 0.0) -> MemoryEntry:
    tags_raw = str(row["tags"] or "")
    tags = tuple(t for t in tags_raw.split(",") if t)
    return MemoryEntry(
        id=int(row["id"]),
        kind=str(row["kind"] or "note"),
        content=str(row["content"] or ""),
        tags=tags,
        source=str(row["source"] or ""),
        created_at=str(row["created_at"] or ""),
        updated_at=str(row["updated_at"] or ""),
        score=float(score),
    )


class MemoryStore:
    """로컬 SQLite 기반 장기 기억 저장소(사실·선호·메모)."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        max_entries: int = DEFAULT_MAX_ENTRIES,
        max_content_chars: int = DEFAULT_MAX_CONTENT_CHARS,
        min_score: float = MIN_MEMORY_SCORE,
        now_provider: Callable[[], datetime] | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.max_entries = max(1, min(HARD_MAX_ENTRIES, int(max_entries)))
        except (TypeError, ValueError):
            self.max_entries = DEFAULT_MAX_ENTRIES
        try:
            self.max_content_chars = max(20, min(HARD_MAX_CONTENT_CHARS, int(max_content_chars)))
        except (TypeError, ValueError):
            self.max_content_chars = DEFAULT_MAX_CONTENT_CHARS
        try:
            self.min_score = float(min_score)
        except (TypeError, ValueError):
            self.min_score = MIN_MEMORY_SCORE
        self._now_provider = now_provider
        self._lock = threading.RLock()
        self._init_db()

    # ------------------------------------------------------------------ 내부
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    def _init_db(self) -> None:
        with self._lock, closing(self._connect()) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    kind TEXT NOT NULL DEFAULT 'note',
                    content TEXT NOT NULL,
                    norm_content TEXT NOT NULL UNIQUE,
                    tags TEXT NOT NULL DEFAULT '',
                    search_blob TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    use_count INTEGER NOT NULL DEFAULT 0,
                    last_used_at TEXT NOT NULL DEFAULT ''
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_memories_updated ON memories(updated_at DESC, id DESC)"
            )
            conn.commit()

    def _now_iso(self, now: datetime | None = None) -> str:
        dt = now
        if dt is None:
            dt = self._now_provider() if self._now_provider is not None else datetime.now(timezone.utc)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat(timespec="seconds")

    # ------------------------------------------------------------------ 쓰기
    def remember(
        self,
        content: Any,
        *,
        kind: Any = "note",
        tags: Any = None,
        source: str = "",
        now: datetime | None = None,
    ) -> MemoryEntry:
        """기억 한 건을 저장한다. 민감정보 패턴이면 `SensitiveMemoryError`로 거부한다."""
        clean = _normalize_content(content)
        if not clean:
            raise MemoryStoreError("기억할 내용이 비어 있어요.")
        if len(clean) > self.max_content_chars:
            raise MemoryStoreError(
                f"기억할 내용이 너무 길어요({len(clean)}자). {self.max_content_chars}자 이하로 짧게 말해 주세요."
            )
        rule = detect_sensitive_memory(clean)
        if rule:
            raise SensitiveMemoryError(
                f"비밀번호·API 키·주민번호·카드번호·OTP 같은 민감정보로 보여서 기억에 저장하지 않았어요(규칙: {rule})."
            )
        kind_norm = normalize_kind(kind)
        clean_tags = _normalize_tags(tags)
        tags_text = ",".join(clean_tags)
        norm = _norm_key(clean)
        search_blob = f"{norm} {tags_text}".strip()
        ts = self._now_iso(now)
        source_clean = str(source or "").strip()[:40]

        with self._lock, closing(self._connect()) as conn:
            existing = conn.execute(
                "SELECT * FROM memories WHERE norm_content = ?", (norm,)
            ).fetchone()
            if existing is not None:
                merged_tags = list(t for t in str(existing["tags"] or "").split(",") if t)
                for tag in clean_tags:
                    if tag not in merged_tags:
                        merged_tags.append(tag)
                merged_tags_text = ",".join(merged_tags[:8])
                merged_blob = f"{norm} {merged_tags_text}".strip()
                conn.execute(
                    "UPDATE memories SET kind = ?, tags = ?, search_blob = ?, updated_at = ?, source = ? WHERE id = ?",
                    (kind_norm, merged_tags_text, merged_blob, ts, source_clean or str(existing["source"] or ""), int(existing["id"])),
                )
                conn.commit()
                row = conn.execute("SELECT * FROM memories WHERE id = ?", (int(existing["id"]),)).fetchone()
                entry = _row_to_entry(row)
                entry.deduplicated = True
                return entry

            cur = conn.execute(
                """
                INSERT INTO memories (kind, content, norm_content, tags, search_blob, source, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (kind_norm, clean, norm, tags_text, search_blob, source_clean, ts, ts),
            )
            new_id = int(cur.lastrowid)
            pruned = 0
            total = int(conn.execute("SELECT COUNT(*) AS c FROM memories").fetchone()["c"])
            if total > self.max_entries:
                pruned = total - self.max_entries
                conn.execute(
                    """
                    DELETE FROM memories WHERE id IN (
                        SELECT id FROM memories WHERE id != ? ORDER BY updated_at ASC, id ASC LIMIT ?
                    )
                    """,
                    (new_id, pruned),
                )
            conn.commit()
            row = conn.execute("SELECT * FROM memories WHERE id = ?", (new_id,)).fetchone()
        entry = _row_to_entry(row)
        entry.pruned = pruned
        return entry

    def forget(self, memory_id: Any = None, *, query: str = "") -> dict[str, Any]:
        """기억 한 건을 삭제한다. `memory_id` 우선, 없으면 `query` 최고 점수 1건."""
        deleted_entry: MemoryEntry | None = None
        with self._lock, closing(self._connect()) as conn:
            if memory_id is not None and str(memory_id).strip() != "":
                if isinstance(memory_id, bool):
                    raise MemoryStoreError("기억 id가 올바르지 않아요.")
                try:
                    mid = int(memory_id)
                except (TypeError, ValueError) as exc:
                    raise MemoryStoreError(f"기억 id가 올바르지 않아요: {memory_id!r}") from exc
                row = conn.execute("SELECT * FROM memories WHERE id = ?", (mid,)).fetchone()
                if row is None:
                    return {"deleted": False, "entry": None}
                conn.execute("DELETE FROM memories WHERE id = ?", (mid,))
                conn.commit()
                deleted_entry = _row_to_entry(row)
                return {"deleted": True, "entry": deleted_entry.to_dict()}

        q = str(query or "").strip()
        if not q:
            raise MemoryStoreError("삭제할 기억의 id 또는 검색어(query)가 필요해요.")
        hits = self.search(q, limit=1)
        if not hits:
            return {"deleted": False, "entry": None}
        target = hits[0]
        with self._lock, closing(self._connect()) as conn:
            cur = conn.execute("DELETE FROM memories WHERE id = ?", (target.id,))
            conn.commit()
        if cur.rowcount <= 0:
            return {"deleted": False, "entry": None}
        return {"deleted": True, "entry": target.to_dict()}

    # ------------------------------------------------------------------ 읽기
    def get(self, memory_id: int) -> MemoryEntry | None:
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM memories WHERE id = ?", (int(memory_id),)).fetchone()
        return _row_to_entry(row) if row is not None else None

    def count(self, *, kind: str | None = None) -> int:
        with self._lock, closing(self._connect()) as conn:
            if kind:
                k = normalize_kind(kind)
                row = conn.execute("SELECT COUNT(*) AS c FROM memories WHERE kind = ?", (k,)).fetchone()
            else:
                row = conn.execute("SELECT COUNT(*) AS c FROM memories").fetchone()
        return int(row["c"])

    def list_recent(self, limit: int = 10, *, kind: str | None = None) -> list[MemoryEntry]:
        try:
            lim = max(1, min(_MAX_SEARCH_LIMIT * 2, int(limit)))
        except (TypeError, ValueError):
            lim = 10
        params: list[Any] = []
        where = ""
        if kind:
            where = "WHERE kind = ?"
            params.append(normalize_kind(kind))
        params.append(lim)
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(
                f"SELECT * FROM memories {where} ORDER BY updated_at DESC, id DESC LIMIT ?", params
            ).fetchall()
        return [_row_to_entry(r) for r in rows]

    def search(self, query: str, *, limit: int = 5, kind: str | None = None) -> list[MemoryEntry]:
        """한국어/영어 키워드 검색 — LIKE 후보 조회 뒤 토큰 점수로 정렬한다(임베딩 없음)."""
        q = _normalize_content(query)
        if not q:
            return []
        try:
            lim = max(1, min(_MAX_SEARCH_LIMIT, int(limit)))
        except (TypeError, ValueError):
            lim = 5
        terms = _tokenize(q)
        if not terms:
            return []
        q_norm = _norm_key(q)

        clauses: list[str] = []
        params: list[Any] = []
        for term in terms:
            clauses.append("search_blob LIKE ? ESCAPE '\\'")
            params.append(f"%{_like_escape(term)}%")
        where = "(" + " OR ".join(clauses) + ")"
        if kind:
            where += " AND kind = ?"
            params.append(normalize_kind(kind))
        params.append(_MAX_CANDIDATES)
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(
                f"SELECT * FROM memories WHERE {where} ORDER BY updated_at DESC, id DESC LIMIT ?", params
            ).fetchall()

        scored: list[MemoryEntry] = []
        for row in rows:
            entry = _row_to_entry(row)
            norm_content = _norm_key(entry.content)
            tags_text = " ".join(entry.tags)
            score = 0.0
            if norm_content == q_norm:
                score += 8.0
            elif q_norm and q_norm in norm_content:
                score += 4.0
            for term in terms:
                in_content = term in norm_content
                in_tags = term in tags_text
                if in_content:
                    score += 2.0
                elif in_tags:
                    score += 1.5
            if score <= 0:
                continue
            entry.score = round(score, 3)
            scored.append(entry)
        # 점수 내림차순 → 최신(updated_at 내림차순) → id 내림차순
        scored.sort(key=lambda e: (-e.score, _neg_str_key(e.updated_at), -e.id))
        return scored[:lim]

    def stats(self) -> dict[str, Any]:
        by_kind: dict[str, int] = {k: 0 for k in VALID_KINDS}
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute("SELECT kind, COUNT(*) AS c FROM memories GROUP BY kind").fetchall()
        total = 0
        for row in rows:
            key = str(row["kind"])
            by_kind[key] = int(row["c"])
            total += int(row["c"])
        return {
            "total": total,
            "by_kind": by_kind,
            "max_entries": self.max_entries,
            "db_path": str(self.db_path),
        }

    # ------------------------------------------------------------------ 문맥 주입
    def format_memory_context(
        self,
        query: str,
        limit: int = DEFAULT_CONTEXT_LIMIT,
        *,
        max_chars: int = DEFAULT_CONTEXT_MAX_CHARS,
    ) -> str:
        """질문과 관련된 기억을 Brain 시스템 프롬프트에 짧게 주입할 문맥 문자열로 만든다."""
        try:
            lim = max(1, min(5, int(limit)))
        except (TypeError, ValueError):
            lim = DEFAULT_CONTEXT_LIMIT
        try:
            cap = max(40, min(1200, int(max_chars)))
        except (TypeError, ValueError):
            cap = DEFAULT_CONTEXT_MAX_CHARS
        hits = [e for e in self.search(query, limit=lim) if e.score >= self.min_score]
        if not hits:
            return ""
        header = "[저장된 기억] 사용자가 이전에 기억해 달라고 한 참고 내용입니다:"
        if len(header) >= cap:
            return header[:cap]
        lines = [header]
        used = len(header)
        for entry in hits[:lim]:
            snippet = _normalize_content(entry.content)
            if len(snippet) > 120:
                snippet = snippet[:119] + "…"
            label = KIND_LABELS_KO.get(entry.kind, "메모")
            line = f"- ({label}) {snippet}"
            remaining = cap - used - 1  # 줄바꿈 1자 포함
            if remaining <= 0:
                break
            if len(line) > remaining:
                if remaining >= 8:
                    lines.append(line[: remaining - 1] + "…")
                    used = cap
                break
            lines.append(line)
            used += 1 + len(line)
        text = "\n".join(lines)
        return text[:cap]


def _neg_str_key(value: str) -> tuple[int, ...]:
    """문자열 내림차순 정렬용 키(같은 정렬에서 `-` 부호를 대신한다)."""
    return tuple(-ord(ch) for ch in value)


def format_memory_context(
    store: MemoryStore | None,
    query: str,
    limit: int = DEFAULT_CONTEXT_LIMIT,
    *,
    max_chars: int = DEFAULT_CONTEXT_MAX_CHARS,
) -> str:
    """모듈 수준 헬퍼 — `store`가 없으면 빈 문자열."""
    if store is None:
        return ""
    return store.format_memory_context(query, limit=limit, max_chars=max_chars)


def build_memory_store_from_config(
    raw_cfg: Mapping[str, Any] | None,
    *,
    base_dir: str | Path | None = None,
    now_provider: Callable[[], datetime] | None = None,
) -> MemoryStore | None:
    """`config.memory` 설정으로 MemoryStore를 만든다. `enabled=false`면 None."""
    raw = raw_cfg if isinstance(raw_cfg, Mapping) else {}
    mem_cfg = raw.get("memory") if isinstance(raw.get("memory"), Mapping) else {}
    if not bool(mem_cfg.get("enabled", True)):
        return None
    raw_db = str(mem_cfg.get("db_path", DEFAULT_MEMORY_DB_RELATIVE) or DEFAULT_MEMORY_DB_RELATIVE)
    db_path = Path(raw_db).expanduser()
    if not db_path.is_absolute() and base_dir is not None:
        db_path = Path(base_dir) / db_path
    return MemoryStore(
        db_path.resolve() if base_dir is not None or db_path.is_absolute() else db_path,
        max_entries=mem_cfg.get("max_entries", DEFAULT_MAX_ENTRIES),
        max_content_chars=mem_cfg.get("max_content_chars", DEFAULT_MAX_CONTENT_CHARS),
        now_provider=now_provider,
    )


__all__ = [
    "DEFAULT_CONTEXT_LIMIT",
    "DEFAULT_MEMORY_DB_RELATIVE",
    "KIND_LABELS_KO",
    "MemoryEntry",
    "MemoryStore",
    "MemoryStoreError",
    "SensitiveMemoryError",
    "VALID_KINDS",
    "build_memory_store_from_config",
    "detect_sensitive_memory",
    "format_memory_context",
    "normalize_kind",
]
