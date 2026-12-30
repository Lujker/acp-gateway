"""Prepare one synthetic result for the network-free Android screen check."""

import argparse
import sys
import tempfile
from pathlib import Path

from acp_gateway.connectors import offline, offline_wire

CHALLENGE = b"screen-test-v1!!"


def sample(tmp):
    """Only numeric, read-only records leave this process. No key or usable authorization."""
    from fakes.offline import SAMPLE, enrolled, report

    cfg = enrolled(tmp, computer="mini")
    offline.execute(cfg, "enable")
    report(tmp)
    before = offline.execute(cfg, "prepare")
    task = before["task_id"]
    result = offline.execute(cfg, "run", task_id=task)
    after = offline.execute(cfg, "show", task_id=task)
    if (
        before["state"] != "prepared"
        or after["state"] != "succeeded"
        or after["task_id"] != task
        or after["result"] != SAMPLE
        or after != result
    ):
        raise ValueError("The PC journal did not return the expected test report")
    packet = offline_wire.request(CHALLENGE, "show", task)
    observations = [offline_wire.response(packet, row) for row in (before, after)]
    return task + "".join(item.hex() for item in observations)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="New file for this disposable test")
    args = parser.parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))
    with tempfile.TemporaryDirectory() as work:
        result = sample(Path(work))
    if len(result) != 312:
        raise ValueError("Expected an ID and two fixed-size v1 observations")
    with args.output.open("x", encoding="ascii") as generated:
        generated.write(result)
    print("OK: test PC, one ID, prepared and succeeded, counts 47/1/2")


if __name__ == "__main__":
    main()
