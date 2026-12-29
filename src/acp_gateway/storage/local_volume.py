"""Local filesystem eligibility shared by single-host journals."""

import os
import sys
from pathlib import Path


def is_local_volume(path: Path) -> bool:
    if sys.platform == "win32":
        import win32file

        return len(path.drive) == 2 and win32file.GetDriveType(path.anchor) == win32file.DRIVE_FIXED
    if sys.platform != "linux":
        return False
    device = path.stat().st_dev
    number = f"{os.major(device)}:{os.minor(device)}"
    # Match the containing volume even with bind mounts and escaped path names.
    with Path("/proc/self/mountinfo").open(encoding="utf-8", errors="replace") as mounts:
        kinds = {
            line.split(" - ", 1)[1].split()[0]
            for line in mounts
            if line.split(" ", 3)[2] == number and " - " in line
        }
    return bool(kinds) and kinds <= {"ext2", "ext3", "ext4", "xfs", "btrfs", "f2fs", "zfs"}
