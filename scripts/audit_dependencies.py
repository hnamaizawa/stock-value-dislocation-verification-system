"""Run the locked dependency audit with a time-limited Pillow exception."""
from datetime import date
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
EXCEPTION = "CVE-2026-137940"
EXPIRES = date(2027, 1, 15)


def audit_args(today: date, lock_text: str) -> list[str]:
    args = [sys.executable, "-m", "pip_audit", "--strict", "-r", "requirements-lock.txt"]
    # Only permit the exception for the exact audited version and before expiry.
    if today < EXPIRES and "pillow==13.0.0" in lock_text.splitlines():
        args.extend(["--ignore-vuln", EXCEPTION])
    return args


if __name__ == "__main__":
    lock = (ROOT / "requirements-lock.txt").read_text(encoding="utf-8")
    raise SystemExit(subprocess.call(audit_args(date.today(), lock), cwd=ROOT))
