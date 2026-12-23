"""Task rules and the merge, on plain values: no repo, no clock.

Run: python3 -m unittest discover tests
"""

import argparse
import copy
import json
import random
import unittest
from datetime import datetime, timezone

from support import load_module

gt = load_module()


def at(day):
    return f"2026-01-{day:02d}T00:00:00+00:00"


def task(**fields):
    t = gt.new_task("abc123", "title", "", [], at(1))
    for f, (value, day) in fields.items():
        gt.set_field(t, f, value, at(day))
    return gt.refresh(t)


def random_task(rng):
    t = task()
    for f in gt.FIELDS:
        gt.set_field(t, f, rng.choice("ab"), at(rng.randint(1, 3)))
    for tag in "pq":
        if rng.random() < 0.6:
            gt.set_member(t, "tags", tag, rng.random() < 0.5, at(rng.randint(1, 3)))
    for other in "xy":
        if rng.random() < 0.4:
            gt.set_member(t, "after", other, rng.random() < 0.5, at(rng.randint(1, 3)))
    t["_meta"]["deleted"] = rng.choice([None, at(1), at(2), at(3)])
    t["created"] = at(rng.randint(1, 3))
    return gt.refresh(t)


class MergeTest(unittest.TestCase):
    def test_commutative_associative_idempotent(self):
        rng = random.Random(1)
        merge = lambda a, b, base=None: gt.merge_task(a, b, base).task
        for _ in range(1000):
            a, b, c = (random_task(rng) for _ in range(3))
            self.assertEqual(merge(a, b), merge(b, a))
            self.assertEqual(merge(merge(a, b), c), merge(a, merge(b, c)))
            self.assertEqual(merge(a, a), a)
            self.assertEqual(merge(a, b, c), merge(a, b))  # base only reports

    def test_different_fields_both_survive_without_a_conflict(self):
        m = gt.merge_task(task(title=("new", 2)), task(status=("done", 3)), task())
        self.assertEqual((m.task["title"], m.task["status"]), ("new", "done"))
        self.assertEqual((m.took, m.lost_local, m.lost_remote), (("status",), (), ()))

    def test_same_field_reports_the_losing_side(self):
        early, late = task(title=("early", 2)), task(title=("late", 3))
        self.assertEqual(gt.merge_task(early, late, task()).lost_local, ("title",))
        self.assertEqual(gt.merge_task(late, early, task()).lost_remote, ("title",))

    def test_deletion_against_an_edit(self):
        base, dead, edited = task(), task(), task(title=("new", 3))
        gt.delete(dead, at(2))
        m = gt.merge_task(edited, dead, base)
        self.assertFalse(gt.is_deleted(m.task))
        self.assertEqual(m.lost_remote, ("deletion",))
        gt.delete(dead, at(4))
        m = gt.merge_task(edited, dead, base)
        self.assertTrue(gt.is_deleted(m.task))
        self.assertEqual((m.took, m.lost_local), (("deletion",), ("edits",)))
        m = gt.merge_task(base, dead, base)
        self.assertEqual((m.took, m.lost_local), (("deletion",), ()))


