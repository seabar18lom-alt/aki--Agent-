"""aki-agent v0.4.2 실행 시 자동 업데이트 end-to-end 모듈.

필수 안전장치:
- 기본값은 `updater.enabled: false` (URL 미설정 시 안전하게 건너뜀).
- `download_update_zip()`는 스트리밍 저장 + SHA-256 검증을 수행하며, 실패 시 임시 파일을 삭제한다.
- `perform_update()`는 일반 Python 실행 시 `apply_zip_update()`로 인플레이스 적용,
  Windows `.exe`(`getattr(sys, "frozen", False)`) 실행 시 스테이징 후 `updater.bat` 실행 및 종료 신호를 반환한다.
- 기존 사용자 데이터(`config/agent.json`, `memory/`, `outputs/`, `workspace/`, `client_secrets.json`, `token.json`)는 절대 덮어쓰지 않는다.
- 적용 전 기존 코드 파일을 `.backup_prev`로 백업하고, 실패 시 자동 롤백한다.
"""

from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import requests

DEFAULT_PRESERVE_PATHS = (
    "config/agent.json",
    "config/persona.aki.json",
    "memory",
    "outputs",
    "workspace",
    "inputs",
    "client_secrets.json",
    "token.json",
    "pending_actions.json",
    "upload_ledger.json",
    "api_usage.json",
    ".backup_prev",
    ".venv",
)

CREATE_NO_WINDOW = 0x08000000

# GitHub API는 User-Agent 헤더를 요구한다. (테스트에서 주입하는 http_get은 시그니처 호환을 위해 헤더 없이 호출)
UPDATER_USER_AGENT = "aki-agent-updater"
GITHUB_API_HEADERS = {
    "User-Agent": UPDATER_USER_AGENT,
    "Accept": "application/vnd.github+json",
}
_SHA256_IN_TEXT_RE = re.compile(r"sha256\s*[:=]\s*([0-9a-fA-F]{64})")


class UpdateError(RuntimeError):
    """업데이트 확인·다운로드·검증·적용 실패 예외."""


@dataclass(slots=True)
class UpdateInfo:
    current_version: str
    latest_version: str
    download_url: str
    sha256: str
    release_notes: str = ""
    has_update: bool = False


def parse_version(raw: str) -> tuple[int, ...]:
    nums: list[int] = []
    cleaned = str(raw or "0").strip().lstrip("vV")
    for part in cleaned.split("."):
        digits = "".join(ch for ch in part if ch.isdigit())
        nums.append(int(digits) if digits else 0)
    return tuple(nums) or (0,)


def is_newer_version(current: str, latest: str) -> bool:
    cur = list(parse_version(current))
    lat = list(parse_version(latest))
    length = max(len(cur), len(lat))
    cur.extend([0] * (length - len(cur)))
    lat.extend([0] * (length - len(lat)))
    return tuple(lat) > tuple(cur)


