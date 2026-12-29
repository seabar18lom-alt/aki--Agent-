"""aki-agent v1.12.0 — Obscura v0.3.0 수동 설치 헬퍼(자동 실행 없음).

사용자가 `aki-agent install-obscura` 또는 `python scripts/install_obscura.py`를 직접 실행할 때만
공식 GitHub `h4ckf0r0day/obscura` v0.3.0 릴리스에서
- `obscura-x86_64-windows.zip`
- `SHA256SUMS`
를 내려받아 SHA-256이 일치할 때만 `tools/obscura/`에 압축을 해제한다.

보안(실패 폐쇄):
- SHA256SUMS에서 자산 해시를 읽고, v0.3.0 공식 고정 해시와도 일치하는지 확인한다.
- 내려받은 zip의 실제 SHA-256이 다르면 **압축 해제 0건**으로 중단한다.
- Zip Slip(`..`·절대경로·드라이브 경로)·심볼릭 링크·과도한 팽창(zip bomb)을 차단한다.
- 73MB 바이너리는 저장소·`aki-agent.zip`에 번들하지 않는다.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import shutil
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any, Callable

from aki_agent.obscura_driver import (
    OBSCURA_REPO,
    OBSCURA_SHA256SUMS_ASSET,
    OBSCURA_VERSION,
    OBSCURA_WINDOWS_ASSET,
    OBSCURA_WINDOWS_ZIP_SHA256,
)

OBSCURA_RELEASE_BASE_URL = (
    f"https://github.com/{OBSCURA_REPO}/releases/download/v{OBSCURA_VERSION}"
)
OBSCURA_WINDOWS_ZIP_URL = f"{OBSCURA_RELEASE_BASE_URL}/{OBSCURA_WINDOWS_ASSET}"
OBSCURA_SHA256SUMS_URL = f"{OBSCURA_RELEASE_BASE_URL}/{OBSCURA_SHA256SUMS_ASSET}"

DEFAULT_DOWNLOAD_TIMEOUT_SEC = 120.0
MAX_SHA256SUMS_BYTES = 256 * 1024
MAX_ZIP_BYTES = 200 * 1024 * 1024
MAX_EXTRACTED_BYTES = 300 * 1024 * 1024
MAX_ZIP_MEMBERS = 200
USER_AGENT = f"aki-agent/{OBSCURA_VERSION}-obscura-installer"
_REQUIRED_EXE = "obscura.exe"


class ObscuraInstallError(RuntimeError):
    """Obscura 설치 다운로드·검증·압축 해제 실패(실패 폐쇄)."""


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest().lower()


def sha256_file(path: str | Path, chunk_size: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        while chunk := f.read(chunk_size):
            h.update(chunk)
    return h.hexdigest().lower()


def parse_sha256sums(text: str) -> dict[str, str]:
    """`SHA256SUMS` 텍스트(`<hex>  <filename>`)를 파일명→소문자 해시 dict로 파싱한다."""
    out: dict[str, str] = {}
    for line_no, raw_line in enumerate(str(text or "").splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"^([0-9a-fA-F]{64})\s+\*?(.+?)\s*$", line)
        if not m:
            raise ObscuraInstallError(f"SHA256SUMS {line_no}행 형식이 올바르지 않아요.")
        digest = m.group(1).lower()
        name = m.group(2).strip()
        if not name or "/" in name or "\\" in name or name in (".", ".."):
            raise ObscuraInstallError(f"SHA256SUMS {line_no}행 파일 이름이 안전하지 않아요.")
        prev = out.get(name)
        if prev is not None and prev != digest:
            raise ObscuraInstallError(f"SHA256SUMS에 {name} 해시가 서로 다르게 중복돼 있어요.")
        out[name] = digest
    if not out:
        raise ObscuraInstallError("SHA256SUMS가 비어 있어요.")
    return out


def _http_get_bytes(
    url: str,
    *,
    timeout_s: float = DEFAULT_DOWNLOAD_TIMEOUT_SEC,
    max_bytes: int = MAX_ZIP_BYTES,
    urlopen_fn: Callable[..., Any] | None = None,
) -> bytes:
    opener = urlopen_fn or urllib.request.urlopen
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    try:
        resp = opener(req, timeout=float(timeout_s))
    except Exception as exc:  # noqa: BLE001
        raise ObscuraInstallError(f"Obscura 파일을 내려받지 못했어요({url}): {type(exc).__name__}: {exc}") from exc
    try:
        status = int(getattr(resp, "status", 0) or 0)
        if status and status != 200:
            raise ObscuraInstallError(f"Obscura 다운로드 HTTP 상태가 올바르지 않아요: {status} ({url})")
        chunks: list[bytes] = []
        total = 0
        while True:
            try:
                chunk = resp.read(1024 * 256)
            except Exception as exc:  # noqa: BLE001
                raise ObscuraInstallError(f"Obscura 다운로드 중 오류가 났어요({url}): {exc}") from exc
            if not chunk:
                break
            if isinstance(chunk, str):
                chunk = chunk.encode("utf-8", errors="replace")
            total += len(chunk)
            if total > max_bytes:
                raise ObscuraInstallError(
                    f"Obscura 다운로드 크기가 상한({max_bytes:,} bytes)을 넘어 중단했어요."
                )
            chunks.append(bytes(chunk))
        return b"".join(chunks)
    finally:
        close = getattr(resp, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001
                pass


def _http_get_to_file(
    url: str,
    dest: Path,
    *,
    timeout_s: float = DEFAULT_DOWNLOAD_TIMEOUT_SEC,
    max_bytes: int = MAX_ZIP_BYTES,
    urlopen_fn: Callable[..., Any] | None = None,
    progress: Callable[[int], None] | None = None,
) -> int:
    opener = urlopen_fn or urllib.request.urlopen
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    try:
        resp = opener(req, timeout=float(timeout_s))
    except Exception as exc:  # noqa: BLE001
        raise ObscuraInstallError(f"Obscura 파일을 내려받지 못했어요({url}): {type(exc).__name__}: {exc}") from exc
    total = 0
    try:
        status = int(getattr(resp, "status", 0) or 0)
        if status and status != 200:
            raise ObscuraInstallError(f"Obscura 다운로드 HTTP 상태가 올바르지 않아요: {status} ({url})")
        with dest.open("wb") as f:
            while True:
                try:
                    chunk = resp.read(1024 * 256)
                except Exception as exc:  # noqa: BLE001
                    raise ObscuraInstallError(f"Obscura 다운로드 중 오류가 났어요({url}): {exc}") from exc
                if not chunk:
                    break
                if isinstance(chunk, str):
                    chunk = chunk.encode("utf-8", errors="replace")
                total += len(chunk)
                if total > max_bytes:
                    raise ObscuraInstallError(
                        f"Obscura 다운로드 크기가 상한({max_bytes:,} bytes)을 넘어 중단했어요."
                    )
                f.write(chunk)
                if callable(progress):
                    try:
                        progress(total)
                    except Exception:  # noqa: BLE001
                        pass
        return total
    finally:
        close = getattr(resp, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001
                pass


def _safe_extract_zip(zip_path: Path, staging_dir: Path) -> list[str]:
    """Zip Slip·심볼릭 링크·과도한 팽창을 막으며 staging_dir에 압축을 해제한다."""
    root = staging_dir.resolve()
    root.mkdir(parents=True, exist_ok=True)
    extracted: list[str] = []
    try:
        zf = zipfile.ZipFile(zip_path, "r")
    except (zipfile.BadZipFile, OSError) as exc:
        raise ObscuraInstallError(f"Obscura zip 파일을 열지 못했어요: {exc}") from exc
    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_ZIP_MEMBERS:
            raise ObscuraInstallError(f"zip 항목이 너무 많아요(최대 {MAX_ZIP_MEMBERS}개).")
        planned_total = sum(max(0, int(info.file_size)) for info in infos)
        if planned_total > MAX_EXTRACTED_BYTES:
            raise ObscuraInstallError(
                f"압축 해제 후 크기가 상한({MAX_EXTRACTED_BYTES:,} bytes)을 넘어 중단했어요."
            )
        actual_total = 0
        for info in infos:
            name = str(info.filename or "")
            if not name or "\x00" in name:
                raise ObscuraInstallError("zip 항목 이름이 비어 있거나 NUL 문자를 포함해요.")
            normalized = name.replace("\\", "/")
            if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
                raise ObscuraInstallError(f"zip에 절대·드라이브 경로가 들어 있어 차단했어요: {name}")
            # Unix 심볼릭 링크 차단
            mode = (int(info.external_attr) >> 16) & 0o170000
            if mode == 0o120000:
                raise ObscuraInstallError(f"zip에 심볼릭 링크가 들어 있어 차단했어요: {name}")
            if int(info.flag_bits) & 0x1:
                raise ObscuraInstallError(f"zip에 암호화된 항목이 들어 있어 차단했어요: {name}")
            parts = [p for p in PurePosixPath(normalized).parts if p not in ("", ".")]
            if not parts or any(p == ".." for p in parts):
                raise ObscuraInstallError(f"zip 항목 경로가 안전하지 않아요: {name}")
            target = (root / Path(*parts)).resolve()
            if target != root and root not in target.parents:
                raise ObscuraInstallError(f"zip 항목이 대상 폴더 밖을 가리켜 차단했어요: {name}")
            if info.is_dir() or normalized.endswith("/"):
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, target.open("wb") as dst:
                while True:
                    chunk = src.read(1024 * 256)
                    if not chunk:
                        break
                    actual_total += len(chunk)
                    if actual_total > MAX_EXTRACTED_BYTES:
                        raise ObscuraInstallError(
                            f"압축 해제 실제 크기가 상한({MAX_EXTRACTED_BYTES:,} bytes)을 넘어 중단했어요."
                        )
                    dst.write(chunk)
            extracted.append(target.relative_to(root).as_posix())
    if _REQUIRED_EXE not in [p.lower() for p in extracted]:
        raise ObscuraInstallError(
            f"Obscura zip 안에 필수 실행 파일({_REQUIRED_EXE})이 없어 설치를 중단했어요."
        )
    return extracted


def verify_and_extract_obscura_zip(
    zip_path: str | Path,
    sums_text: str,
    dest_dir: str | Path,
    *,
    expected_sha256: str | None = OBSCURA_WINDOWS_ZIP_SHA256,
) -> dict[str, Any]:
    """zip의 SHA-256을 검증(불일치 시 추출 0건)한 뒤 안전하게 dest_dir에 설치한다."""
    zip_file = Path(zip_path)
    if not zip_file.is_file():
        raise ObscuraInstallError(f"Obscura zip 파일이 없어요: {zip_file}")
    sums = parse_sha256sums(sums_text)
    from_sums = sums.get(OBSCURA_WINDOWS_ASSET)
    if not from_sums:
        raise ObscuraInstallError(f"SHA256SUMS에 {OBSCURA_WINDOWS_ASSET} 항목이 없어요.")
    if expected_sha256 is not None:
        pinned = str(expected_sha256).strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}", pinned):
            raise ObscuraInstallError("고정 SHA-256 값 형식이 올바르지 않아요.")
        if from_sums != pinned:
            raise ObscuraInstallError(
                "SHA256SUMS의 해시가 이 빌더에 고정된 공식 v0.3.0 해시와 달라 설치를 거부했어요. "
                f"(기대 {pinned[:12]}…, SHA256SUMS {from_sums[:12]}…)"
            )
    actual = sha256_file(zip_file)
    if actual != from_sums:
        raise ObscuraInstallError(
            "Obscura zip SHA-256 불일치로 설치를 중단했어요(압축 해제 0건). "
            f"(기대 {from_sums[:12]}…, 실제 {actual[:12]}…)"
        )
    if expected_sha256 is not None and actual != str(expected_sha256).strip().lower():
        raise ObscuraInstallError(
            "Obscura zip SHA-256이 고정 해시와 달라 설치를 중단했어요(압축 해제 0건)."
        )

    dest = Path(dest_dir).expanduser().resolve()
    staging_root = dest.parent / (dest.name + ".staging")
    if staging_root.exists():
        shutil.rmtree(staging_root, ignore_errors=True)
    staging_root.mkdir(parents=True, exist_ok=True)
    try:
        files = _safe_extract_zip(zip_file, staging_root)
        dest.mkdir(parents=True, exist_ok=True)
        for rel in files:
            src = (staging_root / rel).resolve()
            if src.parent != staging_root and staging_root not in src.parents:
                raise ObscuraInstallError(f"설치 경로가 대상을 벗어났어요: {rel}")
            target = (dest / rel).resolve()
            if target != dest and dest not in target.parents:
                raise ObscuraInstallError(f"설치 경로가 대상을 벗어났어요: {rel}")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, target)
    except PermissionError as exc:
        raise ObscuraInstallError(
            "Obscura 파일을 쓰지 못했어요. 실행 중인 Obscura가 있으면 종료한 뒤 다시 시도해 주세요: "
            f"{exc}"
        ) from exc
    finally:
        shutil.rmtree(staging_root, ignore_errors=True)

    exe = dest / _REQUIRED_EXE
    return {
        "ok": True,
        "version": OBSCURA_VERSION,
        "dest": str(dest),
        "path": str(exe),
        "exe": str(exe),
        "sha256": actual,
        "bytes": zip_file.stat().st_size,
        "files": files,
    }


def install_obscura(
    dest_dir: str | Path | None = None,
    *,
    version: str = OBSCURA_VERSION,
    expected_sha256: str | None = OBSCURA_WINDOWS_ZIP_SHA256,
    urlopen_fn: Callable[..., Any] | None = None,
    timeout_s: float = DEFAULT_DOWNLOAD_TIMEOUT_SEC,
    progress: Callable[[str, int], None] | None = None,
) -> dict[str, Any]:
    """공식 v0.3.0 Windows zip + SHA256SUMS를 내려받아 검증 후 설치한다.

    `urlopen_fn`은 테스트에서 모의 HTTP로 주입할 수 있다. 기본값은 실제 GitHub 릴리스다.
    """
    if str(version).strip() != OBSCURA_VERSION:
        raise ObscuraInstallError(
            f"보안상 이 설치 헬퍼는 검증된 v{OBSCURA_VERSION}만 설치할 수 있어요."
        )
    dest = Path(dest_dir).expanduser().resolve() if dest_dir else (
        Path(__file__).resolve().parent.parent / "tools" / "obscura"
    )
    with tempfile.TemporaryDirectory(prefix="aki-obscura-install-") as td:
        tmp = Path(td)
        sums_url = f"https://github.com/{OBSCURA_REPO}/releases/download/v{OBSCURA_VERSION}/{OBSCURA_SHA256SUMS_ASSET}"
        zip_url = f"https://github.com/{OBSCURA_REPO}/releases/download/v{OBSCURA_VERSION}/{OBSCURA_WINDOWS_ASSET}"
        if callable(progress):
            progress("SHA256SUMS", 0)
        sums_raw = _http_get_bytes(
            sums_url,
            timeout_s=timeout_s,
            max_bytes=MAX_SHA256SUMS_BYTES,
            urlopen_fn=urlopen_fn,
        )
        try:
            sums_text = sums_raw.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ObscuraInstallError("SHA256SUMS를 UTF-8로 읽지 못했어요.") from exc

        zip_path = tmp / OBSCURA_WINDOWS_ASSET
        if callable(progress):
            progress("zip", 0)
        _http_get_to_file(
            zip_url,
            zip_path,
            timeout_s=timeout_s,
            max_bytes=MAX_ZIP_BYTES,
            urlopen_fn=urlopen_fn,
            progress=(lambda n: progress("zip", n)) if callable(progress) else None,
        )
        result = verify_and_extract_obscura_zip(
            zip_path,
            sums_text,
            dest,
            expected_sha256=expected_sha256,
        )
        if callable(progress):
            progress("done", int(result["bytes"]))
        return result


def build_install_parser(prog: str = "install_obscura") -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            f"Obscura v{OBSCURA_VERSION} 공식 Windows 바이너리를 SHA-256 검증 후 "
            "tools/obscura에 수동 설치합니다(자동 실행 없음)."
        ),
    )
    parser.add_argument(
        "--dest",
        default=None,
        help="설치 폴더(기본: 저장소/실행 폴더의 tools/obscura)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_install_parser()
    args = parser.parse_args(argv)
    try:
        result = install_obscura(args.dest)
    except ObscuraInstallError as exc:
        print(f"[오류] {exc}", file=sys.stderr)
        return 1
    print(f"Obscura v{result['version']} 설치 완료: {result['path']}")
    print(f"SHA-256: {result['sha256']}")
    print(f"파일 수: {len(result['files'])} · zip 크기: {result['bytes']:,} bytes")
    print("이제 `aki-agent browser status`로 탐지 상태를 확인할 수 있어요.")
    return 0


__all__ = [
    "OBSCURA_RELEASE_BASE_URL",
    "OBSCURA_SHA256SUMS_URL",
    "OBSCURA_WINDOWS_ZIP_SHA256",
    "OBSCURA_WINDOWS_ZIP_URL",
    "ObscuraInstallError",
    "build_install_parser",
    "install_obscura",
    "main",
    "parse_sha256sums",
    "sha256_file",
    "verify_and_extract_obscura_zip",
]


if __name__ == "__main__":
    raise SystemExit(main())
