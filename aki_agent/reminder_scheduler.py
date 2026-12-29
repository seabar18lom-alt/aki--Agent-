"""aki-agent v1.7.0 — 리마인더 · 스케줄러 (로컬 SQLite + 백그라운드 데몬 폴러).

무엇
- **1회성(`once`) · 매일(`daily`) · 매주(`weekly`)** 리마인더를 로컬 SQLite(`data/aki_reminders.db` 기본)에
  저장·목록·취소·완료 처리한다(`add`, `list_pending`, `cancel`, `mark_fired`).
- **시간 파싱 보조**(`parse_reminder_when`, `parse_when`): ISO(`2026-12-31 09:00`), 한국어/영어 상대 표현
  (`10분 뒤`, `1시간 30분 뒤`, `in 10 minutes`), 절대 표현(`내일 09:00`, `모레 아침 7시`, `tomorrow 09:00`),
  반복(`매일 07:00`, `매주 월요일 09:00`, `daily at 07:00`)을 지원한다.
  **이미 지난 시각·모호한 표현·잘못된 시각은 `ReminderTimeError`로 명확히 거부**한다(추측하지 않음).
- **백그라운드 데몬 스레드 폴러**(기본 20초 주기, 시작/정지 안전, 정지 시 스레드 join 정리)가 도래한 알림을
  `on_reminder_due(reminder)` 콜백으로 발화한다. 콜백 예외가 나도 폴러는 죽지 않는다.
- 반복 리마인더(`daily`/`weekly`)는 발화 뒤 **발화 시각 이후의 다음 회차**로 예약을 옮긴다(PC가 꺼져 있던 동안
  놓친 회차를 몰아서 발화하지 않음). `once`는 발화 후 `done`으로 완료된다.
- `status_snapshot()`은 **대기 건수·다음 예정 시각만** 돌려준다(민감할 수 있는 리마인더 원문은 노출하지 않음) —
  원격 우체통 읽기 전용 `reminder.status`에 연결한다.
"""

from __future__ import annotations

import logging
import re
import sqlite3
import threading
import time
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime, time as dtime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

logger = logging.getLogger("aki_agent.reminder_scheduler")

DEFAULT_REMINDER_DB_RELATIVE = "data/aki_reminders.db"
DEFAULT_POLL_INTERVAL_SEC = 20.0
MIN_POLL_INTERVAL_SEC = 0.05
MAX_POLL_INTERVAL_SEC = 3600.0
DEFAULT_MAX_PENDING = 100
DEFAULT_MAX_TEXT_CHARS = 200

SCHEDULE_ONCE = "once"
SCHEDULE_DAILY = "daily"
SCHEDULE_WEEKLY = "weekly"
VALID_SCHEDULES: tuple[str, ...] = (SCHEDULE_ONCE, SCHEDULE_DAILY, SCHEDULE_WEEKLY)

STATUS_PENDING = "pending"
STATUS_DONE = "done"
STATUS_CANCELLED = "cancelled"

WEEKDAY_NAMES_KO = ("월요일", "화요일", "수요일", "목요일", "금요일", "토요일", "일요일")
_WEEKDAY_KO_TO_INT = {"월": 0, "화": 1, "수": 2, "목": 3, "금": 4, "토": 5, "일": 6}
_WEEKDAY_EN_TO_INT = {
    "monday": 0,
    "mon": 0,
    "tuesday": 1,
    "tue": 1,
    "tues": 1,
    "wednesday": 2,
    "wed": 2,
    "thursday": 3,
    "thu": 3,
    "thur": 3,
    "thurs": 3,
    "friday": 4,
    "fri": 4,
    "saturday": 5,
    "sat": 5,
    "sunday": 6,
    "sun": 6,
}

_KO_UNIT_SEC: dict[str, int] = {"초": 1, "분": 60, "시간": 3600, "일": 86400, "주": 604800}
_EN_UNIT_SEC: dict[str, int] = {
    "second": 1,
    "seconds": 1,
    "sec": 1,
    "secs": 1,
    "minute": 60,
    "minutes": 60,
    "min": 60,
    "mins": 60,
    "hour": 3600,
    "hours": 3600,
    "hr": 3600,
    "hrs": 3600,
    "day": 86400,
    "days": 86400,
    "week": 604800,
    "weeks": 604800,
}

_WS_RE = re.compile(r"\s+")
_ISO_RE = re.compile(
    r"(\d{4})[./-](\d{1,2})[./-](\d{1,2})"
    r"(?:[tT\s]+(\d{1,2}):(\d{2})(?::(\d{2}))?)?"
    r"\s*([zZ]|[+-]\d{2}:?\d{2})?"
)