def compute_file_sha256(file_path: Path, chunk_size: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with Path(file_path).open("rb") as f:
        while chunk := f.read(chunk_size):
            h.update(chunk)
    return h.hexdigest().lower()


def verify_sha256(file_path: Path, expected_sha256: str) -> bool:
    expected = str(expected_sha256 or "").strip().lower()
    if not expected:
        raise UpdateError("업데이트 보안 검증 실패: manifest에 SHA-256 해시가 없습니다.")
    actual = compute_file_sha256(file_path)
    if actual != expected:
        raise UpdateError(f"업데이트 파일 SHA-256 불일치! (기대: {expected[:12]}..., 실제: {actual[:12]}...)")
    return True


def _is_preserved(rel_path: str, preserve_paths: tuple[str, ...]) -> bool:
    norm = rel_path.replace("\\", "/").lstrip("./")
    for p in preserve_paths:
        pn = p.replace("\\", "/").strip("/")
        if norm == pn or norm.startswith(pn + "/"):
            return True
    return False


def _parse_manifest(data: dict[str, Any], current_version: str) -> UpdateInfo:
    if "version" in data and "download_url" in data:
        latest = str(data.get("version", "")).strip()
        url = str(data.get("download_url", "")).strip()
        sha = str(data.get("sha256", "")).strip().lower()
        notes = str(data.get("notes", "") or data.get("release_notes", ""))
        return UpdateInfo(
            current_version=current_version,
            latest_version=latest,
            download_url=url,
            sha256=sha,
            release_notes=notes,
            has_update=is_newer_version(current_version, latest) if latest else False,
        )
    if "tag_name" in data:
        latest = str(data.get("tag_name", "")).strip()
        url = ""
        sha = str(data.get("sha256", "")).strip().lower()
        body = str(data.get("body", "") or "")
        for asset in data.get("assets") or []:
            name = str(asset.get("name", "")).lower()
            if name.endswith(".zip"):
                url = str(asset.get("browser_download_url", "")).strip()
                digest = str(asset.get("digest", "") or "").strip().lower()
                if digest.startswith("sha256:"):
                    sha = digest.split("sha256:", 1)[1].strip()
                break
        if not sha:
            # GitHub Releases API가 자산 digest를 생략하는 경우 릴리즈 본문의 `sha256: <HEX>` 표기를 사용한다.
            # 해시를 찾지 못하면 빈 값으로 남고, 다운로드 단계의 verify_sha256이 업데이트를 차단한다.
            m = _SHA256_IN_TEXT_RE.search(body)
            if m:
                sha = m.group(1).lower()
        return UpdateInfo(
            current_version=current_version,
            latest_version=latest,
            download_url=url,
            sha256=sha,
            release_notes=body,
            has_update=is_newer_version(current_version, latest) if latest else False,
        )
    raise UpdateError("알 수 없는 업데이트 manifest 형식입니다.")


def check_for_update(
    updater_cfg: dict[str, Any] | None,
    current_version: str,
    http_get: Callable[..., Any] | None = None,
) -> UpdateInfo | None:
    """업데이트가 켜져 있고 manifest_url이 설정되어 있을 때만 원격 버전을 확인한다."""
    cfg = dict(updater_cfg or {})
    if not bool(cfg.get("enabled", False)):
        return None
    manifest_url = str(cfg.get("manifest_url", "") or "").strip()
    if not manifest_url:
        return None
    timeout = float(cfg.get("timeout_sec", 10.0))
    if http_get is None:
        resp = requests.get(manifest_url, timeout=timeout, headers=dict(GITHUB_API_HEADERS))
    else:
        resp = http_get(manifest_url, timeout=timeout)
    resp.raise_for_status()
    data = resp.json()
    if not isinstance(data, dict):
        raise UpdateError("업데이트 응답이 JSON 객체가 아닙니다.")
    return _parse_manifest(data, current_version)


def download_update_zip(
    url: str,
    dest_dir: Path,
    expected_sha256: str,
    timeout_sec: float = 60.0,
    http_get: Callable[..., Any] | None = None,
) -> Path:
    """스트리밍으로 zip을 내려받아 SHA-256을 검증한다. 실패 시 임시 파일을 삭제한다."""
    clean_url = str(url or "").strip()
    if not clean_url:
        raise UpdateError("업데이트 다운로드 URL이 비어 있습니다.")
    dest_dir = Path(dest_dir).resolve()
    dest_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_dir / "update_download.zip.part"
    final_path = dest_dir / "update_download.zip"

    try:
        if http_get is None:
            resp = requests.get(
                clean_url,
                stream=True,
                timeout=timeout_sec,
                headers={"User-Agent": UPDATER_USER_AGENT},
            )
        else:
            resp = http_get(clean_url, stream=True, timeout=timeout_sec)
        resp.raise_for_status()
        with tmp_path.open("wb") as out:
            iter_fn = getattr(resp, "iter_content", None)
            if callable(iter_fn):
                for chunk in iter_fn(chunk_size=1024 * 256):
                    if chunk:
                        out.write(chunk)
            else:
                content = getattr(resp, "content", b"")
                if not content:
                    raise UpdateError("다운로드된 업데이트 파일이 비어 있습니다.")
                out.write(content)
        verify_sha256(tmp_path, expected_sha256)
        tmp_path.replace(final_path)
        return final_path
    except Exception:
        tmp_path.unlink(missing_ok=True)
        final_path.unlink(missing_ok=True)
        raise


def _strip_prefix_for_members(members: list[zipfile.ZipInfo]) -> str | None:
    top_prefixes = {
        Path(m.filename).parts[0]
        for m in members
        if m.filename and not m.is_dir() and len(Path(m.filename).parts) > 1
    }
    return next(iter(top_prefixes)) if len(top_prefixes) == 1 else None


def extract_zip_to_staging(
    zip_path: Path,
    staging_dir: Path,
    expected_sha256: str,
    preserve_paths: tuple[str, ...] = DEFAULT_PRESERVE_PATHS,
) -> Path:
    """검증된 zip을 임시 스테이징 폴더로 안전하게 풀어 놓는다(exe 교체용)."""
    verify_sha256(zip_path, expected_sha256)
    staging_dir = Path(staging_dir).resolve()
    if staging_dir.exists():
        shutil.rmtree(staging_dir)
    staging_dir.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(zip_path, "r") as zf:
        bad = zf.testzip()
        if bad is not None:
            raise UpdateError(f"손상된 업데이트 압축 파일 항목: {bad}")
        members = zf.infolist()
        strip_prefix = _strip_prefix_for_members(members)
        for info in members:
            if info.is_dir():
                continue
            parts = list(Path(info.filename).parts)
            if strip_prefix and parts and parts[0] == strip_prefix:
                parts = parts[1:]
            if not parts:
                continue
            rel_str = "/".join(parts)
            if ".." in parts or Path(rel_str).is_absolute():
                raise UpdateError(f"위험한 압축 경로 감지(차단): {info.filename}")
            if _is_preserved(rel_str, preserve_paths):
                continue
            dest = (staging_dir / rel_str).resolve()
            if not str(dest).startswith(str(staging_dir)):
                raise UpdateError(f"스테이징 폴더 탈출 경로 감지(차단): {info.filename}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, dest.open("wb") as out:
                shutil.copyfileobj(src, out)
    return staging_dir


def apply_zip_update(
    zip_path: Path,
    target_dir: Path,
    expected_sha256: str,
    preserve_paths: tuple[str, ...] = DEFAULT_PRESERVE_PATHS,
    backup_dir_name: str = ".backup_prev",
) -> list[str]:
    """SHA-256 검증 -> .backup_prev 백업 -> 사용자 데이터 보존 추출 -> 실패 시 롤백."""
    target_dir = Path(target_dir).resolve()
    zip_path = Path(zip_path).resolve()
    verify_sha256(zip_path, expected_sha256)

    backup_dir = target_dir / backup_dir_name
    if backup_dir.exists():
        shutil.rmtree(backup_dir)
    backup_dir.mkdir(parents=True, exist_ok=True)

    applied: list[str] = []
    created_new: list[Path] = []
    backed_up: list[tuple[Path, Path]] = []

    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            bad = zf.testzip()
            if bad is not None:
                raise UpdateError(f"손상된 업데이트 압축 파일 항목: {bad}")
            members = zf.infolist()
            strip_prefix = _strip_prefix_for_members(members)

            for info in members:
                if info.is_dir():
                    continue
                parts = list(Path(info.filename).parts)
                if strip_prefix and parts and parts[0] == strip_prefix:
                    parts = parts[1:]
                if not parts:
                    continue
                rel_str = "/".join(parts)
                if ".." in parts or Path(rel_str).is_absolute():
                    raise UpdateError(f"위험한 압축 경로 감지(차단): {info.filename}")
                if _is_preserved(rel_str, preserve_paths):
                    continue

                dest = (target_dir / rel_str).resolve()
                if not str(dest).startswith(str(target_dir)):
                    raise UpdateError(f"대상 폴더 탈출 경로 감지(차단): {info.filename}")

                if dest.exists():
                    bkp = backup_dir / rel_str
                    bkp.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(dest, bkp)
                    backed_up.append((dest, bkp))
                else:
                    created_new.append(dest)

                dest.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src, dest.open("wb") as out:
                    shutil.copyfileobj(src, out)
                applied.append(rel_str)
    except Exception:
        for new_file in created_new:
            try:
                new_file.unlink(missing_ok=True)
            except Exception:
                pass
        for dest, bkp in backed_up:
            try:
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(bkp, dest)
            except Exception:
                pass
        raise

    return applied


def write_updater_bat(base_dir: Path, staging_dir: Path, exe_name: str = "AkiAgent.exe") -> Path:
    """잠긴 Windows .exe 교체를 위한 순수 ASCII + CRLF updater.bat을 생성한다."""
    bat_path = Path(base_dir).resolve() / "updater.bat"
    src = str(Path(staging_dir).resolve())
    dst = str(Path(base_dir).resolve())
    lines = [
        "@echo off",
        "setlocal EnableExtensions",
        f'cd /d "{dst}"',
        "echo [aki-agent updater] Waiting for app to exit...",
        "timeout /t 2 /nobreak >nul",
        'if not exist ".backup_prev" mkdir ".backup_prev"',
        f'if exist "dist\\{exe_name}" copy /y "dist\\{exe_name}" ".backup_prev\\{exe_name}" >nul',
        f'robocopy "{src}" "{dst}" /E /XF agent.json persona.aki.json client_secrets.json token.json pending_actions.json upload_ledger.json api_usage.json /XD memory outputs workspace inputs .venv .backup_prev >nul',
        "if errorlevel 8 (",
        "    echo [ERROR] Update copy failed. Check .backup_prev.",
        "    pause",
        "    exit /b 1",
        ")",
        f'if exist "dist\\{exe_name}" start "" "{dst}\\dist\\{exe_name}"',
        "echo [OK] Update completed.",
        "exit /b 0",
    ]
    bat_path.write_bytes(("\r\n".join(lines) + "\r\n").encode("ascii"))
    return bat_path


def perform_update(
    upd: UpdateInfo,
    target_dir: Path,
    is_frozen_exe: bool | None = None,
    timeout_sec: float = 60.0,
    http_get: Callable[..., Any] | None = None,
    launcher: Callable[..., Any] | None = None,
    preserve_paths: tuple[str, ...] = DEFAULT_PRESERVE_PATHS,
    backup_dir_name: str = ".backup_prev",
) -> dict[str, Any]:
    """원클릭 업데이트 실행: 다운로드 -> SHA-256 검증 -> 인플레이스 적용 또는 updater.bat 실행."""
    target_dir = Path(target_dir).resolve()
    frozen = bool(getattr(sys, "frozen", False)) if is_frozen_exe is None else bool(is_frozen_exe)

    with tempfile.TemporaryDirectory(prefix="aki_upd_") as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        zip_path = download_update_zip(
            url=upd.download_url,
            dest_dir=tmp_dir,
            expected_sha256=upd.sha256,
            timeout_sec=timeout_sec,
            http_get=http_get,
        )

        if frozen:
            staging = target_dir / ".update_staging"
            extract_zip_to_staging(zip_path, staging, upd.sha256, preserve_paths=preserve_paths)
            bat_path = write_updater_bat(target_dir, staging)
            popen = launcher or subprocess.Popen
            kwargs: dict[str, Any] = {"cwd": str(target_dir)}
            if sys.platform == "win32":
                kwargs["creationflags"] = CREATE_NO_WINDOW
            popen(["cmd", "/c", str(bat_path)], **kwargs)
            return {
                "mode": "exe_updater",
                "version": upd.latest_version,
                "updater_bat": str(bat_path),
                "requires_exit": True,
            }

        applied = apply_zip_update(
            zip_path=zip_path,
            target_dir=target_dir,
            expected_sha256=upd.sha256,
            preserve_paths=preserve_paths,
            backup_dir_name=backup_dir_name,
        )
        return {
            "mode": "in_place",
            "version": upd.latest_version,
            "applied_count": len(applied),
            "applied_files": applied,
            "requires_exit": False,
        }
