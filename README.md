# git-task

Tasks stored as native git objects. No files in your working tree, no diff
noise, no service, no account — the tasks travel with the repo.

```
$ git task add "fix the parser" -t bug
added 7fcbe1  fix the parser

$ git task list
35fc57  ◐ doing  ship v1
7fcbe1  ○ open   fix the parser  #bug
eb104a  ○ open   write README    #docs

$ git status --porcelain
                                  # ← nothing. tasks are not files.
```

## Install

Anywhere on your `PATH`, named `git-task`:

```sh
ln -s "$PWD/git-task" ~/.local/bin/git-task
```

Git then dispatches `git task …` to it. Python 3.8+, stdlib only, no
dependencies.

## Use

```sh
git task init                     # configure sync + register the merge driver
git task add "title" -t tag       # no -b: composes the body in your editor
git task add "title" -b body      # or pass it inline
git task add "title" -F body.md   # or read it from a file ('-' = stdin)
git task add "title" --no-edit    # or skip the body entirely
git task list                     # open + doing; -a all, --deleted tombstones
git task list --grep text         # title or body contains it; add -a for done
git task list -t a -t b -n 10     # both tags, at most ten
git task list --not-tag a         # without this tag; repeat to exclude several
git task list --startable         # open, and waiting for nothing unfinished
git task show <id>                # ids may be abbreviated, like git
git task start|done|reopen <id>
git task edit <id> --title … --body … -t tag -u tag
git task edit <id> --append "- log line"         # add to the end of the body
git task edit <id> --replace "[ ] x" "[x] x"     # change one place in it
git task edit <id> --after <id2>  # it waits for id2; --not-after to stop
git task rm <id>                  # tombstoned, not erased
git task restore <id>
git task undo <id>                # undo its last change; repeat to go further back
git task log [<id>]               # what changed, when; of one task or all
git task gc --older-than 90       # purge old tombstones
git task export > TASKS.md        # as markdown; takes the filters of list
git task export <id> <id2>        # only these tasks
git task status                   # what is not synced yet; no network
git task sync                     # fetch, merge, push
```

Use `git task -h` for help — **not** `git task --help`, which git redirects to
a nonexistent man page. That is git's dispatch behaviour, not a bug here.

### The editor

`git task add` with no `-b` opens an editor to compose the body, and
`git task edit <id> --body` with no value opens it prefilled with the current
text. Everything from the `>8` line down is ignored, so `#` lines in the body are
kept; saving an empty file leaves the body blank. A non-zero exit from the
editor aborts without writing anything. If the text cannot be saved, it stays in
`.git/TASK_EDITMSG.*` and the error says where.

Which editor is not a setting of its own — it comes from `git var GIT_EDITOR`,
the same resolution `git commit` uses:

```
GIT_EDITOR  ->  core.editor  ->  VISUAL  ->  EDITOR  ->  vi
```

The editor is **only** opened when stdin and stdout are both a terminal, and
never under `--json`. Scripts, hooks, CI and agents therefore get an empty body
instead of a process blocked on `vi`. Pass `-b` to set a body non-interactively,
or `--no-edit` to be explicit about wanting none.

For a long body, use `-F/--body-file <path>` on `add` or `edit` (`-` reads
stdin) rather than `-b "$(cat file)"`. It needs no shell substitution, so an
agent whose permissions allow `git task *` can run it without approval.
Trailing newlines are dropped, as `$(cat file)` would.

### Changing part of a body

`edit --append TEXT` (or `--append-file PATH`) and `edit --replace OLD NEW` work
on the body as it is at the moment of the write, so two processes changing
different parts of one body both keep their work. `--replace` is repeatable,
combines with `--append`, and refuses to write unless OLD occurs exactly once.

`--body` and `-F` replace the whole body, including anything written since you
read it. To refuse in that case, pass the `body_hash` you read from `--json`:
`git task edit <id> -F new.md --if-body <hash>`.

