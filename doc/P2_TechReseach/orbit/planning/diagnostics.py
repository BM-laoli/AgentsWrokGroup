"""Bounded feedback from the host's verbose unittest report."""
import re


_CASE = re.compile(r"(FAIL|ERROR): (test_[A-Za-z0-9_]{1,40}) \([A-Za-z0-9_.]{1,100}\.\2\)")
_ITEM = r"(?:None|-?[0-9]{1,10}(?:\.[0-9]{1,16})?(?:e[+-][0-9]{1,3})?)"
_VALUE = rf"{_ITEM}|\({_ITEM}(?:,|(?:, ?{_ITEM}){{1,3}})\)"
_DIFF = re.compile(rf"AssertionError: (?:Tuples differ: )?({_VALUE}) != ({_VALUE})")


def failure_details(output: str) -> str:
    """Keep at most four lines of under 80 characters, without copying arbitrary text."""
    details = {}
    pending = None
    for line in output.splitlines():
        if line.startswith("  ") or line in ("-" * 70, "Traceback (most recent call last):"):
            continue
        if header := _CASE.fullmatch(line):
            if len(details) == 4:
                break
            kind, name = header.groups()
            details.setdefault(name, name)
            pending = name if kind == "FAIL" else None
        elif pending:
            # pet_suite.check calls assertEqual((remaining, deadline), expected).
            if diff := _DIFF.fullmatch(line):
                detail = f"{pending} 实际 {diff[1]}，期望 {diff[2]}"
                if len(detail) < 80:
                    details[pending] = detail
            pending = None
    return "\n".join(details.values())
