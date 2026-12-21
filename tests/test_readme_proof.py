"""Tests for readme_proof. Run from the repo root: python3 -m unittest discover -s tests"""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import readme_proof as rp  # noqa: E402

SHELL = shutil.which("bash") or shutil.which("sh")
FENCE = "`" * 3


def md(*blocks):
    """Build a README from (lang, body) pairs or raw strings."""
    out = []
    for b in blocks:
        out.append(b if isinstance(b, str) else f"{FENCE}{b[0]}\n{b[1]}\n{FENCE}")
    return "\n".join(out) + "\n"


def parse(text):
    return rp.parse_readme(text, SHELL)


class Repo:
    """A temp repository with a README, plus a helper to run the CLI on it."""

    def __init__(self, readme, binary=False):
        self.dir = tempfile.mkdtemp(prefix="rp-test-")
        with open(os.path.join(self.dir, "README.md"), "wb" if binary else "w") as fh:
            fh.write(readme)

    def run(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = rp.main([*args, self.dir])
        return code, out.getvalue(), err.getvalue()

    def close(self):
        shutil.rmtree(self.dir, ignore_errors=True)


class ParseTests(unittest.TestCase):
    def test_shell_block_one_command_per_statement(self):
        cmds, _ = parse(md(("sh", "# setup\necho a\n\necho b")))
        self.assertEqual([(c.line, c.text) for c in cmds], [(3, "echo a"), (5, "echo b")])
        self.assertIsNone(cmds[0].expected)

    def test_multiline_constructs_stay_together(self):
        body = "for i in 1 2; do\n  echo $i\ndone\ncat <<EOF\nhi\nEOF\necho a \\\n  b"
        cmds, _ = parse(md(("bash", body)))
        self.assertEqual(len(cmds), 3)
        self.assertTrue(cmds[1].text.endswith("EOF"))

    def test_console_block_expected_output_and_continuation(self):
        cmds, _ = parse(md(("console", "$ echo a \\\n> b\na b\n$ true")))
        self.assertEqual(cmds[0].text, "echo a \\\nb")
        self.assertEqual(cmds[0].expected, ["a b"])
        self.assertEqual(cmds[1].expected, [])

    def test_dollar_amounts_in_output_are_not_prompts(self):
        cmds, _ = parse(md(("console", "$ echo '$5.00'\n$5.00")))
        self.assertEqual(len(cmds), 1)
        self.assertEqual(cmds[0].expected, ["$5.00"])

    def test_prompt_inside_sh_block_means_console(self):
        cmds, _ = parse(md(("sh", "$ echo hi\nhi")))
        self.assertEqual(cmds[0].expected, ["hi"])

    def test_non_shell_blocks_ignored_unless_opted_in(self):
        text = md(("python", "print(1)"), ("", "echo plain"), "<!-- proof: run -->", ("text", "echo opted"))
        cmds, _ = parse(text)
        self.assertEqual([c.text for c in cmds], ["echo opted"])

    def test_markers_apply_to_next_block_only(self):
        text = md("<!-- proof: skip timeout=5 regex -->", ("sh", "echo a"), ("sh", "echo b"))
        cmds, _ = parse(text)
        self.assertEqual(cmds[0].opts, {"skip": True, "timeout": 5.0, "regex": True})
        self.assertEqual(cmds[1].opts, {})

    def test_marker_mentioned_in_prose_is_not_a_marker(self):
        cmds, _ = parse(md("Use `<!-- proof: skip -->` to skip a block.", ("sh", "echo a")))
        self.assertEqual(cmds[0].opts, {})

    def test_unknown_marker_and_unterminated_fence_warn(self):
        cmds, warnings = parse("<!-- proof: bogus -->\n" + FENCE + "sh\necho tail\n")
        self.assertEqual([c.text for c in cmds], ["echo tail"])
        self.assertEqual(len(warnings), 2)

    def test_tilde_and_longer_fences(self):
        text = "~~~sh\necho tilde\n~~~\n````console\n$ echo x\n```\nx\n````\n"
        cmds, _ = parse(text)
        self.assertEqual([c.text for c in cmds], ["echo tilde", "echo x"])
        self.assertEqual(cmds[1].expected, ["```", "x"])

    def test_garbage_does_not_crash(self):
        cmds, _ = parse("\x00\xff" * 1000 + "\n```sh\n")
        self.assertEqual(cmds, [])


class MatchTests(unittest.TestCase):
    def test_whitespace_and_colour_normalised(self):
        want = rp.normalise(["", "a   b  ", ""])
        got = rp.normalise(["\x1b[32ma b\x1b[0m", ""])
        self.assertTrue(rp.output_matches(want, got))

    def test_ellipsis_line_matches_any_number_of_lines(self):
        self.assertTrue(rp.output_matches(["a", "...", "z"], ["a", "b", "c", "z"]))
        self.assertTrue(rp.output_matches(["a", "...", "z"], ["a", "z"]))
        self.assertFalse(rp.output_matches(["a", "...", "z"], ["a", "b"]))
        self.assertTrue(rp.output_matches(["..."], []))

    def test_inline_ellipsis(self):
        self.assertTrue(rp.output_matches(["Ran ... tests in ...s"], ["Ran 12 tests in 0.3s"]))
        self.assertFalse(rp.output_matches(["Ran ... tests"], ["Ran 12 tests in 0.3s"]))

    def test_regex_mode_and_broken_regex(self):
        self.assertTrue(rp.output_matches([r"\d+ files"], ["42 files"], regex=True))
        self.assertFalse(rp.output_matches(["("], ["x"], regex=True))
        self.assertTrue(rp.output_matches(["("], ["("], regex=True))


    def test_diff_hides_lines_that_matched_a_wildcard(self):
        self.assertEqual(rp.aligned(["Ran ... tests", "...", "OK"], ["Ran 3 tests", "x", "FAILED"], False),
                         ["Ran 3 tests", "...", "OK"])


class RunTests(unittest.TestCase):
    def proof(self, readme, *args, binary=False):
        repo = Repo(readme, binary)
        self.addCleanup(repo.close)
        return repo, repo.run(*args)

    def test_state_carries_over_between_blocks(self):
        text = md(("sh", "mkdir sub && cd sub\nexport X=42"), ("console", "$ echo $X; basename $PWD\n42\nsub"))
        _, (code, out, _) = self.proof(text)
        self.assertEqual(code, 0, out)
        self.assertIn("3 passed, 0 failed", out)

    def test_failure_reports_readme_line_and_diff(self):
        text = md("intro", ("console", "$ echo hello\ngoodbye"))
        _, (code, out, _) = self.proof(text)
        self.assertEqual(code, 1)
        self.assertIn("FAIL  README.md:3", out)
        self.assertIn("-goodbye", out)
        self.assertIn("+hello", out)

    def test_exit_code_hint_and_expect_fail(self):
        text = md(("sh", "no_such_command_rp"), "<!-- proof: expect-fail -->", ("sh", "false"))
        _, (code, out, _) = self.proof(text, "--json")
        data = json.loads(out)
        self.assertEqual(code, 1)
        self.assertEqual([r["status"] for r in data["results"]], ["FAIL", "PASS"])
        self.assertIn("command not found", data["results"][0]["reason"])

    def test_timeout_kills_background_children_and_continues(self):
        text = md("<!-- proof: timeout=1 -->", ("sh", "sleep 30 &\nsleep 30"), ("sh", "echo after"))
        began = time.monotonic()
        _, (code, out, _) = self.proof(text, "--json")
        results = json.loads(out)["results"]
        self.assertLess(time.monotonic() - began, 10)
        self.assertIn("timed out", results[1]["reason"])
        self.assertEqual(results[2]["status"], "PASS")

    def test_cwd_survives_a_timeout(self):
        text = md(("sh", "mkdir d && cd d"), "<!-- proof: timeout=1 -->", ("sh", "sleep 5"),
                  ("console", "$ basename $PWD\nd"))
        _, (code, out, _) = self.proof(text, "--json")
        self.assertEqual(json.loads(out)["results"][-1]["status"], "PASS")

    def test_exit_in_readme_restarts_shell(self):
        _, (code, out, _) = self.proof(md(("sh", "exit 3\necho alive")), "--json")
        statuses = [r["status"] for r in json.loads(out)["results"]]
        self.assertEqual(statuses, ["FAIL", "PASS"])

    def test_stdin_readers_do_not_hang(self):
        _, (code, _, _) = self.proof(md(("sh", "cat\nread line || true")), "--timeout", "5")
        self.assertEqual(code, 0)

    def test_non_utf8_and_huge_output(self):
        text = md(("sh", "printf '\\377\\376\\n'\nhead -c 3000000 /dev/zero"))
        _, (code, out, _) = self.proof(text, "--json")
        data = json.loads(out)
        self.assertEqual(code, 0)
        self.assertLessEqual(len(data["results"][1]["output"]), rp.MAX_OUTPUT + 70000)

    def test_original_directory_is_never_touched(self):
        repo, (code, _, _) = self.proof(md(("sh", "touch created\nrm README.md")))
        self.assertEqual(code, 0)
        self.assertEqual(sorted(os.listdir(repo.dir)), ["README.md"])

    def test_dry_run_runs_nothing(self):
        repo, (code, out, _) = self.proof(md(("sh", "touch created")), "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("README.md:2", out)
        self.assertNotIn("created", os.listdir(repo.dir))

    def test_keep_leaves_workdir(self):
        _, (code, out, _) = self.proof(md(("sh", "touch made")), "--keep", "--json")
        workdir = json.loads(out)["workdir"]
        self.addCleanup(shutil.rmtree, os.path.dirname(workdir), True)
        self.assertTrue(os.path.exists(os.path.join(workdir, "made")))

    def test_fail_fast(self):
        _, (code, out, _) = self.proof(md(("sh", "false\necho never")), "-x", "--json")
        self.assertEqual(len(json.loads(out)["results"]), 1)

    def test_skip_marker(self):
        _, (code, out, _) = self.proof(md("<!-- proof: skip -->", ("sh", "false")))
        self.assertEqual(code, 0)
        self.assertIn("SKIP", out)

    def test_missing_readme_empty_and_binary(self):
        empty = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, empty, True)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(rp.main([empty]), 2)
        self.assertEqual(self.proof("# just prose\n")[1][0], 0)
        self.assertEqual(self.proof(os.urandom(4096), binary=True)[1][0], 0)

    def test_readme_file_path_argument(self):
        repo = Repo(md(("console", "$ ls README.md\nREADME.md")))
        self.addCleanup(repo.close)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = rp.main([os.path.join(repo.dir, "README.md")])
        self.assertEqual(code, 0, out.getvalue())


if __name__ == "__main__":
    unittest.main()
