# git

Outcome — Protect local history and integrate only reviewed work.

Inspect local and inherited hooks before `charter git install`. A conflict requires deliberate resolution. Run `charter git check` on the index, or check a range or all history. Commit subjects need ten meaningful characters and a body for large changes. Hooks reject direct main commits, personal paths and unsafe temporary files.

Use `charter git doctor` to inspect fetch and push hosts. Check GitHub via gh and GitLab via glab. A missing upstream is informational. Never share credentials. Remote publication needs separate permission.

Use `charter git commit --item 42 --decision imports -m 'Keep dependencies one way'` to link the index to a decision. Preview conflicts with `charter git merge --check`. After authorization use `charter git merge --item 42 --dry-run` in the source checkout. Confirm the exact branch tip, ledger and subrepository. A real merge serializes writers and rechecks review before advancing main. Run trusted verification commands only.

Create implementation branches in a separate `worktree_root` outside the primary checkout and temporary directories.

Done when the reviewed tip is an ancestor of the local main branch.
