"""把一条命令的原样输出（含 exit code）写进 evidence 文件。

用法：``python scripts/capture.py evidence/pytest.txt -- python -m pytest -v``
"""

from __future__ import annotations

import subprocess
import sys
from datetime import datetime


def main() -> int:
    if len(sys.argv) < 4 or sys.argv[2] != "--":
        print(
            "usage: python scripts/capture.py <outfile> -- <command...>",
            file=sys.stderr,
        )
        return 2
    outfile = sys.argv[1]
    command = sys.argv[3:]
    started = datetime.now().astimezone().isoformat(timespec="seconds")
    completed = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace")
    body = completed.stdout
    if completed.stderr:
        body += completed.stderr
    header = f"# captured {started}\n$ {' '.join(command)}\n"
    with open(outfile, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(header)
        handle.write(body)
        if not body.endswith("\n"):
            handle.write("\n")
        handle.write(f"exit={completed.returncode}\n")
    sys.stdout.write(body)
    print(f"\n[exit={completed.returncode}] -> {outfile}")
    return completed.returncode


if __name__ == "__main__":
    raise SystemExit(main())
