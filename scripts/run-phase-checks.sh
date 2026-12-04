#!/usr/bin/env bash
# 环映台声画相位行为验证：可自动重跑的入口。
# 用法：scripts/run-phase-checks.sh [--json report.json] [--turns N]
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

exec python3 tests/run_phase_checks.py "$@"
