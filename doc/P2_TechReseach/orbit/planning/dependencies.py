"""Link host-declared file dependencies without moving the original stage boundaries."""
from dataclasses import replace
from graphlib import CycleError, TopologicalSorter

from .decompose import Step


def _order(graph):
    try:
        return list(TopologicalSorter(graph).static_order())
    except CycleError as exc:
        raise ValueError("循环依赖 " + " → ".join(exc.args[1])) from None


def link_files(steps: list[Step], dependencies: dict[str, list[str]] | None = None) -> list[Step]:
    dependencies = dependencies or {}
    rank = {path: i for i, path in enumerate(_order(dependencies))}
    graph = {step.key: step.after for step in steps}
    stage = {}
    for key in _order(graph):
        stage[key] = 1 + max((stage[p] for p in graph[key]), default=-1)

    # Freeze stages before linking so a later test cannot block an earlier edit.
    targets = {step.filename for step in steps if step.filename}
    history, linked, ancestors = {}, {}, {}
    for step in sorted(steps, key=lambda s: (stage[s.key], rank.get(s.filename, -1))):
        path = step.filename
        after = list(step.after)
        seen = set(after).union(*(ancestors[p] for p in after))
        for source in [*dependencies.get(path, ()), path]:
            if source != path and source in targets and source not in history:
                raise ValueError(f"文件依赖与步骤顺序冲突：{path} 依赖 {source}")
            for prev in reversed(history.get(source, ())):
                if source == path and "edit" not in (step.kind, prev.kind):
                    continue
                if prev.key not in seen:
                    after.append(prev.key)
                    seen.add(prev.key)
                    seen.update(ancestors[prev.key])
        ancestors[step.key] = seen
        linked[step.key] = replace(step, after=tuple(after))
        if path:
            history.setdefault(path, []).append(step)
    return [linked[step.key] for step in steps]
