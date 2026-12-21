#!/usr/bin/env python3
"""readme-proof: prove that the commands in a README actually work.

Extracts shell/console code blocks from README.md, runs them in order in ONE
shell session inside a throwaway copy of the repository, checks exit codes and
expected output, and reports every failure with its README line number.
It executes commands from the README: only run it on repositories you trust.
"""
import argparse, difflib, functools, json, os, queue, re, shutil, signal
import subprocess, sys, tempfile, threading, time, uuid
from dataclasses import asdict, dataclass, field

README_NAMES = ("README.md", "readme.md", "Readme.md", "README.markdown", "README")
SHELL_LANGS = {"sh", "bash", "shell"}
CONSOLE_LANGS = {"console", "shell-session", "shellsession", "terminal"}
MAX_README = 5_000_000  # a README bigger than this is not documentation; read only the head
MAX_OUTPUT = 200_000  # per command; enough for any sane check, bounded memory for chatty ones
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})\s*([^\s`]*)")
MARKER = re.compile(r"\s*<!--\s*proof:(.*?)-->")  # only at line start, so prose can mention markers in `code`
HINTS = {127: "command not found: a dependency or setup step is missing from the README",
         126: "found but not executable (missing chmod +x?)"}


@dataclass
class Command:
    line: int  # README line where the command starts, for file:line reports
    text: str
    expected: list = None  # None means "do not compare output" (plain sh blocks)
    opts: dict = field(default_factory=dict)


@dataclass
class Result:
    line: int
    command: str
    status: str  # PASS, FAIL or SKIP
    exit_code: int = None
    seconds: float = 0.0
    reason: str = ""
    output: str = ""
    diff: list = field(default_factory=list)


def parse_opts(text, warnings, line):
    """Turn 'skip timeout=30 expect-fail' into a dict; unknown words become warnings, not errors."""
    opts = {}
    for word in text.split():
        key, _, value = word.partition("=")
        if key == "timeout" and value.replace(".", "", 1).isdigit():
            opts["timeout"] = float(value)
        elif key in ("skip", "run", "expect-fail", "regex", "ignore-output") and not value:
            opts[key] = True
        else:
            warnings.append(f"line {line}: unknown proof option {word!r} ignored")
    return opts


@functools.lru_cache(maxsize=None)
def complete(shell, src):
    """Is `src` a whole shell command yet (loops, heredocs, '\\' continuations)?

    Asking the shell itself (`sh -n` parses without executing) is far more robust than
    re-implementing shell grammar: a chunk is unfinished only when the shell complains
    about reaching end of file.
    """
    if src.rstrip().endswith("\\"):
        return False
    err = subprocess.run([shell, "-n"], input=src.encode(), capture_output=True).stderr.decode("utf-8", "replace")
    return "end of file" not in err and "here-document" not in err


def parse_readme(text, shell):
    """Return (commands, warnings) found in fenced blocks of a Markdown document."""
    commands, warnings, pending = [], [], {}
    lines = text.split("\n")
    i = 0
    while i < len(lines):
        marker = MARKER.match(lines[i])
        if marker:
            pending.update(parse_opts(marker.group(1), warnings, i + 1))
        fence = FENCE.match(lines[i])
        if not fence:
            i += 1
            continue
        mark, lang = fence.group(1), fence.group(2).strip("{}.").lower()
        close = re.compile(r"^ {0,3}" + re.escape(mark[0]) + "{" + str(len(mark)) + r",}\s*$")
        start, i = i + 1, i + 1
        while i < len(lines) and not close.match(lines[i]):
            i += 1
        if i == len(lines):
            warnings.append(f"line {start}: code fence never closed; block runs to end of file")
        body, opts, pending = lines[start:i], pending, {}
        i += 1
        if lang in SHELL_LANGS | CONSOLE_LANGS or opts.get("run"):
            # A '$ ' prompt inside a ```sh block means the author wrote a console transcript.
            console = lang in CONSOLE_LANGS or any(b.startswith("$ ") for b in body)
            block = console_block(body, start, shell) if console else shell_block(body, start, shell)
            for cmd in block:
                cmd.opts = dict(opts)
            commands += block
    return commands, warnings


def shell_block(body, start, shell):
    """Every complete statement in a script block is one command; output is not checked."""
    out, chunk, first = [], [], 0
    for n, row in enumerate(body):
        if not chunk and (not row.strip() or row.lstrip().startswith("#")):
            continue
        first = first if chunk else start + n + 1
        chunk.append(row)
        if complete(shell, "\n".join(chunk)):
            out.append(Command(first, "\n".join(chunk)))
            chunk = []
    if chunk:  # unparseable leftover: run it anyway so the shell reports the real error
        out.append(Command(first, "\n".join(chunk)))
    return out


def console_block(body, start, shell):
    """'$ cmd' lines are commands ('> ' continues them); other lines are expected output."""
    out, n = [], 0
    while n < len(body):
        if body[n][:2] not in ("$ ", "$"):  # a prompt, not output such as "$5.00"
            n += 1  # output with no command before it, e.g. a banner: nothing to check against
            continue
        cmd, line = body[n][1:].lstrip(), start + n + 1
        n += 1
        while n < len(body) and not complete(shell, cmd):
            cmd += "\n" + re.sub(r"^> ?", "", body[n])
            n += 1
        expected = []
        while n < len(body) and body[n][:2] not in ("$ ", "$"):
            expected.append(body[n])
            n += 1
        out.append(Command(line, cmd, expected))
    return out


def normalise(lines):
    """Compare text the way a human reads it: no colours, no whitespace runs, no edge blank lines."""
    text = "\n".join(" ".join(ANSI.sub("", r).split()) for r in lines).strip("\n")
    return text.split("\n") if text else []


def line_ok(want, got, regex):
    if regex:
        try:
            return re.fullmatch(want, got) is not None
        except re.error:
            return want == got  # a broken pattern falls back to literal text instead of crashing
    if "..." in want:  # doctest-style inline wildcard: 'Ran ... tests'
        return re.fullmatch(".*".join(map(re.escape, want.split("..."))), got) is not None
    return want == got


def output_matches(expected, actual, regex=False):
    """A line that is exactly '...' matches any number of lines (like doctest ELLIPSIS)."""
    reach = {0}  # positions in `actual` reachable after consuming the expected lines so far
    for want in expected:
        if want == "...":
            reach = set(range(min(reach), len(actual) + 1)) if reach else set()
        else:
            reach = {j + 1 for j in reach if j < len(actual) and line_ok(want, actual[j], regex)}
    return len(actual) in reach


def aligned(expected, actual, regex):
    """Replace wildcard/regex lines by the actual line they matched, so the diff shows only real differences."""
    out, j = [], 0
    for want in expected:
        k = next((k for k in range(j, len(actual)) if want != "..." and line_ok(want, actual[k], regex)), None)
        out.append(want if k is None else actual[k])
        j = j if k is None else k + 1
    return out


class Session:
    """One long-lived shell so `cd` and `export` carry over between commands, like a reader's terminal.

    Each command is wrapped in braces (current shell, so state persists) with stdin from
    /dev/null (so `cat` or a prompt cannot hang or eat our input), followed by a sentinel
    carrying a random token and the exit status, which tells us where its output ends.
    """

    def __init__(self, shell, cwd):
        self.shell, self.cwd, self.token = shell, cwd, "__readme_proof_" + uuid.uuid4().hex
        self.start()

    def start(self):
        env = dict(os.environ, NO_COLOR="1", TERM="dumb", GIT_TERMINAL_PROMPT="0", PYTHONDONTWRITEBYTECODE="1")
        self.proc = subprocess.Popen([self.shell], cwd=self.cwd, env=env, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
        self.lines = queue.Queue()
        threading.Thread(target=self.pump, args=(self.proc, self.lines), daemon=True).start()

    @staticmethod
    def pump(proc, chunks):
        # raw 64 KB reads, not lines: binary output without newlines or `yes` stays cheap and bounded
        for raw in iter(lambda: os.read(proc.stdout.fileno(), 65536), b""):
            chunks.put(raw)
        proc.stdout.close()
        chunks.put(None)

    def stop(self):
        try:  # kill the whole process group: background servers started by the README die too
            os.killpg(self.proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        self.proc.wait()
        self.proc.stdin.close()

    def run(self, text, timeout):
        """Return (exit code or None, output bytes, reason)."""
        script = f"{{\n{text}\n}} </dev/null 2>&1\nprintf '\\n{self.token}%s %s\\n' \"$?\" \"$PWD\"\n"
        try:
            self.proc.stdin.write(script.encode())
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError):
            pass  # the shell is gone; the read loop below notices the end of output
        token, kept, window, deadline = self.token.encode(), bytearray(), b"", time.monotonic() + timeout
        while True:
            try:
                raw = self.lines.get(timeout=max(0.0, deadline - time.monotonic()))
            except queue.Empty:
                return self.restart(kept, f"timed out after {timeout:g}s (process group killed)")
            if raw is None:
                return self.restart(kept, "the command exited the shell")
            window += raw
            at = window.find(token)
            if at >= 0 and b"\n" in window[at:]:
                kept += window[:at - 1]  # -1 drops the newline our sentinel printed before itself
                code, _, cwd = window[at + len(token):].split(b"\n")[0].decode("utf-8", "replace").partition(" ")
                self.cwd = cwd if os.path.isdir(cwd) else self.cwd  # restart here after a timeout
                return (int(code) if code.isdigit() else None), kept, ""
            # Keep only the head of the output, but always the last bytes, where a sentinel may be arriving.
            cut = max(0, len(window) - len(token) - 4096) if at < 0 else 0
            kept += window[:cut][:max(0, MAX_OUTPUT - len(kept))]
            window = window[cut:]

    def restart(self, kept, reason):
        self.stop()
        self.start()
        return None, kept, reason + "; shell restarted in the same directory, exported variables lost"


def prepare_copy(root, clean):
    """Work in a temp copy so a README's `rm -rf build` can never touch the real checkout."""
    dest = os.path.join(tempfile.mkdtemp(prefix="readme-proof-"), os.path.basename(os.path.abspath(root)) or "repo")
    if clean:  # a fresh clone shows whether the README works for a new user, not just on my machine
        r = subprocess.run(["git", "clone", "--quiet", os.path.abspath(root), dest], capture_output=True)
        if r.returncode == 0:
            return dest
        print("readme-proof: --clean needs a git repository; copying files instead", file=sys.stderr)
    try:
        shutil.copytree(root, dest, symlinks=True)
    except shutil.Error:
        pass  # unreadable files (sockets, permissions) are skipped; everything else was copied
    return dest


def check(cmd, session, default_timeout):
    """Run one command and judge it."""
    if cmd.opts.get("skip"):
        return Result(cmd.line, cmd.text, "SKIP", reason="marked <!-- proof: skip -->")
    began = time.monotonic()
    code, output, reason = session.run(cmd.text, cmd.opts.get("timeout", default_timeout))
    output = output[:MAX_OUTPUT].decode("utf-8", "replace")
    res = Result(cmd.line, cmd.text, "PASS", code, round(time.monotonic() - began, 2), reason, output)
    wants_fail = cmd.opts.get("expect-fail", False)
    if code is None:
        res.status = "FAIL"
    elif (code != 0) != wants_fail:
        res.status = "FAIL"
        res.reason = f"exit {code}, expected " + ("non-zero" if wants_fail else "0")
        res.reason += f" ({HINTS[code]})" if code in HINTS else ""
    if cmd.expected is not None and not cmd.opts.get("ignore-output"):
        want, got = normalise(cmd.expected), normalise(output.split("\n"))
        if not output_matches(want, got, cmd.opts.get("regex", False)):
            res.status = "FAIL"
            res.reason = res.reason or "output differs from the README"
            res.diff = list(difflib.unified_diff(aligned(want, got, cmd.opts.get("regex", False)), got,
                                                 "README", "actual", lineterm="", n=2))[2:42]
    return res


def report(results, name, elapsed, colour):
    paint = {"PASS": "32", "FAIL": "31", "SKIP": "33"}
    for r in results:
        tag = f"\x1b[{paint[r.status]}m{r.status}\x1b[0m" if colour else r.status
        first = r.command.split("\n")[0] + (" ..." if "\n" in r.command else "")
        first = first if len(first) <= 70 else first[:67] + "..."
        print(f"{tag}  {name}:{r.line:<4} $ {first}" + (f"  ({r.seconds}s)" if r.status != "SKIP" else ""))
        if r.status == "FAIL":
            print(f"      {r.reason}")
            for row in r.diff or [t for t in r.output.rstrip("\n").split("\n")[-8:] if t]:
                print(f"      | {row}")
    n = {s: sum(r.status == s for r in results) for s in paint}
    print(f"{n['PASS']} passed, {n['FAIL']} failed, {n['SKIP']} skipped in {elapsed:.1f}s")


def find_readme(path):
    if os.path.isfile(path):
        return os.path.dirname(os.path.abspath(path)), path
    for name in README_NAMES:
        if os.path.isfile(os.path.join(path, name)):
            return path, os.path.join(path, name)
    return path, None


def main(argv=None):
    ap = argparse.ArgumentParser(prog="readme-proof", description=__doc__.split("\n")[0])
    ap.add_argument("path", nargs="?", default=".", help="repository directory or README file (default: .)")
    ap.add_argument("--dry-run", action="store_true", help="list the commands that would run, run nothing")
    ap.add_argument("--json", action="store_true", help="machine-readable results on stdout")
    ap.add_argument("--keep", action="store_true", help="keep the temporary copy for inspection")
    ap.add_argument("--clean", action="store_true", help="test a fresh `git clone` (committed files only)")
    ap.add_argument("--timeout", type=float, default=60, help="seconds per command (default 60)")
    ap.add_argument("-x", "--fail-fast", action="store_true", help="stop at the first failure")
    args = ap.parse_args(argv)
    shell = shutil.which("bash") or shutil.which("sh")
    root, readme = find_readme(args.path)
    if not readme or not shell:
        print(f"readme-proof: {'no README found in ' + repr(args.path) if not readme else 'no sh/bash found'}",
              file=sys.stderr)
        return 2
    try:
        with open(readme, "rb") as fh:
            text = fh.read(MAX_README).decode("utf-8", "replace").replace("\r\n", "\n")
    except OSError as err:  # unreadable file, or a directory named README.md
        print(f"readme-proof: cannot read {readme}: {err.strerror}", file=sys.stderr)
        return 2
    commands, warnings = parse_readme(text, shell)
    for w in warnings:
        print(f"readme-proof: warning: {w}", file=sys.stderr)
    name = os.path.relpath(readme, root) if os.path.isdir(args.path) else readme
    if args.dry_run:
        for c in commands:
            where, pad = f"{name}:{c.line}", "\n" + " " * (len(name) + 20)
            print(f"{where:{len(name) + 5}} {' '.join(sorted(c.opts)) or '-':12} $ {c.text.replace(chr(10), pad)}")
            for row in c.expected or []:
                print(f"{'':{len(name) + 20}}{row}")
        return 0
    if not commands:
        print(f"readme-proof: {name}: no shell or console blocks, nothing to prove", file=sys.stderr)
        return 0
    workdir, began, results = prepare_copy(root, args.clean), time.monotonic(), []
    session = Session(shell, workdir)
    try:
        for cmd in commands:
            results.append(check(cmd, session, args.timeout))
            if args.fail_fast and results[-1].status == "FAIL":
                break
    finally:
        session.stop()
        if not args.keep:
            shutil.rmtree(os.path.dirname(workdir), ignore_errors=True)
    failed = sum(r.status == "FAIL" for r in results)
    if args.json:
        json.dump({"readme": name, "workdir": workdir if args.keep else None, "failed": failed,
                   "passed": sum(r.status == "PASS" for r in results), "results": [asdict(r) for r in results]},
                  sys.stdout, indent=2)
        print()
    else:
        report(results, name, time.monotonic() - began, sys.stdout.isatty() and "NO_COLOR" not in os.environ)
        if args.keep:
            print(f"kept: {workdir}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
