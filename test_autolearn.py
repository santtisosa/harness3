"""Tests de harness-auto-learn (biblioteca estándar): python3 -m unittest test_autolearn.py"""
import json
import sys
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import nucleo  # noqa: E402
import autolearn as r  # noqa: E402

SKILL = "---\nname: tests-primero\ndescription: Usala cuando cambies lógica con tests\n---\nCorré los tests antes de terminar.\n"


class TreeValidation(unittest.TestCase):
    def test_accepts_skills_agents_and_prompt(self):
        tree = {
            "skills/tests-primero/SKILL.md": SKILL + "Usá scripts/run.sh.",
            "skills/tests-primero/scripts/run.sh": "go test ./...",
            "agents/revisor.md": "---\nname: revisor\ndescription: revisa diffs\n---\nRevisá.",
            "prompt.md": "Terminá siempre con los tests en verde.",
        }
        self.assertEqual(r.validate_tree(tree), [])

    def test_rejects_anything_outside_the_surface(self):
        for rel in ("settings.json", "hooks/pre.sh", "plugins/x/plugin.json", "../escape.md", "CLAUDE.md"):
            with self.subTest(rel=rel):
                self.assertTrue(r.validate_tree({rel: "x"}), rel)

    def test_rejects_skill_without_trigger_line(self):
        self.assertTrue(r.validate_tree({"skills/x/SKILL.md": "sin frontmatter"}))

    def test_rejects_named_script_that_does_not_exist(self):
        errors = r.validate_tree({"skills/x/SKILL.md": SKILL + "Corré check.py."})
        self.assertTrue(any("check.py" in e for e in errors))

    def test_prompt_limits(self):
        self.assertTrue(r.validate_tree({"prompt.md": "x" * (nucleo.PROMPT_MAX_CHARS + 1)}))
        self.assertTrue(r.validate_tree({"prompt.md": "hola {{name}}"}))

    def test_tree_diff_shows_only_changes(self):
        diff = r.tree_diff({"a.md": "1\n", "b.md": "x\n"}, {"a.md": "2\n", "b.md": "x\n"})
        self.assertIn("-1", diff)
        self.assertIn("+2", diff)
        self.assertNotIn("b.md", diff)


class Selection(unittest.TestCase):
    def cand(self, label, passed, total=3, changes=True, ok=True):
        return r.Candidate(label, ok, passed, total, "diff" if changes else "", changes)

    def test_red_never_beats_green(self):
        alive = r.check_gate([self.cand("R0", 3), self.cand("P1", 2), self.cand("F", 1)])
        self.assertEqual([c.label for c in alive], ["R0"])

    def test_tie_keeps_all_for_the_blind_selector(self):
        alive = r.check_gate([self.cand("R0", 3), self.cand("P1", 3), self.cand("P2", 1)])
        self.assertEqual(sorted(c.label for c in alive), ["P1", "R0"])

    def test_candidates_without_changes_are_out(self):
        self.assertEqual(r.check_gate([self.cand("R0", 3, changes=False)]), [])

    def test_anonymize_is_stable_and_hides_labels(self):
        cands = [self.cand(l, 3) for l in ("R0", "P1", "P2", "F")]
        a, b = r.anonymize(cands, "seed"), r.anonymize(list(reversed(cands)), "seed")
        self.assertEqual({k: v.label for k, v in a.items()}, {k: v.label for k, v in b.items()})
        self.assertEqual(sorted(a), ["A", "B", "C", "D"])

    def test_lesson_gate(self):
        full = {"situacion": "s", "leccion": "l", "evidencia": "e", "confianza": "media"}
        self.assertTrue(r.should_offer_lesson(full))
        self.assertFalse(r.should_offer_lesson({**full, "confianza": "baja"}))
        self.assertFalse(r.should_offer_lesson({**full, "evidencia": " "}))
        self.assertFalse(r.should_offer_lesson(None))


class Stream(unittest.TestCase):
    def lines(self, *events):
        return [json.dumps(e) for e in events]

    def test_reads_cost_structured_and_trajectory(self):
        out = r.parse_stream(self.lines(
            {"type": "system", "subtype": "init"},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "Miro el repo"},
                                                          {"type": "tool_use", "name": "Bash", "input": {"command": "go test ./..."}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "is_error": True, "content": "FAIL x"}]}},
            {"type": "result", "subtype": "success", "is_error": False, "total_cost_usd": 0.42,
             "result": "listo", "structured_output": {"keep_base": False, "notes": "n"}},
        ))
        self.assertTrue(out.ok)
        self.assertAlmostEqual(out.cost_usd, 0.42)
        self.assertEqual(out.structured["notes"], "n")
        self.assertIn("[ACCIÓN] Bash", out.trajectory)
        self.assertIn("[ERROR] FAIL x", out.trajectory)

    def test_budget_cut_is_not_ok_but_keeps_cost(self):
        out = r.parse_stream(self.lines({"type": "result", "subtype": "error_max_budget_usd", "is_error": True, "total_cost_usd": 2.5}))
        self.assertFalse(out.ok)
        self.assertEqual(out.cost_usd, 2.5)
        self.assertEqual(out.error, "error_max_budget_usd")

    def test_no_result_event(self):
        self.assertFalse(r.parse_stream(["basura"]).ok)


