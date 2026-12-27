"""aki-agent v0.7.0 환경 점검 스크립트 (한국어 안내)."""

from __future__ import annotations

from pathlib import Path

from aki_agent.env_check import (  # noqa: F401
    check_binary,
    check_fallback_api_key,
    check_gpt_sovits_ref,
    check_gpt_sovits_server,
    check_module,
    check_ollama,
    check_python,
    check_updater_channel,
    check_video_pyside6,
    check_video_repo,
    check_wake_word,
    check_youtube_secrets,
    format_env_report,
    load_agent_config_dict,
    main as _env_main,
    run_env_checks,
)

BASE_DIR = Path(__file__).resolve().parent


def main() -> int:
    return _env_main(base_dir=BASE_DIR)


if __name__ == "__main__":
    raise SystemExit(main())
