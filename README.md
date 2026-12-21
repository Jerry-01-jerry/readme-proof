# readme-proof

**Your README says "run this and you'll see that". Does it still?**

`readme-proof` reads the shell and console code blocks in a `README.md`, runs them
in order inside a throwaway copy of the repository, and tells you which documented
command is broken, on which README line, with a diff of what actually happened.

```text
$ python3 readme_proof.py examples/broken
FAIL  README.md:6    $ sort data.txt  (0.0s)
      exit 2, expected 0
      | sort: cannot read: data.txt: No such file or directory
FAIL  README.md:21   $ fruitctl publish out/  (0.0s)
      exit 127, expected 0 (command not found: a dependency or setup step is missing from the README)
```

One file, Python 3 standard library only, no install step. Exit code 1 on any failure, so it drops straight into CI.

**Code Olympics Winter Championship 2026, discipline: Sprint** (≤ 300 counted lines).

> ⚠️ It **executes the commands written in the README**. It always works in a temporary copy,
> never in your checkout, but those commands still run as you, with your network and your
> home directory. Only point it at repositories you trust.

## Quick start

Requires Python 3.8+ and `bash` (or `sh`) on Linux or macOS. Every block below is itself
checked by `readme-proof` — this README is its own test.

A project whose README is correct:

```console
$ python3 readme_proof.py examples/good
PASS README.md:6 $ awk '{t[$1] += $2} END {for (f in t) print f, t[f]}' sales.txt | sort ...
...
6 passed, 0 failed, 0 skipped in ...s
```

A project whose README has rotted (renamed file, changed output format, undocumented tool).
The `expect-fail` marker above this block tells readme-proof that a non-zero exit is the point here:

<!-- proof: expect-fail -->
```console
$ python3 readme_proof.py examples/broken
FAIL README.md:6 $ sort data.txt ...
exit 2, expected 0
| sort: cannot read: data.txt: No such file or directory
FAIL README.md:12 $ awk ...
output differs from the README
...
| +apple: 9
| +banana: 3
| +cherry: 12
FAIL README.md:21 $ fruitctl publish out/ ...
exit 127, expected 0 (command not found: a dependency or setup step is missing from the README)
...
0 passed, 3 failed, 0 skipped in ...s
```

See what would run without running anything:

```console
$ python3 readme_proof.py --dry-run examples/good
README.md:6   -            $ awk '{t[$1] += $2} END {for (f in t) print f, t[f]}' sales.txt | sort
...
README.md:21  -            $ wc -l < report.txt
3
...
```

Machine-readable results for scripts and CI dashboards:

```console
$ python3 readme_proof.py --json examples/broken | python3 -c "import json,sys; d=json.load(sys.stdin); print(d['failed'], [r['line'] for r in d['results']])"
3 [6, 12, 21]
```

Prove the README you are reading right now (skipped *inside* this run, because a README
that runs readme-proof on itself would recurse forever — run it from your shell instead):

<!-- proof: skip -->
```sh
python3 readme_proof.py .
```

Captured output of that self-check, both examples, a dry run and the line count is in [`docs/demo.txt`](docs/demo.txt).

## Options

| Option | Meaning |
| --- | --- |
| `path` | Repository directory (finds `README.md`, `readme.md`, `README`…) or a README file. Default `.` |
| `--dry-run` | List the commands and expected output that would be checked; run nothing |
| `--json` | Results as JSON on stdout (line, command, status, exit code, seconds, reason, output, diff) |
| `--keep` | Keep the temporary copy and print its path, to poke at a failure |
| `--clean` | Test a fresh `git clone` instead of a copy: only committed files, like a new user gets |
| `--timeout N` | Seconds per command (default 60) |
| `-x`, `--fail-fast` | Stop at the first failure |

Exit codes: `0` everything passed (or nothing to check), `1` at least one failure, `2` no README / no shell.

## What it checks

* ` ```sh `, ` ```bash `, ` ```shell ` blocks: every complete statement is one command and must exit 0.
  Output is not compared. Loops, `if`, functions, heredocs and `\` continuations stay together.
* ` ```console `, ` ```shell-session `, ` ```terminal ` blocks (or any shell block that uses `$ ` prompts):
  `$ ` lines are commands, `> ` lines continue them, and the lines after a command are its **expected output**.
* Output comparison is tolerant: colour codes stripped, runs of whitespace collapsed, leading and trailing
  blank lines ignored. stdout and stderr are merged, as a reader sees them in a terminal.
  * A line that is exactly `...` matches any number of lines (including none).
  * `...` inside a line matches any text: `Ran ... tests in ...s`.
  * With the `regex` marker, each expected line is a full-match regular expression.
