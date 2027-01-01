"""Synchronous group mentions. A reply stays in the originating thread."""

import re
from collections import Counter, deque
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Message:
    id: int
    sender: str
    text: str
    thread: str
    targets: tuple[str, ...]
    data: dict = field(default_factory=dict)


class Bus:
    def __init__(self, members, user, limit=12, *, directed=False):
        self.members = set(members)
        if user not in self.members:
            raise ValueError(f"用户不在群内: {user}")
        if not isinstance(limit, int) or limit < 1:
            raise ValueError("自动回复上限必须为正整数")
        self.user = user
        self.directed = directed
        self.limit = limit
        self.history: list[Message] = []
        self._pending = deque()
        self.on_message = None

    def send(self, sender, text, *, thread="pet", data=None) -> Message:
        if sender not in self.members:
            raise ValueError(f"发件人不在群内: {sender}")
        # Keep mention order and avoid interpreting an email address as a recipient.
        # The model's destination is separate from its prose. Quoted mentions
        # in the message body must not start another branch.
        address = text.partition(" ")[0] if self.directed else text
        names = re.findall(r"(?<![a-zA-Z0-9_.+-])[@＠]([\w-]+)", address)
        targets = tuple(dict.fromkeys(names))
        for name in targets:
            if name not in self.members:
                raise ValueError(f"未知群成员: @{name}")
            if name == sender:
                raise ValueError(f"不能 @ 自己: {name}")
        msg = Message(len(self.history) + 1, sender, text, thread, targets, dict(data or {}))
        self.history.append(msg)
        if self.on_message:
            self.on_message(msg)
        self._pending.extend((name, msg) for name in targets if name != self.user)
        return msg

    def run(self, handlers) -> None:
        """Drain mentions in order. Handlers return None or a (text, data) pair."""
        replies = Counter()
        while self._pending:
            name, msg = self._pending.popleft()
            if replies[msg.thread] >= self.limit:
                self._pending = deque(p for p in self._pending if p[1].thread != msg.thread)
                raise RuntimeError(f"{msg.thread} 自动回复达到上限 {self.limit}")
            if name not in handlers:
                raise ValueError(f"未注册处理函数: {name}")
            reply = handlers[name](msg)
            if reply is not None:
                text, data = reply
                self.send(name, text, thread=msg.thread, data=data)
                replies[msg.thread] += 1
