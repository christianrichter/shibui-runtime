#!/bin/bash
# PreToolUse hook (CLAUDE.md, "Worktrees"): refuses Edit, MultiEdit, Write and NotebookEdit on a file in the main
# checkout outside .claude/worktrees/, so that a session moves into a worktree (EnterWorktree) before its first edit.
# Exit 2 refuses the call and shows stderr to Claude. Paths are resolved first, so local_state/ and .local/, links out
# of the checkout, aren't guarded. Factory jobs run no hooks (worker D14).
set -u
root=$(realpath -m "$CLAUDE_PROJECT_DIR")
# A session started in a linked worktree has no main checkout to guard.
git_dir=$(git -C "$root" rev-parse --absolute-git-dir 2>/dev/null) || exit 0
common_dir=$(git -C "$root" rev-parse --path-format=absolute --git-common-dir 2>/dev/null) || exit 0
[ "$git_dir" = "$common_dir" ] || exit 0
file=$(jq -r '.tool_input.file_path // .tool_input.notebook_path // empty')
[ -n "$file" ] || exit 0
file=$(realpath -m "$file")
case "$file" in
  "$root"/.claude/worktrees/*) exit 0 ;;
  "$root"/*)
    echo "Refused: $file is in the main checkout, which stays on master. Call EnterWorktree with a short name for the" \
      "change first, then edit there (CLAUDE.md, \"Worktrees\")." >&2
    exit 2 ;;
esac
exit 0
