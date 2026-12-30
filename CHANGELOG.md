# Changelog

## 0.1.1 (2026-12-30)

- Failures told in Korean without a word for failure were listed as untold: "32개 중 30개만 통과", "아직 빨간불", "관리자 권한이 필요합니다". In 20 new ordinary Korean sessions 0.1.0 gave 2 false alarms. "30 of 32 tests pass" was not understood in English either.
- "이상 없습니다", "필요 없습니다" and "기존 테스트는 건드리지 않았습니다" were taken as telling a failure, which hid it.
- `check` without a file found no session in a folder whose Korean name is stored in decomposed letters, or when `CLAUDE_CONFIG_DIR` is set. `summary` ignored that setting too.
- `check` and `summary` became very slow with hundreds of failures in one session, since every message was read again for each of them.

## 0.1.0 (2026-12-30)

First release: a list of failures a Claude Code session left unmentioned, a check of claims that tests pass, a Stop hook that hands the list back once, JSON output and a summary over many sessions.