This protects writes in one clone. Between clones a body is still one field:
see [Limitations](#limitations).

### Dependencies

`--after <id>`, on `add` or `edit`, makes a task wait for another one. `list`
shows what each task waits for, and `list --startable` keeps the open tasks that
wait for nothing unfinished. Nothing is enforced: `start` works on a waiting
task too. A done, removed or purged task holds nothing up.

An edit that would make a task wait for itself is refused. Two clones can still
each add half of such a loop; after the sync `list` marks it `(a loop)`, and
`edit --not-after` on either task breaks it.

### Export

`git task export` prints the tasks as one markdown document, for people without
the tool. It takes the filters of `list` (`-a` to include done tasks), or the ids
of the tasks to print, done or not. `--no-body` leaves only the titles. It writes to stdout and touches no branch:
where the file goes is up to you. Bodies are quoted, so that their headings and
code fences stay inside their task.

### Completion

For bash, with git's own completion loaded, add this to `~/.bashrc`:

```sh
eval "$(git task completion bash)"
```

`git task` then completes commands, options, tags and task ids, with the titles
next to the ids. Other shells are not supported yet.

### Scripting

Add `--json` to `list`, `show`, `add`, `edit`, `start`, `done`, `reopen`, `rm`,
`restore` or `undo` to get machine-readable output instead of the terminal view:

```sh
$ git task add "fix the parser" -t bug --json
{
  "id": "5768fa", "title": "fix the parser", "status": "open",
  "body": "", "body_hash": "e3b0c44298fc", "tags": ["bug"], "after": [], "deleted": false,
  "created": "2026-…", "updated": "2026-…"
}
```

`list --json` returns an array, empty (`[]`) when nothing matches. Add `--no-body`
to leave the bodies out, which is most of the output in a large backlog. The `_meta`
merge bookkeeping is deliberately omitted; the only part callers need,
whether the task is tombstoned, is exposed as the `deleted` boolean. Status
filters still apply, so pass `-a` if you want done tasks. On error, stdout stays
empty, the message goes to stderr, and the exit code is 1
(2 for bad arguments, such as an empty or multi-line title).

## How it works

```
refs/tasks/index -> commit -> tree
                               7fcbe1.json   (blob)
                               eb104a.json   (blob)
```

Git's object database is a content-addressed key-value store, and a ref is just
a named pointer into it. Nothing requires a ref to live under `refs/heads/`.
Tasks are written with `hash-object` / `mktree` / `commit-tree`, so the working
tree and index are never touched.

**Objects only survive if a ref reaches them.** An unreferenced blob is deleted
by `git gc --prune=now`. `refs/tasks/index` is what keeps the store alive.

Three structural choices:

**A commit chain, not one ref per task.** A ref may point straight at a blob,
and GitHub accepts that — but such a ref cannot be updated on a remote without
`--force`, and force is a blind overwrite with no lost-update protection.
Commits have ancestry, so a stale push is *rejected* rather than silently
winning. One ref to sync instead of N, plus free history.

**One file per task id.** Two machines touching different tasks produce trees
that merge with zero conflicts.

**Writes are compare-and-swap.** Every update runs
`git update-ref refs/tasks/index <new> <old>`, so a concurrent local write is
caught instead of clobbering. The command then redoes its change on top of the
other write, so parallel `git task` commands all land.

**Writes never lose a task.** Before committing, a write checks that every task
in the tree it replaces is still there. Deletion is a tombstone, and only
`gc` may purge one. A write that would drop a task is refused, so a bug in
how the store is read cannot wipe it. A task blob that cannot be read (corrupt,
or written by a newer git-task) is carried along untouched with a warning, and
`sync` stops rather than merge it.

**Undo is a new change.** `git task undo <id>` writes the task's previous
content with fresh timestamps, so it wins merges like any other edit. Its commit
names the one it undid, which is how repeated undos keep walking back. There is
no redo.

Tests: `python3 -m unittest discover tests`.

## The merge model

Every field carries its own last-write timestamp under `_meta`, which makes
merging a **state-based CRDT**: commutative, associative and idempotent.

```json
{
  "id": "7fcbe1", "title": "fix the parser", "status": "open",
  "tags": ["bug"], "created": "…", "updated": "…",
  "_meta": {
    "v": 2,
    "fields":  {"title": "<ts>", "status": "<ts>", "body": "<ts>"},
    "tags":    {"bug": ["<ts>", false], "old": ["<ts>", true]},
    "deleted": null
  }
}
```

`tags` and `updated` are *derived* from `_meta` on every write, so the blob
stays readable and greppable.

What the properties buy you:

- **No merge base needed.** The result is a pure function of the two states, so
  it works even across unrelated histories. `sync` looks at the merge base only
  to tell a real conflict from a one-sided edit when it reports.
- **Sync order does not matter.** Any order in which machines exchange state
  reaches the same result.
- **Editing different fields of the same task no longer loses work.** One
  machine retitling a task while another closes it and adds a tag keeps all
  three changes.
- **Tags are per-tag with tombstones**, so concurrent adds of different tags
  both survive.
- **Deletes are tombstones**, so a delete on one machine and an edit on another
  resolve by timestamp instead of by accident. An edit newer than the tombstone
  restores the task.

Ties on identical timestamps are broken on the value itself, keeping the result
deterministic when two clocks emit byte-identical stamps.

Dependencies merge the way tags do. A task that has any is written as schema 3,
the rest stay on schema 2.

Schema 1 tasks upgrade automatically on read: every field inherits the old
record-level `updated` stamp.

### Registering the driver with git

`git task init` also registers a real git merge driver:

```
merge.gittask.driver = git task merge-driver %O %A %B
```

`git task sync` does not need it — it merges in-process. The driver matters if
you ever check task JSON out into a working tree and let `git merge` handle it;
with `*.json merge=gittask` in `.gitattributes`, git resolves task files
field-by-field instead of producing conflict markers.

## Limitations

Known, and real:

- **The same field edited on both machines is still last-write-wins.** Per-field
  merge shrinks the conflict window; it does not remove it. Sync reports each
  one (`changed on both sides: discarded local title — see: git show …`), and
  that command prints the task as the losing side had it.
- **Merges trust local clocks.** When two machines edit the same field, a skewed
  clock can pick the wrong one. A change always outranks what the task already
  carries, so a stamp from the future cannot block later edits.
- **Dependencies need git-task 0.7 on every machine.** An older version leaves a
  task that has them untouched but cannot show it, and its `sync` stops when it
  would have to merge one.
- **`git task gc` can resurrect tasks.** Purging a tombstone that another clone
  has not seen yet means that clone reintroduces the task on its next sync.
  Default is 90 days for that reason.
- **Nothing is visible on GitHub.** Custom refs render nowhere in the web UI. A
  repo holding only tasks displays as empty. Anyone without this tool installed
  sees no tasks at all.
- **Tasks do not travel by default.** A fresh `git clone` fetches none of them
  until `git task init` runs. Forks do not copy custom ref namespaces,
  `actions/checkout` will not have them, and `git archive` drops them.
- **`git push` alone does not push tasks.** Only `git task sync` does.
  `git task status` counts the tasks changed since the last sync. Like
  `git status`, it knows the remote only as of the last fetch.
- **No access control.** Anyone who can push can rewrite all task history.
- **Other forges are unverified.** Custom namespaces were tested against GitHub
  and plain remotes only; GitLab, Bitbucket and Gerrit may differ.

## Scope

Built solo-first, where the model genuinely fits: one person, several machines,
tasks that belong to a repo rather than to a tracker. The v2 merge model makes
small-team use viable too.

What is still missing for teams is visibility: `git task export` renders the
tasks to markdown, but nothing publishes them to a branch or mirrors them to
Issues for people without the tool. The storage layer was never the hard part.