* Commands share **one shell session** across all blocks, so `cd dir` and `export X=1` carry over,
  exactly as when a person follows the README top to bottom.

### Markers

An HTML comment on its own line (invisible on GitHub) configures the next code block:

```markdown
<!-- proof: skip -->              don't run the next block
<!-- proof: expect-fail -->       its commands must exit non-zero
<!-- proof: timeout=120 -->       per-command timeout for this block
<!-- proof: regex -->             expected output lines are regular expressions
<!-- proof: ignore-output -->     run it, check the exit code, don't compare output
<!-- proof: run -->               run a block that has no shell language tag
```

Options combine: `<!-- proof: expect-fail timeout=5 -->`. Unknown options produce a warning, not a crash.

## Use it in CI

```yaml
# .github/workflows/readme.yml
on: [push, pull_request]
jobs:
  readme:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - run: curl -sO https://raw.githubusercontent.com/Jerry-01-jerry/readme-proof/main/readme_proof.py
      - run: python3 readme_proof.py --clean .
```

## Design decisions

* **Ask the shell, don't reimplement it.** Deciding where a multi-line shell command ends (heredocs,
  `for … done`, quotes spanning lines) is a grammar problem. Instead of a hand-written parser, readme-proof
  feeds the growing chunk to `sh -n` (parse only, execute nothing): if the shell complains about reaching
  end of file, the command is not finished yet. Exact shell semantics in ~10 lines.
* **One persistent shell with sentinels.** Each command is sent to a single long-lived `bash` as
  `{ cmd; } </dev/null 2>&1` followed by `printf '<random token> $? $PWD'`. Braces run in the current
  shell so `cd`/`export` persist; the random per-run token means the README cannot fake a result;
  `</dev/null` means a stray `cat` or a prompt can never hang the run or eat the next command.
* **Timeouts kill the whole process group.** The shell starts in its own session; on timeout the group gets
  `SIGKILL`, so `server &` style background processes die with it. The shell is restarted in the last known
  directory (tracked through the sentinel's `$PWD`) so the rest of the README can still be checked.
* **Never touch the original.** Everything runs in `tempfile.mkdtemp()`; `--clean` uses `git clone` so files
  you forgot to commit make the README fail, as they would for a new user.
* **Bounded everything.** The README is read as bytes (first 5 MB) and decoded with `errors="replace"`;
  command output is read in ≤ 64 KB chunks by a reader thread and capped at 200 KB per command, so binary
  output, missing newlines or `yes` cannot exhaust memory.
* **Helpful failures.** Each failure gives `README.md:<line>` (clickable in most editors and terminals),
  the reason, a unified diff for output mismatches or the last lines of output otherwise, and a hint for
  exit codes 126/127 ("a dependency or setup step is missing from the README").

## Edge cases

Handled (most have a test in `tests/`):

* no README, empty README, README with no code blocks, binary or non-UTF-8 README, unterminated fences,
  `~~~` fences, fences longer than three backticks containing ```` ``` ````
* commands that hang (timeout + process-group kill), leave background processes, call `exit`,
  read stdin, print non-UTF-8 bytes or megabytes of output
* `cd` / `export` across blocks, `cd` surviving a timeout, commands that delete files (only the temp copy)
* markers mentioned in prose inside `inline code` are not treated as markers (they must start the line)

Not handled (known limits):

* Windows `cmd`/PowerShell blocks, and Windows in general (needs a POSIX shell and process groups).
* Interactive programs (stdin is `/dev/null` by design) and output that is inherently non-deterministic
  unless you cover it with `...` or `regex`.
* Exported variables are lost when a timeout forces a shell restart (the directory is kept).
* It is not a sandbox: commands can still reach the network or files outside the temp copy.
  Use a container if you need isolation.
* Only Markdown READMEs; reStructuredText and AsciiDoc are not parsed.

## Tests and line count

```console
$ python3 -m unittest discover -s tests
...
Ran ... tests in ...s

OK
```

`sprint_count.py` is the **organiser's** official counter, copied unmodified into this repo so judges can
run it; it skips itself. Tests, README, docs and the example projects (Markdown and data only) are free.

```console
$ python3 sprint_count.py
... readme_proof.py
... TOTAL of 300: inside the limit
...
```

Current output:

```text
   297  readme_proof.py
   297  TOTAL of 300: inside the limit
        1 test file(s) not counted
```

## How we used AI tools

This project was built during the contest window with an AI coding assistant, directed by **Dengke Chang**,
who chose the idea, set the requirements and constraints, reviewed the code and tests, and can explain every
part of it. The assistant drafted code, tests and documentation and ran the test suite and the self-check.
All code was written from scratch during the contest window; no code from earlier projects was reused.

## License

MIT
