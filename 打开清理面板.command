#!/bin/zsh
set -eu
umask 077
cd "${0:A:h}"
skill_script="./scripts/claude_cleanup.py"
if [[ ! -f "$skill_script" ]]; then
    skill_script="${CODEX_HOME:-$HOME/.codex}/skills/claude-local-cleanup/scripts/claude_cleanup.py"
fi
if [[ ! -f "$skill_script" ]]; then
    print '请先将完整的 claude-local-cleanup 技能安装到 Codex。'
    exit 1
fi
exec python3 -B "$skill_script" panel