class ReminderError(ValueError):
    """리마인더 입력·처리 오류."""


class ReminderTimeError(ReminderError):
    """시각 표현을 해석할 수 없거나 과거·모호한 시각일 때."""


@dataclass(slots=True)
class ParsedWhen:
    """`parse_reminder_when()` 결과."""

    schedule: str
    due_at: datetime
    time_of_day: str = ""
    weekday: int | None = None
    source_text: str = ""


@dataclass(slots=True)
class Reminder:
    """저장된 리마인더 한 건."""

    id: int
    text: str
    schedule: str
    due_at: float  # epoch seconds (UTC 기준 절대 시각)
    created_at: float
    status: str = STATUS_PENDING
    time_of_day: str = ""
    weekday: int | None = None
    fire_count: int = 0
    last_fired_at: float | None = None
    source: str = ""
    # check_due()가 콜백에 넘기는 이벤트에서만: 이번 발화 뒤 다음 예정 시각(반복) 또는 None(1회성)
    next_due_at: float | None = None

    def due_datetime(self, tz: timezone | None = None) -> datetime:
        if tz is not None:
            return datetime.fromtimestamp(self.due_at, tz)
        return datetime.fromtimestamp(self.due_at).astimezone()

    def to_dict(self) -> dict[str, Any]:
        local = self.due_datetime()
        out: dict[str, Any] = {
            "id": self.id,
            "text": self.text,
            "schedule": self.schedule,
            "status": self.status,
            "due_at": local.isoformat(timespec="seconds"),
            "due_at_ko": format_datetime_ko(local),
            "due_at_epoch": self.due_at,
            "time_of_day": self.time_of_day,
            "weekday": self.weekday,
            "fire_count": self.fire_count,
            "last_fired_at": self.last_fired_at,
            "source": self.source,
        }
        if self.next_due_at is not None:
            nxt = datetime.fromtimestamp(self.next_due_at).astimezone()
            out["next_due_at"] = nxt.isoformat(timespec="seconds")
            out["next_due_at_ko"] = format_datetime_ko(nxt)
        return out


def format_datetime_ko(dt: datetime) -> str:
    """`2026년 12월 30일(수요일) 09:00` 형태의 한국어 표시."""
    weekday = WEEKDAY_NAMES_KO[dt.weekday()]
    return f"{dt.year}년 {dt.month}월 {dt.day}일({weekday}) {dt.hour:02d}:{dt.minute:02d}"


def _aware(value: datetime | None) -> datetime:
    """naive datetime은 시스템 로컬 시간대로 간주해 aware로 만든다."""
    if value is None:
        return datetime.now().astimezone()
    if value.tzinfo is None:
        return value.astimezone()
    return value


def normalize_schedule(raw: Any, default: str = SCHEDULE_ONCE) -> str:
    key = str(raw or "").strip().lower()
    if not key:
        return default
    aliases = {
        "once": SCHEDULE_ONCE,
        "1회": SCHEDULE_ONCE,
        "한번": SCHEDULE_ONCE,
        "한 번": SCHEDULE_ONCE,
        "daily": SCHEDULE_DAILY,
        "매일": SCHEDULE_DAILY,
        "everyday": SCHEDULE_DAILY,
        "weekly": SCHEDULE_WEEKLY,
        "매주": SCHEDULE_WEEKLY,
    }
    if key not in aliases:
        raise ReminderError(f"올바르지 않은 반복 형식입니다: {raw!r} (허용: once, daily, weekly)")
    return aliases[key]


def _strip_words(text: str, words: tuple[str, ...]) -> str:
    out = text
    for w in words:
        out = out.replace(w, " ")
    return out


