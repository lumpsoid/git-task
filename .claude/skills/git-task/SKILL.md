---
name: git-task
description: Read and manage tasks stored as native git objects via the `git task` command. Use whenever the user refers to tasks, todos, issues, or a backlog in a repo that has a refs/tasks/index ref or a git-task install — e.g. "what am I working on", "add a task", "mark that done", "sync my tasks", "what's left". Also use before concluding a repo has no tasks: tasks are invisible to git status, git log, and the GitHub UI.
---

# git-task

Tasks live in git's object database under `refs/tasks/index`, not as files.

```
refs/tasks/index -> commit -> tree -> <id>.json (one blob per task)
```

**They are invisible to normal git.** `git status` is clean, `git log` shows
nothing, the GitHub web UI shows an empty repo. Never conclude a repo has no
tasks from those — run `git task list` or check `git rev-parse refs/tasks/index`.

## Check availability first

```sh
command -v git-task           # installed?
git rev-parse refs/tasks/index 2>/dev/null   # any tasks in this repo?
```

If `git-task` is missing, say so — do not fall back to inventing a TODO file.

## Commands

```sh
git task list                 # open + doing (default view)
git task list -a              # include done
git task list -s doing        # filter by status: open | doing | done
git task list -t bug          # filter by tag; -t a -t b requires both
git task list --not-tag bug   # without this tag; repeat to exclude several
git task list --grep text     # title or body contains text (any case); -a for done
git task list -n 10           # at most ten
git task list --startable     # open, and waiting for nothing unfinished
git task list --deleted       # tombstoned tasks
git task show <id>            # full detail incl. body

git task add "title" -b "body" -t tag -t tag2
git task add "title" --no-edit          # explicit: no body
git task add "title" -F body.md         # long body from a file ('-' = stdin)
git task start <id>           # -> doing
git task done <id>            # -> done
git task reopen <id>          # -> open
git task edit <id> --title T --body B -t addtag -u removetag
git task edit <id> --append "- log line"       # add to the end of the body
git task edit <id> --replace "OLD" "NEW"       # change one place in the body
git task edit <id> -F body.md --if-body HASH   # rewrite it, unless it changed
git task edit <id> --after <id2>               # it waits for id2; --not-after to stop
git task rm <id>              # tombstone (recoverable)
git task restore <id>
git task undo <id>            # undo its last change; repeat to go further back

git task log                  # change history
git task log <id>             # of one task
git task export               # markdown on stdout; same filters as list, or ids
git task status               # what is not synced; no network, safe to run
git task sync                 # fetch + merge + push
git task gc --older-than 90 --dry-run
```

IDs are 6 hex chars and may be abbreviated like git shas (`git task show 81a`).
An ambiguous prefix exits 1 with the candidates listed.

## Reading tasks: use --json

**Prefer `--json` over parsing the human output.** It is supported on `list`,
`show`, `add`, `edit`, `start`, `done`, `reopen`, `rm`, `restore` and `undo`.

```sh
git task list --json          # JSON array (empty store or no match -> [])
git task list --json --no-body  # the same without bodies
git task show <id> --json     # single JSON object
git task add "title" --json   # returns the created task, incl. its new id
```

**Start with `list --json --no-body`**, then `show` the tasks you need. Bodies can
make a full listing hundreds of kilobytes. Use `--grep` instead of listing
everything and searching it yourself.

Every one returns the same object shape:

```json
{
  "id": "81aaef", "title": "umv-356", "status": "done",
  "body": "", "body_hash": "e3b0c44298fc", "tags": [], "after": [], "deleted": false,
  "created": "2026-...", "updated": "2026-..."
}
```

`add --json` is the reliable way to capture a generated id — do not scrape it
from the `added 81aaef  …` line.

The same status filters apply in JSON mode, so **`list --json` omits done tasks
unless you pass `-a`**, and tombstoned tasks only appear with `--deleted`.

Errors do not produce JSON: on failure stdout is empty, the message goes to
stderr, and the exit code is 1 (2 for bad arguments). Check the exit code before parsing stdout.

`after` lists the tasks this one waits for, finished or not. To pick the next task
to work on, use `list --startable` instead of working it out from `after`. `start`
does not check it.

