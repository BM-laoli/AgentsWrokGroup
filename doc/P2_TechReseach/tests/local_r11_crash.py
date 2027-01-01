"""Crash only a disposable child after a real replace or a real handoff."""
from pathlib import Path
import re
import sys
from tempfile import gettempdir

from tests.local_r11_harness import LocalMember, LocalStore, LocalTrial, edit, offline, reply, tool
from tests.r11_contention import CHECK, crash_after_replace, crash_three_slots


class FileMember(LocalMember):
    def action(self, latest, obs):
        text = latest["text"]
        if self.name == "Pico":
            return reply(str(obs[-1]["exit_code"])) if obs else tool("run_tests")
        if "开发已完成" in text:
            return reply(CHECK, "Pico")
        field = re.search(r"仅把 (\w+) = 0 改成", text)
        if field:
            if not obs or "重读" in obs[-1].get("error", ""):
                return tool("read_file")
            if obs[-1]["name"] == "read_file":
                return edit(field[1] + " = 0", field[1] + " = 1")
            return reply(obs[-1]["revision"])
        if "read_file" in text:
            return reply(obs[-1]["content"]) if obs else tool("read_file")
        return reply("60 秒" if "工单-" in text else "已处理")


if __name__ == "__main__":
    targets = {f.__name__: f for f in (crash_after_replace, crash_three_slots)}
    folder = Path(sys.argv[1]).resolve(strict=True)
    if folder.parent != Path(gettempdir()).resolve() or not folder.name.startswith("orbit-r11-"):
        raise ValueError("只允许临时 R11 工程")
    with offline():
        targets[sys.argv[2]](folder / "project", folder / "jobs.db", LocalStore, FileMember, LocalTrial)