class Install(unittest.TestCase):
    def test_only_changed_files_are_written(self):
        import os, subprocess, tempfile
        with tempfile.TemporaryDirectory() as d:
            wt = Path(d)
            subprocess.run(["git", "init", "-q"], cwd=wt, check=True)
            run_sh = wt / ".claude/skills/a/run.sh"
            run_sh.parent.mkdir(parents=True)
            run_sh.write_text("echo hi\n")
            run_sh.chmod(0o755)
            (wt / ".claude/skills/a/SKILL.md").write_text(SKILL)
            (wt / ".claude/agents").mkdir(parents=True)
            (wt / ".claude/agents/viejo.md").write_text("x")
            base = {"skills/a/run.sh": "echo hi\n", "skills/a/SKILL.md": SKILL, "agents/viejo.md": "x"}
            tree = {"skills/a/run.sh": "echo hi\n", "skills/a/SKILL.md": SKILL + "más\n", "prompt.md": "p"}
            extra = r.install_tree(wt, tree, base)
            self.assertEqual(extra, "p")
            self.assertTrue(os.access(run_sh, os.X_OK), "el script sin cambios conserva +x")
            self.assertTrue((wt / ".claude/skills/a/SKILL.md").read_text().endswith("más\n"))
            self.assertFalse((wt / ".claude/agents/viejo.md").exists())


class Isolation(unittest.TestCase):
    def test_missing_transcript_is_unverified_not_clean(self):
        self.assertIsNone(r.leaked_memory("00000000-no-existe"))

    def test_denials_are_read(self):
        out = r.parse_stream([json.dumps({"type": "result", "subtype": "success", "total_cost_usd": 0,
            "permission_denials": [{"tool_name": "Bash", "tool_input": {"command": "python3 x.py"}}]})])
        self.assertEqual(out.denials, ["Bash(python3 x.py)"])


class Modo(unittest.TestCase):
    def test_default_on_off_per_repo_and_hook(self):
        import io, subprocess, tempfile, contextlib
        import modo
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as state:
            repo = Path(d)
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
            modo.MODE_DIR = Path(state) / "off"

            def hook_says() -> str:
                out = io.StringIO()
                with contextlib.redirect_stdout(out), unittest.mock.patch("sys.stdin", io.StringIO(json.dumps({"prompt": "arreglá x", "cwd": str(repo)}))):
                    modo.hook()
                return out.getvalue()

            self.assertIn("activo", modo.command("status", repo))
            self.assertIn("MODO HARNESS2", hook_says(), "activo por defecto")
            modo.command("off", repo)
            self.assertEqual(hook_says(), "", "apagado en este repo no recuerda nada")
            modo.command("on", repo)
            self.assertIn("MODO HARNESS2", hook_says())


class Args(unittest.TestCase):
    def test_excludes_global_memory_files(self):
        args = r.claude_args(model="sonnet", tools="Read", turns=5, budget=1.0)
        settings = json.loads(args[args.index("--settings") + 1])
        self.assertIn(str(Path.home() / ".claude" / "CLAUDE.md"), settings["claudeMdExcludes"])

    def test_leak_scan_reads_transcripts(self):
        import tempfile, uuid
        sid = str(uuid.uuid4())
        d = Path.home() / ".claude" / "projects" / f"harness-auto-learn-test-{sid[:8]}"
        d.mkdir(parents=True)
        try:
            line = json.dumps({"content": f"Contents of {Path.home()}/.claude/CLAUDE.md (user's private global instructions)"})
            (d / f"{sid}.jsonl").write_text(line + "\n", encoding="utf-8")
            self.assertEqual(r.leaked_memory(sid), [f"{Path.home()}/.claude/CLAUDE.md"])
        finally:
            (d / f"{sid}.jsonl").unlink()
            d.rmdir()

    def test_runs_live_outside_dot_claude(self):
        # Dentro de ~/.claude, Claude Code carga tu CLAUDE.md global como CLAUDE.md de carpeta padre.
        self.assertNotIn(Path.home() / ".claude", r.RUNS.parents)

    def test_isolated_and_never_bypass(self):
        args = r.claude_args(model="sonnet", tools="Read", turns=5, budget=1.0, append="x", schema={"type": "object"})
        joined = " ".join(args)
        self.assertIn("--setting-sources project,local", joined)
        self.assertIn("--max-budget-usd 1.00", joined)
        self.assertNotIn("bypassPermissions", joined)
        self.assertIn("Bash(git push *)", args[args.index("--disallowedTools") + 1])


if __name__ == "__main__":
    unittest.main()
