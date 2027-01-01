import json
import unittest

from orbit.context import select_history, select_memory


def entry(key, text, revision):
    return dict(key=key, text=text, author="林一", revision=revision)


def size(group, project):
    snapshot = dict(group=group, project=project)
    return len(json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")))


class MemoryTests(unittest.TestCase):
    def test_relevance_then_revision(self):
        rows = [entry("日程", "明天", 4), entry("环境", "使用 Docker", 3),
                entry("步骤", "先做回滚演练", 2), entry("交付格式", "纯文本", 1)]
        result = select_memory(rows, [], "请按交付格式记录 docker 回滚结果")
        self.assertEqual(result, dict(group=[rows[3], rows[1], rows[2], rows[0]], project=[]))

    def test_one_slot_prefers_newer_then_group(self):
        g = entry("部署", "甲", 1)
        p = entry("部署", "乙", 2)
        limit = size([g], [])
        self.assertEqual(select_memory([g], [p], "部署", limit=limit), dict(group=[], project=[p]))
        p["revision"] = 1
        self.assertEqual(select_memory([g], [p], "部署", limit=limit), dict(group=[g], project=[]))

    def test_both_matching_scopes_get_space(self):
        group = [entry("验收表", "甲", 5), entry("验收人", "乙", 4)]
        project = [entry("规范", "验收", 1)]
        limit = size(group, [])
        expected = dict(group=group[:1], project=project)
        self.assertEqual(select_memory(group, project, "验收", limit=limit), expected)
        unrelated = [entry("日程", "开会", 7)]
        self.assertEqual(select_memory(group, unrelated, "验收", limit=limit)["group"], group)

        # Even the best match fits alone, but the smaller pair covers both scopes.
        large = entry("验收", "长" * 80, 6)
        limit = size([large], [])
        self.assertEqual(select_memory([large, *group], project, "验收", limit=limit), expected)

    def test_exact_json_budget_and_whole_entries(self):
        rows = [entry('a"b', "汉字\n\\🚀", 2), entry("c", "\t规则", 1)]
        limit = size(rows, [])
        self.assertEqual(select_memory(rows, [], "", limit=limit)["group"], rows)
        self.assertEqual(select_memory(rows, [], "", limit=limit - 1)["group"], rows[:1])
        many = [entry("超长", "大" * 3000, 99)]
        many.extend(entry(str(i), "中" * 200, i) for i in range(63, 0, -1))
        result = select_memory(many, [], "超长")
        self.assertLessEqual(size(**result), 3000)
        self.assertEqual(result["group"], many[1:1 + len(result["group"])])
        self.assertTrue(result["group"])

    def test_only_typed_fields_survive(self):
        good = entry("名称", "原文", 7)
        rows = [None, {}, dict(good, revision=True), dict(good, revision="7"),
                dict(good, key=9), dict(good, text=["secret"]), dict(good, author={}),
                dict(good, system="secret")]
        self.assertEqual(select_memory(rows, None, {}), dict(group=[good], project=[]))
        self.assertIn("system", rows[-1])


def message(text, agent="林一", **extra):
    return dict(type="message", agent=agent, text=text, **extra)


class HistoryTests(unittest.TestCase):
    def test_only_actual_messages_and_oversize_trigger(self):
        trigger = "  @Byte\n" + "原文" * 8000 + "\n "
        noise = [dict(type=kind, agent="Byte", text="secret")
                 for kind in ("system", "tool", "engineering", "file", "assignment", "mcp", "skill")]
        noise.extend([None, {}, message({}), message("secret", agent=[])])
        self.assertEqual(select_history(noise), [])
        timeline = [message("旧", current_task=True), message(trigger, system="secret"), *noise]
        self.assertEqual(select_history(timeline), [dict(sender="林一", text=trigger)])

    def test_task_priority_and_public_deduplication_in_timeline_order(self):
        task = message("继续", current_task=True)
        rows = [message("继续"), task, message("旧"), message("保留"), message("旧"),
                task, message("旧", "Byte"), message("触发")]
        result = select_history(rows)
        self.assertEqual([r["text"] for r in result], ["继续", "保留", "旧", "继续", "旧", "触发"])
        self.assertEqual([r["text"] for r in select_history(rows, max_messages=3)],
                         ["继续", "继续", "触发"])
        self.assertEqual(select_history(rows, limit=12), select_history(rows, max_messages=3))
        self.assertEqual(select_history(rows, max_messages=0), [])

    def test_extractive_shortening_includes_sender_and_marker_in_budget(self):
        old = "开头" + "中" * 9000 + "结尾"
        rows = [message(old, "Byte"), message("触发")]
        result = select_history(rows, limit=80)
        self.assertEqual(result, select_history(rows, limit=80))
        self.assertEqual(sum(len(r["sender"]) + len(r["text"]) for r in result), 80)
        head, tail = result[0]["text"].split("\n…[中间已省略]…\n")
        self.assertTrue(head and tail and old.startswith(head) and old.endswith(tail))
        self.assertEqual(rows[0]["text"], old)
        self.assertLess(len(select_history(rows)[0]["text"]), len(old))

    def test_recent_distinct_messages(self):
        rows = [message(str(i)) for i in range(40)]
        self.assertEqual([r["text"] for r in select_history(rows)], [str(i) for i in range(10, 40)])
        long_rows = [message(f"{i} " + "旧" * 600, "Byte") for i in range(40)]
        result = select_history(long_rows + [message("触发")])
        self.assertTrue(1 < len(result) < 30)
        self.assertTrue(result[-2]["text"].startswith("39 "))
        self.assertLessEqual(sum(len(r["sender"]) + len(r["text"]) for r in result), 14000)
