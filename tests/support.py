"""Shared by the tests: the script as a module, and a throwaway repo."""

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
            "NO_COLOR": "1",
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

    def ok(self, *args, cwd=None):
        p = self.task(*args, cwd=cwd)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout

    def shown(self, tid, cwd=None):
        return json.loads(self.ok("show", tid, "--json", cwd=cwd))

    def put_raw(self, tid, data, cwd=None):
        """Store a blob git-task itself would not write."""
        run = lambda *a, i=None: subprocess.run(
            ["git", *a], cwd=cwd or self.repo, env=self._env, input=i,
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        head = run("rev-parse", "refs/tasks/index")
        blob = run("hash-object", "-w", "--stdin", i=data)
        tree = run("mktree", i=f"{run('ls-tree', head)}\n100644 blob {blob}\t{tid}.json\n")
        commit = run("commit-tree", tree, "-p", head, "-m", "raw")
        run("update-ref", "refs/tasks/index", commit)
        return blob
