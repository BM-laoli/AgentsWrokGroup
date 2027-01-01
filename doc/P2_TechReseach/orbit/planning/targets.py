"""Host-owned file scope, persisted alongside each planner request."""
import re

import demo
from ..project import _target


def file_scope(root, filename, filenames, dependencies):
    """Normalize the caller's paths before opening the scheduler transaction."""
    if filenames is None:
        if dependencies is not None:
            raise ValueError("文件依赖需要指定 filenames。")
        name = demo.FILE if filename is None else filename
        _target(root, name, False)
        return dict(filename=name)
    if filename is not None or not isinstance(filenames, (list, tuple)) or not filenames:
        raise ValueError("请单独使用非空的 filenames 列表指定工程文件。")

    paths = []
    for name in filenames:
        _target(root, name, False)
        paths.append(name.replace("\\", "/"))
    if len({p.casefold() for p in paths}) != len(paths):
        raise ValueError("工程文件列表存在重复路径。")

    def declared(name):
        if not isinstance(name, str) or name.replace("\\", "/") not in paths:
            raise ValueError("依赖路径必须在 filenames 范围内。")
        return name.replace("\\", "/")

    if dependencies is None:
        dependencies = {}
    if not isinstance(dependencies, dict):
        raise ValueError("文件依赖必须按目标文件列出前置文件。")
    edges = {}
    for name, inputs in dependencies.items():
        path = declared(name)
        if path in edges or not isinstance(inputs, (list, tuple)):
            raise ValueError("每个文件只能提供一份前置文件列表。")
        edges[path] = sorted(declared(p) for p in inputs)
        if path in edges[path] or len(edges[path]) != len(set(edges[path])):
            raise ValueError("前置文件不能重复或包含文件自身。")
    return dict(filenames=paths, dependencies=edges)


def target_for(rules, key):
    """A dynamic repair inherits its suspended test's target, never an agent path."""
    if "filenames" not in rules:
        return rules.get("filename", demo.FILE)
    repair = re.fullmatch(r"repair-(s\d+)-\d+", key)
    if repair:
        key = repair[1]
        if rules["kinds"].get(key) != "test":
            raise ValueError("返工缺少原测试节点。")
    if rules["kinds"].get(key) in ("summary", "analyze"):
        return demo.FILE  # No file tool is available to these nodes.
    name = rules["targets"].get(key)
    if name not in rules["filenames"]:
        raise ValueError("计划步骤缺少有效的目标文件。")
    return name