### Fallback: human output

Column-aligned, and **all color is dropped when piped**, so it is parseable:

```
81aaef  ● done   umv-356  #bug
  $1      $2 $3    $4...
```

`$1` = id, `$3` = status. The glyph in `$2` is plain UTF-8 (`○` open, `◐` doing,
`●` done), not an escape code.

### Changing a body: change only the part you mean

**Use `--append` and `--replace`, not a rewrite.** They apply to the body as it is
at that moment, so another agent's edit to the same task survives, and you do
not have to resend the text.

```sh
git task edit <id> --replace "- [ ] tests pass" "- [x] tests pass" \
                   --append "- 2026-01-31: done in 1f2e3d4"
```

`--replace` is repeatable. OLD must occur exactly once; otherwise nothing is
written and the error says whether it was missing or ambiguous. Use
`--append-file PATH` for long text.

To rewrite the whole body, pass the `body_hash` you read as `--if-body`. If the
edit is refused, read the task again and redo it on the new text. Without
`--if-body`, a rewrite silently replaces whatever was written since you read it.

### Never write task blobs yourself

The on-disk blobs carry an extra `_meta` key holding per-field merge timestamps.
`--json` deliberately hides it. Do not hand-edit it and do not write blobs
directly — always go through `git task`, which stamps the timestamps and does a
compare-and-swap on the ref. Writing raw blobs corrupts the merge model.

## Gotchas that will bite you

- **`git task --help` fails** with "No manual entry" — git redirects `--help` to
  `man`. Use `git task -h`.
- **Always pass `-b` when you want a body.** For a human at a terminal,
  `git task add` with no `-b` opens an editor. That never happens to you — the
  editor is suppressed unless stdin and stdout are both a tty, and always under
  `--json` — so a body you do not pass is simply empty, not prompted for. Same
  for `git task edit <id> --body`, which errors if given no value
  non-interactively rather than hanging.
- **Long body? Write it to a file and pass `-F <path>`**, on `add` or `edit`.
  Never `-b "$(cat file)"`: the `$(...)` substitution needs its own approval,
  which a background run cannot get, so the command is refused.
- **`git push` does not push tasks.** Only `git task sync` does. Never tell the
  user their tasks are pushed because a normal push succeeded.
- **A fresh clone has no tasks** until `git task init` runs (it adds the fetch
  refspec) followed by `git task sync`. Forks, `actions/checkout` and
  `git archive` do not carry them either.
- **`rm` tombstones rather than erasing.** The blob stays in the tree; `list`
  filters it. Use `restore` to bring it back, not `add`.
- **Parallel commands are safe.** A write that loses the race is redone on top
  of the other one. `could not update the task ref` means it kept failing for
  15 seconds and wrote nothing; the git error below it says why.
- **Do not `git task gc`** unless the user explicitly asks. Purging a tombstone
  that another clone has not seen resurrects the task there.

## Sync output is meaningful — relay it

`git task sync` merges field-by-field (a CRDT), so concurrent edits to
*different* fields of the same task all survive silently. But the same field
edited on two machines is last-write-wins, and the losing value is **discarded**.
Sync prints exactly that:

```
164189 took title from remote
164189 changed on both sides: discarded local title — see: git show 1f2e3d4c5b6a:164189.json
```

`took` is a normal remote change. Surface every `changed on both sides` line to
the user verbatim: it means one side's edit lost, and its `git show` command
prints the task as the losing side had it.

If sync stops on an unreadable task, tell the user. Do not delete the blob.

## Unsynced work

`git task status` says how many tasks changed since the last sync, as of the last
fetch. After changing tasks, run it once at the end of the session and tell the
user what it says. Do not sync on your own. With `--json`:

```json
{"remote": "origin", "synced_before": true, "unsynced": ["81aaef"], "incoming": []}
```

## Typical flows

Answering "what am I working on":

```sh
git task list
```

Capturing work mid-conversation and keeping the id:

```sh
git task add "fix the parser panic on empty input" -t bug --json
```

Closing out and sharing:

```sh
git task done 81a && git task sync
```

Do not commit anything or run `git task sync` unless the user asked — sync
pushes to the remote.
