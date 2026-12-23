"""Store integrity: no write may silently drop a task or what the user typed.

Run: python3 -m unittest discover tests
"""

import json
import os
import pty
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

from support import SCRIPT, RepoTest, load_module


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
            store = mod.read_store()
            del store.tasks[lose]
            with self.assertRaises(SystemExit):
                mod.write_store(store, store.tasks, "drop one")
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


class ConcurrentWriteTest(RepoTest):
    def run_together(self, *commands):
        ps = [
            subprocess.Popen(
                [sys.executable, str(SCRIPT), *args], cwd=self.repo, env=self._env,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            for args in commands
        ]
        for p in ps:
            _, err = p.communicate()
            self.assertEqual((p.returncode, err), (0, ""))

    def test_parallel_adds_all_land(self):
        titles = [f"t{i}" for i in range(10)]
        self.run_together(*(("add", t, "--no-edit") for t in titles))
        stored = json.loads(self.ok("list", "--json"))
        self.assertEqual(sorted(t["title"] for t in stored), titles)

    def test_parallel_changes_to_one_task_all_land(self):
        tid = self.add("t")
        self.run_together(
            ("start", tid), ("edit", tid, "--title", "new"),
            *(("edit", tid, "-t", f"tag{i}") for i in range(5)),
        )
        t = self.shown(tid)
        self.assertEqual((t["title"], t["status"], len(t["tags"])), ("new", "doing", 5))

    def test_parallel_partial_body_edits_all_land(self):
        tid = json.loads(self.ok("add", "t", "-b", "- [ ] a\n- [ ] b", "--json"))["id"]
        self.run_together(
            ("edit", tid, "--replace", "- [ ] a", "- [x] a"),
            ("edit", tid, "--replace", "- [ ] b", "- [x] b"),
            *(("edit", tid, "--append", f"- log {i}") for i in range(4)),
        )
        lines = self.shown(tid)["body"].splitlines()
        self.assertEqual(lines[:2], ["- [x] a", "- [x] b"])
        self.assertEqual(sorted(lines[2:]), [f"- log {i}" for i in range(4)])

    def test_a_ref_that_stays_locked_is_reported_and_nothing_is_written(self):
        tid = self.add("t")
        (self.repo / ".git/refs/tasks/index.lock").touch()
        code = (
            "import sys; sys.path.insert(0, sys.argv.pop(1)); import support\n"
            "m = support.load_module(); m.RETRY_SECONDS = 0; m.main()"
        )
        p = subprocess.run(
            [sys.executable, "-c", code, str(SCRIPT.parent / "tests"), "done", tid],
            cwd=self.repo, env=self._env, capture_output=True, text=True,
        )
        self.assertEqual((p.returncode, p.stdout), (1, ""))
        self.assertIn("nothing was written", p.stderr)
        self.assertEqual(self.shown(tid)["status"], "open")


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


class PartialBodyTest(RepoTest):
    def setUp(self):
        super().setUp()
        self.tid = json.loads(self.ok("add", "t", "-b", "one\ntwo", "--json"))["id"]

    def refused(self, *args):
        head = self.git("rev-parse", "refs/tasks/index")
        p = self.task("edit", self.tid, *args)
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(self.git("rev-parse", "refs/tasks/index"), head)
        return p.stderr

    def test_replace_and_append_in_one_change(self):
        (self.repo / "log").write_text("four\n")
        self.ok("edit", self.tid, "--replace", "one", "1", "--replace", "two", "2", "--append", "3")
        self.ok("edit", self.tid, "--append-file", "log")
        self.assertEqual(self.shown(self.tid)["body"], "1\n2\n3\nfour")
        self.ok("undo", self.tid)
        self.ok("undo", self.tid)
        self.assertEqual(self.shown(self.tid)["body"], "one\ntwo")

    def test_an_edit_that_does_not_apply_writes_nothing(self):
        self.assertIn("not found", self.refused("--title", "x", "--replace", "zzz", "y"))
        self.assertIn("more than once", self.refused("--replace", "o", "0"))
        self.refused("--append", "x", "--body", "y")
        self.refused("--replace", "one", "x", "-F", "nope")

    def test_if_body_refuses_a_rewrite_of_a_body_that_changed(self):
        seen = self.shown(self.tid)["body_hash"]
        self.ok("start", self.tid)  # other changes to the task do not matter
        self.ok("edit", self.tid, "--body", "A", "--if-body", seen)
        self.assertIn("read it again", self.refused("--body", "B", "--if-body", seen))
        self.assertEqual(self.shown(self.tid)["body"], "A")


class UnreadableTest(RepoTest):
    def test_local_write_carries_an_unreadable_blob_through(self):
        first = self.add("first")
        blob = self.put_raw("badbad", "{")
        p = self.task("add", "second", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("badbad", p.stderr)
        self.assertEqual(self.stored_ids(), {first, "badbad", json.loads(p.stdout)["id"]})
        self.assertEqual(self.git("rev-parse", "refs/tasks/index:badbad.json").strip(), blob)

    def test_newer_schema_is_neither_shown_nor_rewritten(self):
        self.add("first")
        blob = self.put_raw("aaaaaa", '{"title": "x", "_meta": {"v": 4}}')
        self.assertNotIn("aaaaaa", self.ok("list", "-a"))
        self.add("second")
        self.assertEqual(self.git("rev-parse", "refs/tasks/index:aaaaaa.json").strip(), blob)

    def test_merge_driver_refuses_corrupt_ours(self):
        ours, theirs = self.repo / "ours", self.repo / "theirs"
        ours.write_text("{corrupt")
        theirs.write_text('{"id": "a", "title": "t"}')
        p = self.task("merge-driver", str(ours), str(ours), str(theirs))
        self.assertEqual(p.returncode, 1)
        self.assertEqual(ours.read_text(), "{corrupt")


class EditorTest(RepoTest):
    def edit_in_tty(self, script, *args):
        """Run a command at a terminal, with `script` as the user's editor."""
        editor = self.repo / "editor.sh"
        editor.write_text(f"#!/bin/sh\n{script}\n")
        editor.chmod(0o755)
        pid, fd = pty.fork()
        if pid == 0:
            os.chdir(self.repo)
            env = {**self._env, "GIT_EDITOR": str(editor)}
            os.execve(sys.executable, [sys.executable, str(SCRIPT), *args], env)
        out = b""
        try:
            while True:
                chunk = os.read(fd, 4096)
                if not chunk:
                    break
                out += chunk
        except OSError:  # Linux reports the closed terminal this way
            pass
        os.close(fd)
        return os.waitpid(pid, 0)[1], out.decode()

    def kept(self):
        return [p.read_text() for p in (self.repo / ".git").glob("TASK_EDITMSG.*")]

    def test_saving_unchanged_keeps_the_whole_body(self):
        body = "  indented\n# Heading\ntext\n#123 ref"
        tid = json.loads(self.ok("add", "t", "-b", body, "--json"))["id"]
        rc, out = self.edit_in_tty("true", "edit", tid, "--body")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.shown(tid)["body"], body)
        self.assertEqual(self.kept(), [])

    def test_empty_file_means_no_body(self):
        rc, out = self.edit_in_tty("true", "add", "t")
        self.assertEqual(rc, 0, out)
        self.assertEqual(json.loads(self.ok("list", "--json"))[0]["body"], "")

    def test_a_write_while_the_editor_is_open_does_not_reject_the_text(self):
        tid = self.add("t")
        other = f"{sys.executable} {SCRIPT} add other --no-edit >/dev/null"
        for args in (("add", "mine"), ("edit", tid, "--body")):
            rc, out = self.edit_in_tty(f"echo prose > \"$1\"\n{other}", *args)
            self.assertEqual(rc, 0, out)
        self.assertEqual(self.shown(tid)["body"], "prose")
        titles = sorted(t["title"] for t in json.loads(self.ok("list", "--json")))
        self.assertEqual(titles, ["mine", "other", "other", "t"])

    def test_text_is_kept_when_the_body_changed_meanwhile(self):
        tid = self.add("t")
        other = f"{sys.executable} {SCRIPT} edit {tid} --body theirs >/dev/null"
        rc, out = self.edit_in_tty(f"echo mine > \"$1\"\n{other}", "edit", tid, "--body")
        self.assertNotEqual(rc, 0)
        self.assertIn("TASK_EDITMSG.", out)
        self.assertEqual(self.kept(), ["mine\n"])
        self.assertEqual(self.shown(tid)["body"], "theirs")

    def test_failing_editor_writes_nothing_and_leaves_no_litter(self):
        rc, _ = self.edit_in_tty("exit 1", "add", "t")
        self.assertNotEqual(rc, 0)
        self.assertEqual(self.kept(), [])
        self.assertEqual(json.loads(self.ok("list", "--json")), [])


class CommandTest(RepoTest):
    def test_bad_titles_are_refused(self):
        tid = self.add("t")
        for title in ("", "  ", "a\nb"):
            self.assertNotEqual(self.task("add", title, "--no-edit").returncode, 0)
            self.assertNotEqual(self.task("edit", tid, "--title", title).returncode, 0)
        self.assertEqual(self.shown(tid)["title"], "t")

    def test_status_commands_and_default_list(self):
        a, b, c = self.add("a"), self.add("b"), self.add("c")
        self.ok("start", b)
        self.ok("done", c)
        self.assertEqual([t["id"] for t in json.loads(self.ok("list", "--json"))], [b, a])
        self.ok("reopen", c)
        self.assertEqual(self.shown(c)["status"], "open")

    def test_log_of_one_task(self):
        a, b = self.add("a"), self.add("b")
        self.ok("done", a)
        self.ok("rm", a)
        subjects = lambda *args: [
            ln.split(" ", 2)[2] for ln in self.ok("log", *args, cwd=self.sub).splitlines()
        ]
        self.assertEqual(
            subjects(a[:5]), [f"task: remove {a} a", f"task: done {a} a", f"task: add {a} a"]
        )
        self.assertEqual(subjects(a, "-n", "1"), [f"task: remove {a} a"])
        self.assertEqual(len(subjects()), 4)
        self.assertEqual(self.task("log", "zzz").returncode, 1)

    def test_list_filters_combine(self):
        def add(title, body, *tags):
            args = [x for t in tags for x in ("-t", t)]
            return json.loads(self.ok("add", title, "-b", body, *args, "--json"))["id"]

        a = add("Parser panic", "", "bug", "core")
        b = add("other", "see the PARSER", "bug")
        c = add("parser docs", "", "docs")
        self.ok("done", c)
        ids = lambda *args: [t["id"] for t in json.loads(self.ok("list", "--json", *args))]
        self.assertEqual(ids("--grep", "parser"), [a, b])
        self.assertEqual(ids("--grep", "parser", "-a"), [a, b, c])
        self.assertEqual(ids("-t", "bug", "-t", "core"), [a])
        self.assertEqual(ids("--not-tag", "core", "-a"), [b, c])
        self.assertEqual(ids("--not-tag", "core", "--not-tag", "docs", "-a"), [b])
        self.assertEqual(ids("-t", "bug", "--not-tag", "core"), [b])
        self.assertEqual(ids("--grep", "parser", "-n", "1"), [a])
        self.assertEqual(ids("--grep", "p.rser"), [])
        self.assertEqual(self.task("list", "-n", "0").returncode, 2)

    def test_list_without_bodies(self):
        self.ok("add", "t", "-b", "long")
        full, light = (json.loads(self.ok("list", "--json", *x))[0] for x in ((), ("--no-body",)))
        self.assertEqual(full.pop("body"), "long")
        self.assertEqual(light, full)

    def test_undo_walks_back_through_every_change(self):
        tid = self.add("one")
        self.ok("edit", tid, "--title", "two", "-t", "x")
        self.ok("done", tid)
        self.add("unrelated")
        self.ok("rm", tid)
        see = lambda: tuple(self.shown(tid)[k] for k in ("title", "status", "tags", "deleted"))
        for want in (
            ("two", "done", ["x"], False),
            ("two", "open", ["x"], False),
            ("one", "open", [], False),
            ("one", "open", [], True),  # undoing the add
        ):
            self.ok("undo", tid)
            self.assertEqual(see(), want)
        self.assertNotEqual(self.task("undo", tid).returncode, 0)

    def test_undo_after_an_undo_and_a_new_edit(self):
        tid = self.add("one")
        self.ok("edit", tid, "--title", "two")
        self.ok("undo", tid)
        self.ok("edit", tid, "--title", "three")
        self.ok("edit", tid, "--title", "three")  # moves timestamps only
        self.ok("undo", tid)
        self.assertEqual(self.shown(tid)["title"], "one")
        self.ok("undo", tid)
        self.assertTrue(self.shown(tid)["deleted"])


class DependencyTest(RepoTest):
    def setUp(self):
        super().setUp()
        self.a, self.b = self.add("first"), self.add("second")
        self.ok("edit", self.b, "--after", self.a[:5])

    def startable(self):
        return [t["id"] for t in json.loads(self.ok("list", "--startable", "--json"))]

    def test_startable_follows_what_a_task_waits_for(self):
        self.assertEqual(self.shown(self.b)["after"], [self.a])
        self.assertEqual(self.startable(), [self.a])
        self.assertIn(f"waits for {self.a}", self.ok("list"))
        self.assertIn("first", self.ok("show", self.b))
        self.ok("start", self.a)
        self.assertEqual(self.startable(), [])
        self.ok("done", self.a)
        self.assertEqual(self.startable(), [self.b])
        self.assertEqual(self.task("list", "--startable", "-a").returncode, 2)

    def test_a_removed_task_holds_nothing_up_and_can_still_be_dropped(self):
        self.ok("rm", self.a)
        self.assertEqual(self.startable(), [self.b])
        self.ok("gc", "--older-than", "0")
        self.assertIn("not in this store", self.ok("show", self.b))
        self.ok("edit", self.b, "--not-after", self.a[:5])
        self.assertEqual(self.shown(self.b)["after"], [])

    def test_a_loop_is_refused(self):
        c = json.loads(self.ok("add", "third", "--after", self.b, "--json"))["id"]
        for tid in (self.a, self.b, c):
            p = self.task("edit", self.a, "--after", tid)
            self.assertEqual((p.returncode, p.stdout), (1, ""))
            self.assertIn("wait for itself", p.stderr)
        self.assertEqual(self.shown(self.a)["after"], [])

    def test_undo_brings_a_dependency_back(self):
        self.ok("edit", self.b, "--not-after", self.a)
        self.ok("undo", self.b)
        self.assertEqual(self.shown(self.b)["after"], [self.a])

    def test_an_unknown_dependency_adds_nothing(self):
        self.assertEqual(self.task("add", "t", "--after", "zzz").returncode, 1)
        self.assertEqual(self.stored_ids(), {self.a, self.b})

    def test_export_takes_the_filters_of_list(self):
        self.ok("edit", self.a, "--body", "text")
        out = self.ok("export")
        self.assertIn(f"### first\n\n`{self.a}`\n\n> text\n", out)
        self.assertIn(f"### second\n\n`{self.b}` · waits for {self.a}\n", out)
        self.assertNotIn("> text", self.ok("export", "--no-body"))
        self.assertNotIn("second", self.ok("export", "--startable"))
        self.assertIn("No tasks.", self.ok("export", "-s", "done"))

    def test_export_of_named_tasks(self):
        self.ok("done", self.a)
        out = self.ok("export", self.a[:5])
        self.assertIn("## Done\n\n### first", out)
        self.assertNotIn("second", out)
        # in the order of list, each once
        both = self.ok("export", self.a, self.b, self.a)
        self.assertEqual([ln for ln in both.splitlines() if ln.startswith("### ")],
                         ["### second", "### first"])
        self.assertEqual(self.task("export", self.a, "-t", "x").returncode, 2)
        self.assertEqual(self.task("export", "zzz").returncode, 1)


GIT_COMPLETION = Path("/usr/share/bash-completion/completions/git")


class CompletionTest(RepoTest):
    def values(self, *words):
        out = self.ok("complete", "--", *words)
        return [ln.split("\t")[0] for ln in out.splitlines()]

    def test_what_is_offered_where(self):
        todo, done, gone = self.add("todo"), self.add("done"), self.add("gone")
        self.ok("edit", todo, "-t", "area:cli")
        self.ok("done", done)
        self.ok("rm", gone)
        for words, want in (
            (("sho",), ["show"]),
            (("merge",), []),  # hidden commands stay hidden
            (("start", ""), [todo]),
            (("reopen", ""), [done]),
            (("restore", ""), [gone]),
            (("show", todo[:5]), [todo]),
            (("show", todo, ""), []),
            (("edit", todo, "--after", ""), [todo, done]),
            (("edit", "--replace", "a", "b", ""), [todo, done]),
            (("edit", "--replace", "a", ""), []),
            (("list", "-t", ""), ["area:cli"]),
            (("export", todo, ""), [todo, done]),
            (("list", "--not-tag", ""), ["area:cli"]),
            (("list", "--st"), ["--status", "--startable"]),
            (("list", "-s", "do"), ["doing", "done"]),
            (("completion", ""), ["bash"]),
            (("nonsense", ""), []),
        ):
            self.assertEqual(self.values(*words), want, words)

    @unittest.skipUnless(shutil.which("bash") and GIT_COMPLETION.exists(), "no git completion")
    def test_through_the_completion_of_git(self):
        one = self.add("fix the parser")
        self.ok("edit", one, "-t", "area:cli")
        bin_dir = self.repo / "bin"
        bin_dir.mkdir()
        (bin_dir / "git-task").symlink_to(SCRIPT)

        def complete(line, comp_type=9):
            code = (
                'source "$1"; eval "$(git task completion bash)"\n'
                "COMP_LINE=$2 COMP_POINT=${#2} COMP_TYPE=$3 COLUMNS=80\n"
                "COMP_WORDS=($2); [[ $2 == *' ' ]] && COMP_WORDS+=('')\n"
                "COMP_CWORD=$((${#COMP_WORDS[@]} - 1))\n"
                "__git_wrap__git_main; printf '%s\\n' \"${COMPREPLY[@]}\""
            )
            p = subprocess.run(
                ["bash", "-c", code, "bash", str(GIT_COMPLETION), line, str(comp_type)],
                cwd=self.repo, capture_output=True, text=True,
                env={**self._env, "PATH": f"{bin_dir}:{os.environ['PATH']}"},
            )
            return p.stdout.splitlines()

        self.assertEqual(complete("git task show "), [f"{one} "])
        self.assertEqual(complete(f"git -C {self.sub} task show "), [f"{one} "])
        two = self.add("write docs")
        self.assertEqual(
            complete("git task show "), [f"{one}  fix the parser", f"{two}  write docs"])
        self.assertEqual(complete("git task show ", 37), [f"{one} ", f"{two} "])


class SyncTest(RepoTest):
    def setUp(self):
        super().setUp()
        self.git("init", "-q", "--bare", "hub.git")
        self.a, self.b = self.repo / "a", self.repo / "b"
        for clone in (self.a, self.b):
            self.git("init", "-q", str(clone))
            self.git("remote", "add", "origin", str(self.repo / "hub.git"), cwd=clone)
        self.x, self.y = self.add("X", cwd=self.a), self.add("Y", cwd=self.a)
        self.ok("sync", cwd=self.a)
        self.ok("sync", cwd=self.b)

    def test_one_sided_edits_are_not_conflicts(self):
        self.ok("edit", self.x, "--title", "X2", cwd=self.a)
        self.ok("edit", self.y, "--title", "Y2", cwd=self.b)
        self.ok("sync", cwd=self.a)
        out = self.ok("sync", cwd=self.b)
        self.assertIn(f"{self.x} took title from remote", out)
        self.assertNotIn("discarded", out)
        self.assertEqual(self.shown(self.x, cwd=self.b)["title"], "X2")
        self.assertEqual(self.shown(self.y, cwd=self.b)["title"], "Y2")

    def test_a_conflict_names_the_loser_and_where_it_is(self):
        for first, second, side in ((self.b, self.a, "local"), (self.a, self.b, "remote")):
            self.ok("sync", cwd=self.a)
            self.ok("edit", self.x, "--title", f"lost {side}", cwd=first)
            self.ok("edit", self.x, "--title", f"won {side}", cwd=second)
            self.ok("sync", cwd=self.a)
            out = self.ok("sync", cwd=self.b)
            line = next(ln for ln in out.splitlines() if "both sides" in ln)
            self.assertIn(f"discarded {side} title", line)
            blob = self.git("show", line.split("git show ")[1], cwd=self.b)
            self.assertEqual(json.loads(blob)["title"], f"lost {side}")

    def test_sync_stops_on_an_unreadable_remote_task(self):
        self.put_raw("badbad", "{", cwd=self.a)
        self.ok("sync", cwd=self.a)
        self.add("other", cwd=self.b)
        before = self.git("rev-parse", "refs/tasks/index", cwd=self.b)
        p = self.task("sync", cwd=self.b)
        self.assertEqual(p.returncode, 1)
        self.assertIn("badbad", p.stderr)
        self.assertEqual(self.git("rev-parse", "refs/tasks/index", cwd=self.b), before)
        self.assertIn("badbad", self.git("ls-tree", "refs/tasks/index", cwd=self.repo / "hub.git"))

    def test_pushed_is_only_said_when_something_was(self):
        self.assertNotIn("pushed", self.ok("sync", cwd=self.b))
        self.add("new", cwd=self.b)
        self.assertIn("pushed", self.ok("sync", cwd=self.b))

    def status(self, cwd):
        s = json.loads(self.ok("status", "--json", cwd=cwd))
        return s["unsynced"], s["incoming"]

    def test_status_counts_tasks_in_both_directions(self):
        self.assertEqual(self.status(self.a), ([], []))
        self.assertIn("in sync", self.ok("status", cwd=self.a))
        self.ok("edit", self.x, "--title", "1", cwd=self.a)
        self.ok("edit", self.x, "--title", "2", cwd=self.a)
        self.assertEqual(self.status(self.a), ([self.x], []))
        self.assertIn("1 task changed since", self.ok("status", cwd=self.a))
        self.ok("done", self.y, cwd=self.b)
        self.ok("sync", cwd=self.b)
        self.assertEqual(self.status(self.a), ([self.x], []))  # nothing is fetched
        self.git("fetch", "-q", "origin", "+refs/tasks/*:refs/remotes/origin/tasks/*", cwd=self.a)
        self.assertEqual(self.status(self.a), ([self.x], [self.y]))
        self.ok("sync", cwd=self.a)
        self.assertEqual(self.status(self.a), ([], []))

    def test_status_before_any_sync(self):
        c = self.repo / "c"
        self.git("init", "-q", str(c))
        self.assertIn("no tasks", self.ok("status", cwd=c))
        tid = self.add("only here", cwd=c)
        self.assertIn("no remote", self.ok("status", cwd=c))
        self.git("remote", "add", "origin", str(self.repo / "hub.git"), cwd=c)
        self.assertIn("no record of a sync", self.ok("status", cwd=c))
        self.assertEqual(self.status(c), ([tid], []))

    def test_halves_of_a_loop_from_two_clones_are_shown(self):
        self.ok("edit", self.x, "--after", self.y, cwd=self.a)
        self.ok("edit", self.y, "--after", self.x, cwd=self.b)
        self.ok("sync", cwd=self.a)
        self.assertIn(f"{self.x} took dependency {self.y}", self.ok("sync", cwd=self.b))
        self.assertEqual(self.ok("list", cwd=self.b).count("(a loop)"), 2)
        self.ok("edit", self.x, "--not-after", self.y, cwd=self.b)
        self.assertNotIn("(a loop)", self.ok("list", cwd=self.b))

    def test_undo_of_a_synced_change_reaches_the_other_clone(self):
        self.ok("done", self.x, cwd=self.a)
        self.ok("sync", cwd=self.a)
        self.ok("sync", cwd=self.b)
        self.ok("undo", self.x, cwd=self.b)
        self.ok("sync", cwd=self.b)
        self.ok("sync", cwd=self.a)
        self.assertEqual(self.shown(self.x, cwd=self.a)["status"], "open")


if __name__ == "__main__":
    unittest.main()
