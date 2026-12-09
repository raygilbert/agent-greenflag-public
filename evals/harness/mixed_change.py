"""CI check: fail a change that edits both the evals folder and the code.

Reads changed paths, one per line, on stdin (for example from `git diff --name-only`). A coding
agent asked to fix a failing eval could otherwise pass it by editing the eval, so eval changes
go in a pull request of their own.
"""

from __future__ import annotations

import sys

EVALS = ("evals/",)
CODE = ("src/",)


def main() -> int:
    paths = [line.strip() for line in sys.stdin if line.strip()]
    evals = [p for p in paths if p.startswith(EVALS)]
    code = [p for p in paths if p.startswith(CODE)]
    if evals and code:
        print(
            "This change edits both evals/ and src/. Split it: eval changes are reviewed on "
            "their own, so a fix cannot pass by changing its own test."
        )
        print("evals/: " + ", ".join(evals[:5]))
        print("src/: " + ", ".join(code[:5]))
        return 1
    print(f"ok: {len(evals)} eval files, {len(code)} code files changed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