def _extract_time(text: str) -> tuple[int, int] | None:
    """텍스트에서 (시, 분)을 뽑는다. 못 찾으면 None, 잘못된 시각이면 ReminderTimeError."""
    s = text.casefold()
    if "정오" in s or re.search(r"\bnoon\b", s):
        return 12, 0
    if "자정" in s or re.search(r"\bmidnight\b", s):
        return 0, 0

    period: str | None = None
    if re.search(r"(오전|새벽|아침|\bam\b|a\.m\.|\bmorning\b|\bdawn\b)", s):
        period = "am"
    if re.search(r"(오후|저녁|밤|\bpm\b|p\.m\.|\bevening\b|\bnight\b)", s):
        period = "pm"

    hour: int | None = None
    minute: int | None = None

    m = re.search(r"(?<!\d)(\d{1,2})\s*:\s*(\d{2})(?!\d)", s)
    if m:
        hour, minute = int(m.group(1)), int(m.group(2))
    if hour is None:
        m = re.search(r"(?<!\d)(\d{1,2})\s*시\s*반", s)
        if m:
            hour, minute = int(m.group(1)), 30
    if hour is None:
        m = re.search(r"(?<!\d)(\d{1,2})\s*시(?:\s*(\d{1,2})\s*분)?", s)
        if m:
            hour = int(m.group(1))
            minute = int(m.group(2)) if m.group(2) else 0
    if hour is None:
        m = re.search(r"(?<!\d)(\d{1,2})\s*(am|pm|a\.m\.|p\.m\.)(?!\w)", s)
        if m:
            hour = int(m.group(1))
            minute = 0
            period = "am" if m.group(2).startswith("a") else "pm"
    if hour is None:
        return None
    if minute is None:
        minute = 0
    if not (0 <= minute <= 59):
        raise ReminderTimeError(f"분은 0~59 사이여야 해요: {minute}분")
    if period == "am":
        if hour < 0 or hour > 12:
            raise ReminderTimeError(f"오전 시각은 1~12시여야 해요: {hour}시")
        if hour == 12:
            hour = 0
    elif period == "pm":
        if hour < 0 or hour > 12:
            raise ReminderTimeError(f"오후 시각은 1~12시여야 해요: {hour}시")
        if hour < 12:
            hour += 12
    elif hour > 23:
        raise ReminderTimeError(f"시각은 0~23시 사이여야 해요: {hour}시")
    return hour, minute


def _extract_weekday(low: str) -> int | None:
    m = re.search(r"(?:매주|매\s*주|weekly|every\s+week)\s*(?:on\s+)?(월|화|수|목|금|토|일)\s*요일?", low)
    if m:
        return _WEEKDAY_KO_TO_INT[m.group(1)]
    m = re.search(r"(월|화|수|목|금|토|일)\s*요일", low)
    if m:
        return _WEEKDAY_KO_TO_INT[m.group(1)]
    m = re.search(
        r"\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday|mon|tues|tue|wed|thurs|thur|thu|fri|sat|sun)\b",
        low,
    )
    if m:
        return _WEEKDAY_EN_TO_INT.get(m.group(1))
    return None


def _next_daily(now: datetime, hour: int, minute: int) -> datetime:
    cand = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if cand <= now:
        cand = cand + timedelta(days=1)
    return cand


def _next_weekly(now: datetime, weekday: int, hour: int, minute: int) -> datetime:
    days_ahead = (int(weekday) - now.weekday()) % 7
    cand = (now + timedelta(days=days_ahead)).replace(hour=hour, minute=minute, second=0, microsecond=0)
    if cand <= now:
        cand = cand + timedelta(days=7)
    return cand


def _parse_relative(low: str) -> float | None:
    """'10분 뒤'·'in 10 minutes' 같은 상대 표현이면 초(float)를 돌려준다. 아니면 None."""
    marker = (
        bool(re.search(r"\d\s*(?:초|분|시간|일|주)\s*(?:뒤|후)", low))
        or ("later" in low)
        or ("from now" in low)
        or bool(re.search(r"\bin\s+\d", low))
    )
    if not marker:
        return None
    # 상대 표현일 때만 단위-숫자 쌍을 더한다('오후 9시 30분'의 '30분'을 오인하지 않는다).
    total = 0.0
    found = False
    for num, unit in re.findall(r"(\d+)\s*(초|분|시간|일|주)", low):
        total += int(num) * _KO_UNIT_SEC[unit]
        found = True
    for num, unit in re.findall(
        r"(\d+)\s*(seconds?|secs?|minutes?|mins?|hours?|hrs?|days?|weeks?)", low
    ):
        total += int(num) * _EN_UNIT_SEC[unit]
        found = True
    if not found:
        return None
    if total <= 0:
        raise ReminderTimeError("시간은 0보다 커야 해요.")
    return total


def _tz_from_iso(tz_text: str | None) -> timezone | None:
    if not tz_text:
        return None
    if tz_text.lower() == "z":
        return timezone.utc
    sign = 1 if tz_text[0] == "+" else -1
    digits = tz_text[1:].replace(":", "")
    hours = int(digits[:2])
    minutes = int(digits[2:4]) if len(digits) >= 4 else 0
    return timezone(sign * timedelta(hours=hours, minutes=minutes))


