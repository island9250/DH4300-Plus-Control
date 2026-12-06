#!/usr/bin/env python3
"""Publish the corrected LED map into fnOS's /boot/board.json.

fnOS reads /boot/board.json from /usr/trim/bin/system_setled.sh,
system_setgpio.sh and pwm-fancontrol.sh. Those scripts expect `model` plus a
`led` array; in particular pwm-fancontrol.sh treats `.fan` as an ARRAY while
our full board profile stores `.fan` as an OBJECT. Publishing the whole
profile verbatim would break system fan control, so only the two compatible
keys are projected here. The single source of truth stays
board/dh4300-plus.json (including its reverse-ordered disk_ports / triggers).

Behaviour:
  * back up any pre-existing /boot/board.json once as board.json.bak
  * skip the write when the projected content is already in place (eMMC wear)
  * write via a temp file + os.replace so boot scripts never see partial JSON
  * DH4300_BOOT_DIR can redirect the target for offline tests
"""
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = HERE / "board" / "dh4300-plus.json"
BOOT_DIR = Path(os.environ.get("DH4300_BOOT_DIR") or "/boot")
TARGET = BOOT_DIR / "board.json"
BACKUP = BOOT_DIR / "board.json.bak"
LED_KEYS = ("name", "sysfs", "trigger", "default")


def project(data):
    """Keep only what the fnOS boot scripts understand."""
    out = {"model": data.get("model", {}), "led": []}
    for entry in data.get("led", []):
        item = {k: entry[k] for k in LED_KEYS
                if k in entry and entry[k] is not None}
        out["led"].append(item)
    return out


def build_payload():
    board = json.loads(SOURCE.read_text(encoding="utf-8"))
    payload = json.dumps(project(board), ensure_ascii=False, indent="\t") + "\n"
    return payload.encode("utf-8")


def main():
    data = build_payload()
    if not BOOT_DIR.is_dir():
        print("SKIP boot directory not found: %s" % BOOT_DIR)
        return 0

    if TARGET.exists() and not BACKUP.exists():
        try:
            shutil.copy2(TARGET, BACKUP)
            os.chmod(BACKUP, 0o644)
            print("BACKUP %s" % BACKUP)
        except OSError as exc:
            print("ERROR backup failed: %s" % exc, file=sys.stderr)
            return 1

    try:
        if TARGET.exists() and TARGET.read_bytes() == data:
            print("UPTODATE %s" % TARGET)
            return 0
    except OSError:
        pass

    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(prefix=".board-", dir=str(BOOT_DIR))
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o644)
        json.loads(Path(tmp).read_text(encoding="utf-8"))
        os.replace(tmp, TARGET)
        tmp = None
    except (OSError, ValueError) as exc:
        print("ERROR publish failed: %s" % exc, file=sys.stderr)
        return 1
    finally:
        if tmp and os.path.exists(tmp):
            os.unlink(tmp)

    print("UPDATED %s (%d bytes)" % (TARGET, len(data)))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError) as exc:
        print("ERROR %s" % exc, file=sys.stderr)
        sys.exit(1)
