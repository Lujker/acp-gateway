"""Stateful in-memory container and hold model for updater tests."""

import json
from pathlib import Path


class FakeUpdateEngine:
    def __init__(self, policy):
        self.commands = []
        self.original = self.container = "b" * 64
        self.stopped = set()
        self.reserved = False
        self.starts = 0
        self.hold = Path(policy["spool_dir"]) / "docker-startup.hold"

    def __call__(self, cmd, **kwargs):
        self.commands.append(cmd)
        if "ps" in cmd:
            return self.container if self.container not in self.stopped else ""
        if "image" in cmd and "{{.Id}}" in cmd:
            return "sha256:" + "a" * 64
        if "image" in cmd and "--format" in cmd:
            assert "io.acp-gateway.startup-hold" in cmd[-2]
            return "1"
        if "{{.Image}}" in cmd:
            return "sha256:" + ("a" if cmd[-1].startswith("d") else "c") * 64
        if "{{.State.StartedAt}} {{.State.Running}}" in cmd:
            return cmd[-1][:3] + (" false" if cmd[-1] in self.stopped else " true")
        if "prepare" in cmd:
            self.reserved = True
        if "resume" in cmd:
            self.reserved = False
        if "maintenance" in cmd and "status" in cmd:
            state = {"reserved": self.reserved}
            if self.container != self.original and self.hold.exists():
                state.update(reserved=True, docker_hold=self.hold.read_text())
            return json.dumps(state)
        if "stop" in cmd:
            assert cmd[-1] == self.container and self.hold.exists()
            self.stopped.add(self.container)
            self.reserved = False
        if "start" in cmd:
            assert cmd[-1] == self.original
            self.stopped.remove(cmd[-1])
        if "up" in cmd:
            assert self.container in self.stopped
            self.starts += 1
            self.container = ("d" if self.starts == 1 else "e") * 64
            assert self.hold.exists() == (self.starts == 1)
        return ""
