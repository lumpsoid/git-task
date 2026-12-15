"""Store integrity: no write may silently drop a task.

Run: python3 -m unittest discover tests
"""

import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "git-task"


def load_module():
    loader = importlib.machinery.SourceFileLoader("git_task", str(SCRIPT))
    spec = importlib.util.spec_from_loader("git_task", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class RepoTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self._tmp.name)
        self.sub = self.repo / "sub" / "deeper"
        self.sub.mkdir(parents=True)
        env = {
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
        }
        self._env = {**os.environ, **env}
        self._old_env = os.environ.copy()
        os.environ.update(env)
        self.git("init", "-q")
        self.git("commit", "-q", "--allow-empty", "-m", "init")

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._old_env)
        self._tmp.cleanup()

    def git(self, *args, cwd=None):
        return subprocess.run(
            ["git", *args], cwd=cwd or self.repo, env=self._env,
            capture_output=True, text=True, check=True,
        ).stdout

    def task(self, *args, cwd=None):
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args], cwd=cwd or self.repo,
            env=self._env, capture_output=True, text=True,
        )

    def add(self, title, cwd=None):
        p = self.task("add", title, "--json", cwd=cwd)
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)["id"]

    def stored_ids(self):
        names = self.git("ls-tree", "--full-tree", "--name-only", "refs/tasks/index")
        return {n[:-5] for n in names.split()}


class StoreTest(RepoTest):
    def test_add_from_subdirectory_keeps_existing_tasks(self):
        first = self.add("from the root")
        second = self.add("from a subdirectory", cwd=self.sub)
        self.assertEqual(self.stored_ids(), {first, second})

    def test_list_from_subdirectory_sees_every_task(self):
        tid = self.add("from the root")
        p = self.task("list", "--json", cwd=self.sub)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual([t["id"] for t in json.loads(p.stdout)], [tid])

    def test_write_that_drops_a_task_is_refused(self):
        keep, lose = self.add("keep"), self.add("lose")
        head = self.git("rev-parse", "refs/tasks/index").strip()
        mod = load_module()
        cwd = os.getcwd()
        os.chdir(self.repo)
        try:
            tasks = mod.read_tree()
            del tasks[lose]
            with self.assertRaises(SystemExit):
                mod.write_tree(tasks, "drop one", head)
        finally:
            os.chdir(cwd)
        self.assertEqual(self.git("rev-parse", "refs/tasks/index").strip(), head)
        self.assertEqual(self.stored_ids(), {keep, lose})

    def test_rm_tombstones_and_gc_still_purges(self):
        keep, gone = self.add("keep"), self.add("gone")
        self.assertEqual(self.task("rm", gone).returncode, 0)
        self.assertEqual(self.stored_ids(), {keep, gone})
        p = self.task("gc", "--older-than", "-1")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.stored_ids(), {keep})


class BodyFileTest(RepoTest):
    BODY = "line one\n\n$(not expanded) `nor this`\n"

    def body_of(self, tid):
        p = self.task("show", tid, "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)["body"]

    def test_add_reads_body_from_file_relative_to_cwd(self):
        (self.sub / "body.md").write_text(self.BODY)
        p = self.task("add", "t", "-F", "body.md", "--json", cwd=self.sub)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.body_of(json.loads(p.stdout)["id"]), self.BODY.rstrip("\n"))

    def test_edit_reads_body_from_stdin(self):
        tid = self.add("t")
        p = subprocess.run(
            [sys.executable, str(SCRIPT), "edit", tid, "--body-file", "-"],
            cwd=self.repo, env=self._env, input=self.BODY,
            capture_output=True, text=True,
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.body_of(tid), self.BODY.rstrip("\n"))

    def test_missing_file_writes_nothing(self):
        tid = self.add("t")
        p = self.task("edit", tid, "-F", "nope.md")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("nope.md", p.stderr)
        self.assertEqual(self.stored_ids(), {tid})
        self.assertEqual(self.body_of(tid), "")

    def test_body_and_body_file_are_exclusive(self):
        (self.repo / "b").write_text("x")
        p = self.task("add", "t", "-b", "y", "-F", "b")
        self.assertNotEqual(p.returncode, 0)


if __name__ == "__main__":
    unittest.main()