def parse_reminder_when(text: str, *, now: datetime | None = None) -> ParsedWhen:
    """리마인더 시각 표현을 해석한다. 과거·모호·잘못된 표현은 `ReminderTimeError`."""
    raw = _WS_RE.sub(" ", str(text or "").strip())
    if not raw:
        raise ReminderTimeError(
            "언제 알려 드릴지 시각을 말해 주세요. 예: '10분 뒤', '내일 09:00', '매일 07:00', '매주 월요일 09:00'"
        )
    now_dt = _aware(now)
    low = raw.casefold()

    # 1) 매주(weekly)
    if re.search(r"(매주|매\s*주|weekly|every\s+week)", low):
        weekday = _extract_weekday(low)
        if weekday is None:
            raise ReminderTimeError(
                "매주 리마인더는 요일을 말해 주세요. 예: '매주 월요일 09:00'"
            )
        hm = _extract_time(low)
        if hm is None:
            raise ReminderTimeError(
                "매주 리마인더는 시각을 함께 말해 주세요. 예: '매주 월요일 09:00'"
            )
        hour, minute = hm
        due = _next_weekly(now_dt, weekday, hour, minute)
        return ParsedWhen(SCHEDULE_WEEKLY, due, f"{hour:02d}:{minute:02d}", weekday, raw)

    # 2) 매일(daily)
    if re.search(r"(매일|매\s*일|every\s+day|everyday|daily)", low):
        hm = _extract_time(low)
        if hm is None:
            raise ReminderTimeError(
                "매일 리마인더는 시각을 함께 말해 주세요. 예: '매일 07:00'"
            )
        hour, minute = hm
        due = _next_daily(now_dt, hour, minute)
        return ParsedWhen(SCHEDULE_DAILY, due, f"{hour:02d}:{minute:02d}", None, raw)

    # 3) 상대 표현(10분 뒤, 1시간 30분 뒤, in 10 minutes …)
    rel = _parse_relative(low)
    if rel is not None:
        due = now_dt + timedelta(seconds=rel)
        return ParsedWhen(SCHEDULE_ONCE, due, "", None, raw)

    # 4) ISO/날짜+시각 (2026-12-31 09:00, 2026-12-31T09:00:00+09:00 …)
    m_iso = _ISO_RE.search(raw)
    if m_iso:
        y, mo, d = int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))
        if m_iso.group(4) is None:
            raise ReminderTimeError(
                "날짜만으로는 알림 시각을 정할 수 없어요. 날짜와 시각을 함께 말해 주세요. 예: '2026-12-31 09:00'"
            )
        h, mi = int(m_iso.group(4)), int(m_iso.group(5))
        sec = int(m_iso.group(6)) if m_iso.group(6) else 0
        tz = _tz_from_iso(m_iso.group(7))
        try:
            if tz is not None:
                due = datetime(y, mo, d, h, mi, sec, tzinfo=tz).astimezone(now_dt.tzinfo)
            else:
                due = datetime(y, mo, d, h, mi, sec, tzinfo=now_dt.tzinfo)
        except ValueError as exc:
            raise ReminderTimeError(f"올바르지 않은 날짜·시각이에요: {raw}") from exc
        if due <= now_dt:
            raise ReminderTimeError(
                f"이미 지난 시각이에요: {format_datetime_ko(due)} (지금 {format_datetime_ko(now_dt)})"
            )
        return ParsedWhen(SCHEDULE_ONCE, due, "", None, raw)

    # 5) 오늘/내일/모레 + 시각
    day_offset: int | None = None
    if re.search(r"(내일|tomorrow)", low):
        day_offset = 1
    elif re.search(r"(모레|day\s+after\s+tomorrow)", low):
        day_offset = 2
    elif re.search(r"(오늘|today)", low):
        day_offset = 0
    if day_offset is not None:
        hm = _extract_time(low)
        if hm is None:
            raise ReminderTimeError(
                "시각을 함께 말해 주세요. 예: '내일 09:00', '모레 아침 7시'"
            )
        hour, minute = hm
        base_date = (now_dt + timedelta(days=day_offset)).date()
        due = datetime.combine(base_date, dtime(hour=hour, minute=minute), tzinfo=now_dt.tzinfo)
        if due <= now_dt:
            raise ReminderTimeError(
                f"이미 지난 시각이에요: {format_datetime_ko(due)} (지금 {format_datetime_ko(now_dt)}). "
                "'내일 09:00'처럼 앞날 시각으로 말해 주세요."
            )
        return ParsedWhen(SCHEDULE_ONCE, due, "", None, raw)

    # 6) 날짜 없이 시각만(오늘 기준) — 이미 지났으면 명확히 거부
    hm = _extract_time(low)
    if hm is not None:
        hour, minute = hm
        due = now_dt.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if due <= now_dt:
            raise ReminderTimeError(
                f"이미 지난 시각이에요: 오늘 {hour:02d}:{minute:02d} (지금 {format_datetime_ko(now_dt)}). "
                "'내일 09:00'처럼 날짜를 함께 말해 주세요."
            )
        return ParsedWhen(SCHEDULE_ONCE, due, "", None, raw)

    raise ReminderTimeError(
        f"시각을 이해하지 못했어요: '{raw}'. '10분 뒤', '내일 09:00', '매일 07:00', "
        "'매주 월요일 09:00', '2026-12-31 09:00'처럼 말해 주세요."
    )