class TaskTest(unittest.TestCase):
    def test_changes_outrank_a_stamp_from_the_future(self):
        t = task(status=("open", 20))
        gt.delete(t, at(2))
        self.assertTrue(gt.is_deleted(t))
        gt.restore(t, at(2))
        self.assertFalse(gt.is_deleted(t))
        before = copy.deepcopy(t)
        gt.edit(t, at(2), {"title": "new"})
        self.assertEqual(gt.merge_task(t, before).task["title"], "new")

    def test_restore_beats_a_tombstone_held_elsewhere(self):
        t = task()
        gt.delete(t, at(2))
        elsewhere = copy.deepcopy(t)
        gt.restore(t, at(3))
        self.assertFalse(gt.is_deleted(gt.merge_task(t, elsewhere).task))

    def test_purgeable(self):
        cutoff = datetime(2026, 1, 10, tzinfo=timezone.utc)
        t = task()
        self.assertFalse(gt.purgeable(t, cutoff))
        gt.delete(t, at(5))
        self.assertTrue(gt.purgeable(t, cutoff))
        gt.restore(t, at(6))
        gt.delete(t, at(15))
        self.assertFalse(gt.purgeable(t, cutoff))

    def test_revert_restores_the_visible_content(self):
        rng = random.Random(2)
        for _ in range(300):
            t, old = random_task(rng), random_task(rng)
            gt.revert(t, old, at(9))
            self.assertEqual(gt.content(t), gt.content(old))

    def test_parse(self):
        self.assertEqual(gt.parse_title(" ok "), "ok")
        self.assertRaises(argparse.ArgumentTypeError, gt.parse_title, "a\nb")
        old = gt.parse_task(json.dumps({"title": "x", "tags": ["t"], "updated": at(1)}).encode())
        self.assertEqual((old["_meta"]["v"], gt.field_ts(old, "title")), (2, at(1)))
        for bad in (b"{", b"\xff", b"[]", b'{"_meta": {"v": 4}}'):
            self.assertRaises(gt.Unreadable, gt.parse_task, bad)

    def test_partial_body_edits(self):
        self.assertEqual(gt.replace_once("- [ ] a\n- [ ] b", "- [ ] b", "- [x] b"), "- [ ] a\n- [x] b")
        self.assertEqual(gt.replace_once("abc", "b", ""), "ac")
        for body, old in (("abc", "z"), ("aa", "a"), ("aaa", "aa"), ("abc", ""), ("", "a")):
            self.assertRaises(gt.CannotEdit, gt.replace_once, body, old, "x")
        self.assertEqual(gt.append_text("", "x"), "x")
        self.assertEqual(gt.append_text("a", "x"), "a\nx")
        self.assertEqual(gt.append_text("a\n", "x"), "a\nx")
        self.assertRaises(gt.CannotEdit, gt.append_text, "a", "")

    def test_body_footer(self):
        cut = f"\n{gt.SCISSORS}\n# help\n"
        self.assertEqual(gt.strip_footer("# a\nb\n" + cut), "# a\nb")
        self.assertEqual(gt.strip_footer(f"x\n{gt.SCISSORS}\ny" + cut), f"x\n{gt.SCISSORS}\ny")
        self.assertEqual(gt.strip_footer(cut), "")


class DependencyTest(unittest.TestCase):
    def tasks(self, **waits_for):
        return {
            tid: gt.new_task(tid, tid, "", [], at(1), after)
            for tid, after in waits_for.items()
        }

    def test_only_unfinished_tasks_hold_others_up(self):
        ts = self.tasks(a=[], b=[], c=[], d=["a", "b", "c", "purged", "odd"])
        gt.edit(ts["a"], at(2), {"status": "done"})
        gt.delete(ts["b"], at(2))
        self.assertEqual(gt.waits(ts, {"odd": "why"}), {"c": [], "d": ["c", "odd"]})

    def test_a_loop_is_found_and_what_merely_waits_for_it_is_not_in_it(self):
        waiting = gt.waits(self.tasks(a=["b"], b=["a"], c=["a"], d=[]))
        self.assertEqual([gt.in_loop(x, waiting) for x in "abcd"], [True, True, False, False])

    def test_only_a_task_with_dependencies_needs_the_new_schema(self):
        t = self.tasks(a=[])["a"]
        self.assertEqual(t["_meta"]["v"], 2)
        self.assertNotIn("after", gt.dump_task(t))
        gt.edit(t, at(2), after=["b"])
        self.assertEqual((t["after"], t["_meta"]["v"]), (["b"], 3))
        # the tombstone has to survive merges, so it stays on the new schema
        gt.edit(t, at(3), not_after=["b"])
        self.assertEqual((t["after"], t["_meta"]["v"]), ([], 3))

    def test_dependencies_added_on_both_sides_survive(self):
        one, two = task(), task()
        gt.edit(one, at(2), after=["x"])
        gt.edit(two, at(3), after=["y"])
        m = gt.merge_task(one, two, task())
        self.assertEqual((m.task["after"], m.took), (["x", "y"], ("dependency y",)))
        self.assertEqual((m.lost_local, m.lost_remote), ((), ()))


class MarkdownTest(unittest.TestCase):
    def test_a_body_cannot_break_the_document(self):
        t = gt.new_task("abc123", "use <id> in a_b", "## Why\n\n```\nopen", ["bug"], at(1))
        self.assertEqual(
            gt.markdown([("abc123", t)], {"abc123": ["fff000"]}),
            "# Tasks\n\n## Open\n\n### use \\<id> in a\\_b\n\n"
            "`abc123` · #bug · waits for fff000\n\n"
            "> ## Why\n>\n> ```\n> open",
        )


if __name__ == "__main__":
    unittest.main()
