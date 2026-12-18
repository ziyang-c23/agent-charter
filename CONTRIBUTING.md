# Contributing

## Make a focused change

Use a feature branch and a disposable Git repository for ledger experiments.
Run from a source checkout with Python 3.11 or 3.12.
Keep the Python runtime standard-library only.

Put shared types in the foundation layer. Keep clients outside the wheel.
Update the fixture and every consumer when changing a public snapshot.
For a bug fix, add a reproducer and verify that it fails before the fix.
Use synthetic data and temporary directories under your home directory.

## Check the result

Install Git, gitleaks and uv. On macOS use Swift 6 with Testing support.
The [verification guide](README.md#verify-locally) includes fast checks.
Run the same full suite as CI before requesting review.

```sh
export TMPDIR="$HOME/tmp" PYTHONPATH="$PWD/src" PYTHONDONTWRITEBYTECODE=1
mkdir -p "$TMPDIR"
export CHARTER_BIN="$PWD/bin/charter"
unset CHARTER_PYTHON
uv build --wheel
python3 -m unittest discover -s tests
(cd app/gateway && python3 -m unittest discover -s tests)
gitleaks dir --redact .
if [ "$(uname)" = Darwin ]; then bash app/macos/scripts/test.sh; fi
```

## Submit for review

Use a public GitHub noreply email for both author and committer.
Write an imperative subject and explain the reason for larger changes.
Keep commits independently testable. Include test results and remaining
risks in the pull request. Follow the [security policy](SECURITY.md) for
sensitive findings.

Before release, scan the full publication history with `gitleaks git --redact`
and run the hygiene suite with `CHARTER_CHECK_GIT_HISTORY=1` in a full clone.