def parse_when(text: str, *, now: datetime | None = None) -> datetime:
    """`parse_reminder_when()`의 due_at(datetime)만 돌려주는 간단한 별칭."""
    return parse_reminder_when(text, now=now).due_at


def _row_to_reminder(row: sqlite3.Row) -> Reminder:
    weekday = row["weekday"]
    return Reminder(
        id=int(row["id"]),
        text=str(row["text"] or ""),
        schedule=str(row["schedule"] or SCHEDULE_ONCE),
        due_at=float(row["due_at"]),
        created_at=float(row["created_at"] or 0.0),
        status=str(row["status"] or STATUS_PENDING),
        time_of_day=str(row["time_of_day"] or ""),
        weekday=int(weekday) if weekday is not None else None,
        fire_count=int(row["fire_count"] or 0),
        last_fired_at=float(row["last_fired_at"]) if row["last_fired_at"] is not None else None,
        source=str(row["source"] or ""),
    )


class ReminderScheduler:
    """로컬 SQLite 리마인더 저장소 + 백그라운드 폴러."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        enabled: bool = True,
        poll_interval_sec: float = DEFAULT_POLL_INTERVAL_SEC,
        on_reminder_due: Callable[[Reminder], Any] | None = None,
        now_provider: Callable[[], Any] | None = None,
        max_pending: int = DEFAULT_MAX_PENDING,
        max_text_chars: int = DEFAULT_MAX_TEXT_CHARS,
    ) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.enabled = bool(enabled)
        try:
            interval = float(poll_interval_sec)
        except (TypeError, ValueError):
            interval = DEFAULT_POLL_INTERVAL_SEC
        self.poll_interval_sec = max(MIN_POLL_INTERVAL_SEC, min(MAX_POLL_INTERVAL_SEC, interval))
        try:
            self.max_pending = max(1, int(max_pending))
        except (TypeError, ValueError):
            self.max_pending = DEFAULT_MAX_PENDING
        try:
            self.max_text_chars = max(10, int(max_text_chars))
        except (TypeError, ValueError):
            self.max_text_chars = DEFAULT_MAX_TEXT_CHARS
        self.on_reminder_due = on_reminder_due
        self._now_provider = now_provider
        self._lock = threading.RLock()
        self._state_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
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
                CREATE TABLE IF NOT EXISTS reminders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    text TEXT NOT NULL,
                    schedule TEXT NOT NULL DEFAULT 'once',
                    due_at REAL NOT NULL,
                    time_of_day TEXT NOT NULL DEFAULT '',
                    weekday INTEGER,
                    status TEXT NOT NULL DEFAULT 'pending',
                    source TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    fire_count INTEGER NOT NULL DEFAULT 0,
                    last_fired_at REAL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_reminders_status_due ON reminders(status, due_at, id)"
            )
            conn.commit()

    def _current_dt(self) -> datetime:
        provider = self._now_provider
        if provider is None:
            return datetime.now().astimezone()
        try:
            val = provider()
        except Exception as exc:  # noqa: BLE001 - 시계 오류가 폴러를 죽이지 않게
            logger.warning("[리마인더] 시계 공급자 오류 → 시스템 시각 사용: %s", exc)
            return datetime.now().astimezone()
        if isinstance(val, datetime):
            return _aware(val)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return datetime.fromtimestamp(float(val)).astimezone()
        return datetime.now().astimezone()

    def _resolve_now(self, now: datetime | None) -> datetime:
        return self._current_dt() if now is None else _aware(now)

    # ------------------------------------------------------------------ 쓰기
    def add(
        self,
        text: Any,
        when: Any = None,
        *,
        schedule: Any = None,
        due_at: datetime | float | None = None,
        source: str = "",
        now: datetime | None = None,
    ) -> Reminder:
        """리마인더를 추가한다. `when`(자연어/ISO) 또는 `due_at`+`schedule`로 예약한다."""
        clean_text = _WS_RE.sub(" ", str(text or "").strip())
        if not clean_text:
            raise ReminderError("리마인더 내용이 비어 있어요. 무엇을 알려 드릴지 말해 주세요.")
        if len(clean_text) > self.max_text_chars:
            raise ReminderError(
                f"리마인더 내용이 너무 길어요({len(clean_text)}자). {self.max_text_chars}자 이하로 짧게 말해 주세요."
            )
        now_dt = self._resolve_now(now)

        if due_at is not None:
            if isinstance(due_at, datetime):
                due_dt = _aware(due_at)
                if due_at.tzinfo is None:
                    due_dt = due_at.replace(tzinfo=now_dt.tzinfo)
                else:
                    due_dt = due_at.astimezone(now_dt.tzinfo)
            elif isinstance(due_at, (int, float)) and not isinstance(due_at, bool):
                due_dt = datetime.fromtimestamp(float(due_at), tz=now_dt.tzinfo)
            else:
                raise ReminderTimeError(f"예약 시각이 올바르지 않아요: {due_at!r}")
            if due_dt <= now_dt:
                raise ReminderTimeError(
                    f"이미 지난 시각이에요: {format_datetime_ko(due_dt)} (지금 {format_datetime_ko(now_dt)})"
                )
            sched = normalize_schedule(schedule or SCHEDULE_ONCE)
            time_of_day = due_dt.strftime("%H:%M") if sched in (SCHEDULE_DAILY, SCHEDULE_WEEKLY) else ""
            weekday = due_dt.weekday() if sched == SCHEDULE_WEEKLY else None
        else:
            if when is None or not str(when).strip():
                raise ReminderTimeError(
                    "언제 알려 드릴지 시각을 말해 주세요. 예: '10분 뒤', '내일 09:00', '매일 07:00'"
                )
            parsed = parse_reminder_when(str(when), now=now_dt)
            sched = parsed.schedule
            if schedule is not None and str(schedule).strip():
                requested = normalize_schedule(schedule)
                if requested != sched:
                    raise ReminderError(
                        f"반복 형식({requested})과 시각 표현({sched})이 서로 맞지 않아요: '{when}'"
                    )
            due_dt = parsed.due_at
            time_of_day = parsed.time_of_day
            weekday = parsed.weekday

        created_ts = now_dt.timestamp()
        due_ts = due_dt.timestamp()
        source_clean = str(source or "").strip()[:40]
        with self._lock, closing(self._connect()) as conn:
            pending = int(
                conn.execute(
                    "SELECT COUNT(*) AS c FROM reminders WHERE status = ?", (STATUS_PENDING,)
                ).fetchone()["c"]
            )
            if pending >= self.max_pending:
                raise ReminderError(
                    f"대기 중인 리마인더가 너무 많아요(최대 {self.max_pending}개). "
                    "필요 없는 리마인더를 취소한 뒤 다시 예약해 주세요."
                )
            cur = conn.execute(
                """
                INSERT INTO reminders
                    (text, schedule, due_at, time_of_day, weekday, status, source, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    clean_text,
                    sched,
                    due_ts,
                    time_of_day,
                    weekday,
                    STATUS_PENDING,
                    source_clean,
                    created_ts,
                    created_ts,
                ),
            )
            rid = int(cur.lastrowid)
            conn.commit()
            row = conn.execute("SELECT * FROM reminders WHERE id = ?", (rid,)).fetchone()
        return _row_to_reminder(row)

    def cancel(self, reminder_id: Any, *, now: datetime | None = None) -> bool:
        """대기 중인 리마인더를 취소한다. 실제로 취소됐으면 True."""
        if isinstance(reminder_id, bool):
            raise ReminderError("리마인더 id가 올바르지 않아요.")
        try:
            rid = int(reminder_id)
        except (TypeError, ValueError) as exc:
            raise ReminderError(f"리마인더 id가 올바르지 않아요: {reminder_id!r}") from exc
        now_dt = self._resolve_now(now)
        with self._lock, closing(self._connect()) as conn:
            cur = conn.execute(
                "UPDATE reminders SET status = ?, updated_at = ? WHERE id = ? AND status = ?",
                (STATUS_CANCELLED, now_dt.timestamp(), rid, STATUS_PENDING),
            )
            conn.commit()
            return cur.rowcount > 0

    def mark_fired(self, reminder_id: Any, *, fired_at: datetime | None = None) -> Reminder | None:
        """리마인더를 완료 처리한다(1회성 → done, 반복 → 다음 회차로 이동)."""
        try:
            rid = int(reminder_id)
        except (TypeError, ValueError):
            return None
        fired_dt = self._resolve_now(fired_at)
        fired_ts = fired_dt.timestamp()
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM reminders WHERE id = ?", (rid,)).fetchone()
            if row is None:
                return None
            rem = _row_to_reminder(row)
            if rem.status != STATUS_PENDING:
                return rem
            new_count = rem.fire_count + 1
            if rem.schedule == SCHEDULE_ONCE:
                conn.execute(
                    """
                    UPDATE reminders
                    SET status = ?, fire_count = ?, last_fired_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (STATUS_DONE, new_count, fired_ts, fired_ts, rid),
                )
            else:
                hour, minute = _time_from_reminder(rem)
                if rem.schedule == SCHEDULE_WEEKLY:
                    weekday = rem.weekday if rem.weekday is not None else rem.due_datetime(fired_dt.tzinfo).weekday()
                    nxt = _next_weekly(fired_dt, weekday, hour, minute)
                else:
                    nxt = _next_daily(fired_dt, hour, minute)
                conn.execute(
                    """
                    UPDATE reminders
                    SET due_at = ?, fire_count = ?, last_fired_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (nxt.timestamp(), new_count, fired_ts, fired_ts, rid),
                )
            conn.commit()
            row2 = conn.execute("SELECT * FROM reminders WHERE id = ?", (rid,)).fetchone()
        return _row_to_reminder(row2)

    # ------------------------------------------------------------------ 읽기
    def get(self, reminder_id: Any) -> Reminder | None:
        try:
            rid = int(reminder_id)
        except (TypeError, ValueError):
            return None
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM reminders WHERE id = ?", (rid,)).fetchone()
        return _row_to_reminder(row) if row is not None else None

    def list_pending(self, limit: int = 20) -> list[Reminder]:
        """대기 중인 리마인더를 예정 시각 순으로 돌려준다."""
        try:
            lim = max(1, min(self.max_pending, int(limit)))
        except (TypeError, ValueError):
            lim = 20
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM reminders WHERE status = ? ORDER BY due_at ASC, id ASC LIMIT ?",
                (STATUS_PENDING, lim),
            ).fetchall()
        return [_row_to_reminder(r) for r in rows]

    def count_pending(self) -> int:
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS c FROM reminders WHERE status = ?", (STATUS_PENDING,)
            ).fetchone()
        return int(row["c"])

    def check_due(self, now: datetime | None = None) -> list[Reminder]:
        """도래한 리마인더를 발화(콜백)하고 이번에 발화한 이벤트 목록을 돌려준다."""
        now_dt = self._resolve_now(now)
        now_ts = now_dt.timestamp()
        fired: list[Reminder] = []
        # 조회→완료 처리→콜백을 한 잠금 안에서 처리해 동시 호출 시 중복 발화를 막는다(RLock).
        with self._lock:
            with closing(self._connect()) as conn:
                rows = conn.execute(
                    "SELECT * FROM reminders WHERE status = ? AND due_at <= ? ORDER BY due_at ASC, id ASC",
                    (STATUS_PENDING, now_ts),
                ).fetchall()
            for row in rows:
                rid = int(row["id"])
                scheduled_ts = float(row["due_at"])
                updated = self.mark_fired(rid, fired_at=now_dt)
                if updated is None:
                    continue
                event = replace(updated)
                event.due_at = scheduled_ts
                event.next_due_at = updated.due_at if updated.status == STATUS_PENDING else None
                fired.append(event)
                cb = self.on_reminder_due
                if cb is not None:
                    try:
                        cb(event)
                    except Exception as exc:  # noqa: BLE001 - 콜백 하나가 실패해도 폴러는 계속
                        logger.warning("[리마인더] 발화 콜백 오류(id=%s): %s", rid, exc)
        return fired

    poll_once = check_due

    # ------------------------------------------------------------------ 폴러 스레드
    @property
    def is_running(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive()

    def start(self) -> bool:
        """백그라운드 데몬 폴러를 시작한다. 이미 실행 중이거나 비활성이면 False."""
        if not self.enabled:
            return False
        with self._state_lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stop_event = threading.Event()
            self._thread = threading.Thread(
                target=self._run_loop, name="aki-reminder-scheduler", daemon=True
            )
            self._thread.start()
            return True

    def stop(self, timeout: float = 5.0) -> bool:
        """폴러 스레드를 정지하고 정리한다. 정상 종료면 True."""
        with self._state_lock:
            thread = self._thread
            stop_event = self._stop_event
            stop_event.set()
        if thread is None:
            return True
        thread.join(timeout=max(0.0, float(timeout)))
        alive = thread.is_alive()
        with self._state_lock:
            if not alive and self._thread is thread:
                self._thread = None
        return not alive

    def _run_loop(self) -> None:
        stop_event = self._stop_event
        while not stop_event.is_set():
            try:
                self.check_due()
            except Exception as exc:  # noqa: BLE001 - 일시 오류가 나도 다음 주기에 계속
                logger.warning("[리마인더] 폴링 오류(다음 주기에 계속): %s", exc)
            if stop_event.wait(self.poll_interval_sec):
                break

    # ------------------------------------------------------------------ 상태(원문 비노출)
    def status_snapshot(self) -> dict[str, Any]:
        """대기 건수·다음 예정 시각만 돌려준다 — 리마인더 원문(text)은 절대 넣지 않는다."""
        with self._lock, closing(self._connect()) as conn:
            count = int(
                conn.execute(
                    "SELECT COUNT(*) AS c FROM reminders WHERE status = ?", (STATUS_PENDING,)
                ).fetchone()["c"]
            )
            row = conn.execute(
                "SELECT due_at FROM reminders WHERE status = ? ORDER BY due_at ASC, id ASC LIMIT 1",
                (STATUS_PENDING,),
            ).fetchone()
        snap: dict[str, Any] = {
            "enabled": bool(self.enabled),
            "running": self.is_running,
            "pending_count": count,
            "next_due_at": "",
            "next_due_at_epoch": None,
            "next_due_ko": "",
        }
        if row is not None:
            due = datetime.fromtimestamp(float(row["due_at"])).astimezone()
            snap["next_due_at"] = due.isoformat(timespec="seconds")
            snap["next_due_at_epoch"] = float(row["due_at"])
            snap["next_due_ko"] = format_datetime_ko(due)
        return snap


def _time_from_reminder(rem: Reminder) -> tuple[int, int]:
    match = re.match(r"^(\d{1,2}):(\d{2})$", str(rem.time_of_day or "").strip())
    if match:
        return int(match.group(1)), int(match.group(2))
    local = rem.due_datetime()
    return local.hour, local.minute


def build_reminder_scheduler_from_config(
    raw_cfg: Mapping[str, Any] | None,
    *,
    base_dir: str | Path | None = None,
    on_reminder_due: Callable[[Reminder], Any] | None = None,
    now_provider: Callable[[], Any] | None = None,
) -> ReminderScheduler | None:
    """`config.reminders` 설정으로 ReminderScheduler를 만든다. `enabled=false`면 None."""
    raw = raw_cfg if isinstance(raw_cfg, Mapping) else {}
    rem_cfg = raw.get("reminders") if isinstance(raw.get("reminders"), Mapping) else {}
    if not bool(rem_cfg.get("enabled", True)):
        return None
    raw_db = str(rem_cfg.get("db_path", DEFAULT_REMINDER_DB_RELATIVE) or DEFAULT_REMINDER_DB_RELATIVE)
    db_path = Path(raw_db).expanduser()
    if not db_path.is_absolute() and base_dir is not None:
        db_path = Path(base_dir) / db_path
    if base_dir is not None or db_path.is_absolute():
        db_path = db_path.resolve()
    return ReminderScheduler(
        db_path,
        enabled=True,
        poll_interval_sec=rem_cfg.get("poll_interval_sec", DEFAULT_POLL_INTERVAL_SEC),
        on_reminder_due=on_reminder_due,
        now_provider=now_provider,
        max_pending=rem_cfg.get("max_pending", DEFAULT_MAX_PENDING),
    )


__all__ = [
    "DEFAULT_POLL_INTERVAL_SEC",
    "DEFAULT_REMINDER_DB_RELATIVE",
    "ParsedWhen",
    "Reminder",
    "ReminderError",
    "ReminderScheduler",
    "ReminderTimeError",
    "SCHEDULE_DAILY",
    "SCHEDULE_ONCE",
    "SCHEDULE_WEEKLY",
    "STATUS_CANCELLED",
    "STATUS_DONE",
    "STATUS_PENDING",
    "VALID_SCHEDULES",
    "build_reminder_scheduler_from_config",
    "format_datetime_ko",
    "normalize_schedule",
    "parse_reminder_when",
    "parse_when",
]
