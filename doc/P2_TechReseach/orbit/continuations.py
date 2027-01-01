"""Suspend a turn at the file boundary. No parked OS thread or model polling."""
from threading import Lock
from dataclasses import dataclass
from typing import Callable, Generator

import demo

from .locks import Ticket, dispatch
from .engineering import before_replace, revision
from .planning.report import python_changes


class _Suspend(BaseException):
    """Unwind just the unstarted file operation, leaving the generator intact."""


def _suspend(ticket):
    raise _Suspend(ticket)


@dataclass
class _Parked:
    agent: str
    steps: Generator
    operation: Callable
    ticket: Ticket | None


class Continuations:
    def __init__(self):
        self._guard = Lock()
        self._parked = {}

    def turn(self, job, member, timeline, credentials, publish, remaining, *, root, approval=None):
        run_id = job["id"]
        def intent(path, raw, data):
            event = dict(type="write_intent", agent=member.name, path=job["filename"] or path.name,
                         previous=revision(raw), expected=revision(data))
            if "edit_file" in member.required_tools and not member.private_reads and path.suffix.lower() == ".py":
                event["changes"] = python_changes(raw, data)
            publish(event)

        with self._guard:
            saved = self._parked.pop(run_id, None)
        if saved:
            steps, operation, ticket = saved.steps, saved.operation, saved.ticket
        else:
            steps = demo.turn_steps(member, timeline, credentials, publish, remaining, root,
                                    filename=job["filename"] or demo.FILE, approval=approval)
            ticket = None
            try:
                operation = next(steps)
            except StopIteration as done:
                return done.value
        try:
            while True:
                # The ticket applies to this one operation only. Leave the file
                # scope before injecting its result or calling the model again.
                with dispatch(run_id, _suspend, ticket, group=job["thread"], task=job["task_id"]), \
                        before_replace(intent):
                    result = operation()
                if ticket is not None:
                    # The target may have become invalid before entering hold().
                    # Discard an unused reservation as well as a timed-out one.
                    ticket.cancel()
                ticket = None
                try:
                    operation = steps.send(result)
                except StopIteration as done:
                    return done.value
        except _Suspend as signal:
            with self._guard:
                self._parked[run_id] = _Parked(job["agent"], steps, operation, signal.args[0])
            return None
        except BaseException:
            if ticket is not None:
                ticket.cancel()
            steps.close()
            raise

    def defer(self, agent):
        """Give up FIFO reservations only. The saved operation will request a fresh lock."""
        tickets = []
        with self._guard:
            for turn in self._parked.values():
                if (turn.agent == agent and turn.ticket is not None
                        and turn.ticket.state in ("waiting", "ready")):
                    tickets.append(turn.ticket)
                    turn.ticket = None
        # Cancellation can run other turns' callbacks. Never hold the guard here.
        for ticket in tickets:
            ticket.cancel()
        return bool(tickets)

    def arm(self, run_id, ready):
        with self._guard:
            saved = self._parked.get(run_id)
            ticket = saved.ticket if saved else None
        # A cancellation can win between committing waiting_lock and arming.
        if ticket is not None:
            ticket.arm(ready)
        elif saved:
            # Offline notification may have preceded the waiting_lock commit.
            ready()

    def ready(self, run_id=None):
        """The current ticket is authoritative, even after another wait in the same run."""
        with self._guard:
            ids = self._parked if run_id is None else (run_id,)
            return [key for key in ids if (turn := self._parked.get(key)) is not None
                    and (turn.ticket is None or turn.ticket.signal.is_set())]

    def cancel(self, run_id):
        with self._guard:
            saved = self._parked.pop(run_id, None)
        if saved:
            if saved.ticket is not None:
                saved.ticket.cancel()
            saved.steps.close()

    def close(self):
        with self._guard:
            ids = list(self._parked)
        for run_id in ids:
            self.cancel(run_id)
