#!/usr/bin/env python3
"""harness-auto-learn: la idea de Harness² (google-research/harness2, Apache 2.0) para Claude Code.

Para una tarea:
  referencia (R0) -> editor de método (E1) y de dominio (E2) -> pruebas (P1, P2)
  -> compositor (C) -> corrida final (F) -> selección por checks -> reflector (L).

Cada corrida es `claude -p` en su propio worktree, sin tu config global
(--setting-sources project,local). El harness que se edita es:
  harness/skills/<n>/...   -> .claude/skills/<n>/ del worktree
  harness/agents/<n>.md    -> .claude/agents/<n>.md
  harness/prompt.md        -> --append-system-prompt
Nada de hooks, settings, plugins ni permisos.

Solo biblioteca estándar. Subcomandos: run, status, adopt, lesson, limpiar.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field, asdict
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent
# Fuera de ~/.claude a propósito: Claude Code sube por las carpetas padre buscando CLAUDE.md,
# y un worktree dentro de ~/.claude carga tu CLAUDE.md y tus rules globales (verificado en el transcript).
HOME = Path.home() / ".harness-auto-learn"
RUNS = HOME / "runs"
LIB = HOME / "lib"

EXECUTOR_MODEL = "sonnet"
EDITOR_MODEL = "opus"
DEFAULT_BUDGET = 20.0
# Por debajo de esto no vale la pena lanzar otra etapa: se elige con lo que hay.
MIN_STAGE_USD = 1.0
EXECUTOR_TURNS = 80
EDITOR_TURNS = 40
CHECK_TIMEOUT_S = 15 * 60
PROPOSAL_ATTEMPTS = 2

# Mismas listas que el Harness de Jig (probadas en corridas reales).
ALLOWED_TOOLS = (
    "Read,Edit,Write,Glob,Grep,TodoWrite,"
    "Bash(git diff *),Bash(git diff),Bash(git status*),Bash(git log *),Bash(git show *),Bash(ls *),Bash(echo *),"
    "Bash(npm test *),Bash(npm run test*),Bash(npm run lint*),Bash(npm run build*),Bash(npm run typecheck*),"
    "Bash(pnpm test*),Bash(pnpm run test*),Bash(pnpm run lint*),Bash(pnpm run build*),Bash(npx tsc *),Bash(npx vitest *),"
    "Bash(go test *),Bash(go vet *),Bash(go build *),Bash(cargo test *),Bash(cargo check *),Bash(cargo clippy *),"
    "Bash(make test*),Bash(make lint*),Bash(make build*),Bash(python3 -m pytest*),Bash(python3 -m unittest*)"
)
# Scripts de las skills del harness (los escriben los editores). Corren sin supervisión dentro del worktree,
# por eso los worktrees NO reciben copias de tus .env (decisión del 2026-12-06).
SKILL_SCRIPT_TOOLS = (
    ",Bash(bash .claude/skills/*),Bash(sh .claude/skills/*),Bash(python3 .claude/skills/*),Bash(./.claude/skills/*)"
)
DISALLOWED_TOOLS = (
    "Bash(git push *),Bash(git push:*),Bash(git merge *),Bash(git reset --hard *),Bash(git commit *),"
    "Bash(git checkout -- *),Bash(git -c *),Bash(git * --output*),Bash(git * -o *),Bash(rm -rf *),"
    "Bash(curl *),Bash(wget *),WebFetch,WebSearch"
)
EDITOR_TOOLS = "Read,Edit,Write,Glob,Grep"
EXECUTOR_RULES = (
    "Trabajás solo, en una rama propia (un worktree). No hagas commit, push ni merge: eso lo decide la persona. "
    "Hacé cambios chicos y verificables, corré los tests que correspondan y al terminar resumí en español "
    "qué cambiaste, qué riesgos ves y qué tests corriste con su resultado."
)
ISOLATION_ENV = {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
# Tu home es carpeta padre de los worktrees: sin esto, Claude Code carga ~/.claude/CLAUDE.md y
# ~/.claude/rules como CLAUDE.md "de proyecto" aunque --setting-sources excluya user (verificado).
ISOLATION_SETTINGS = {
    "claudeMdExcludes": [
        str(Path.home() / ".claude" / "CLAUDE.md"),
        str(Path.home() / ".claude" / "CLAUDE.local.md"),
        str(Path.home() / ".claude" / "rules" / "**"),
        str(Path.home() / "CLAUDE.md"),
    ]
}
GIT_ID = ["-c", "user.name=harness-auto-learn", "-c", "user.email=harness-auto-learn@local"]

from nucleo import (  # noqa: E402  (núcleo puro, separado para que este archivo no pase de 800 líneas)
    Candidate, RunOutcome, anonymize, check_gate, parse_stream,
    read_tree, should_offer_lesson, tree_diff, validate_tree, write_tree,
)


# ---------------------------------------------------------------- git / worktrees


def sh(args: list[str], cwd: Path, check: bool = True, timeout: int | None = None) -> str:
    proc = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    if check and proc.returncode != 0:
        raise RuntimeError(f"{' '.join(args)}: {proc.stderr.strip() or proc.stdout.strip()}")
    return proc.stdout


def repo_root(cwd: Path) -> Path:
    return Path(sh(["git", "rev-parse", "--show-toplevel"], cwd).strip())


def repo_key(root: Path) -> str:
    return f"{root.name}-{hashlib.sha1(str(root).encode()).hexdigest()[:6]}"


def add_worktree(root: Path, run_id: str, stage: str, base: str) -> Path:
    dest = RUNS / run_id / stage
    sh(["git", "worktree", "add", "-q", "-b", f"autolearn/{run_id}/{stage}", str(dest), base], root)
    # Sin copiar .env*: los scripts de skills corren sin supervisión y no tienen que ver tus secretos.
    nm = root / "node_modules"
    if nm.is_dir() and not (dest / "node_modules").exists():
        (dest / "node_modules").symlink_to(nm)
    return dest


def harness_of(checkout: Path) -> dict[str, str]:
    """Harness de un checkout: sus skills y agentes del proyecto (sin prompt extra)."""
    tree = {}
    for sub in ("skills", "agents"):
        for rel, text in read_tree(checkout / ".claude" / sub).items():
            tree[f"{sub}/{rel}"] = text
    return tree


def harness_at(root: Path, commit: str) -> dict[str, str]:
    """Harness tal como está en un commit (sin tocar tu árbol de trabajo)."""
    tree = {}
    for sub in ("skills", "agents"):
        names = sh(["git", "ls-tree", "-r", "--name-only", commit, "--", f".claude/{sub}"], root, check=False).split("\n")
        for name in filter(None, names):
            tree[name.removeprefix(".claude/")] = sh(["git", "show", f"{commit}:{name}"], root, check=False)
    return tree


def install_tree(worktree: Path, tree: dict[str, str], base: dict[str, str]) -> str:
    """Aplica al worktree solo lo que la variante cambió respecto del harness base, y lo commitea aparte.

    Los archivos sin cambios quedan como los dejó git (permisos de ejecución y binarios intactos).
    Devuelve el prompt extra.
    """
    for rel in base:
        if rel not in tree:
            (worktree / ".claude" / rel).unlink(missing_ok=True)
    for rel, text in tree.items():
        if not rel.startswith(("skills/", "agents/")) or base.get(rel) == text:
            continue
        dest = worktree / ".claude" / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")
        if dest.suffix in (".sh", ".py"):
            dest.chmod(0o755)
    sh(["git", "add", "-A", ".claude"], worktree, check=False)
    sh(["git", *GIT_ID, "commit", "-q", "--allow-empty", "-m", "harness-auto-learn: harness"], worktree)
    return tree.get("prompt.md", "")


def commit_work(worktree: Path, stage: str) -> tuple[str, str]:
    """Commitea lo que hizo el agente. Devuelve (sha, diff del código)."""
    sh(["git", "add", "-A", "--", ".", ":(exclude)node_modules", ":(exclude,glob)**/__pycache__/**", ":(exclude,glob)**/.DS_Store"], worktree)
    sh(["git", *GIT_ID, "commit", "-q", "--allow-empty", "-m", f"harness-auto-learn: cambios ({stage})"], worktree)
    sha = sh(["git", "rev-parse", "HEAD"], worktree).strip()
    return sha, sh(["git", "show", "--format=", "HEAD"], worktree)


def run_checks(worktree: Path, checks: list[str]) -> list[dict]:
    results = []
    for cmd in checks:
        started = time.time()
        try:
            proc = subprocess.run(cmd, shell=True, cwd=worktree, capture_output=True, text=True, timeout=CHECK_TIMEOUT_S)
            ok, tail = proc.returncode == 0, (proc.stdout + proc.stderr)[-2000:]
        except subprocess.TimeoutExpired:
            ok, tail = False, f"timeout ({CHECK_TIMEOUT_S} s)"
        results.append({"cmd": cmd, "ok": ok, "secs": round(time.time() - started, 1), "tail": tail})
    return results


# ---------------------------------------------------------------- claude -p


def claude_args(*, model: str, tools: str, turns: int, budget: float, append: str = "", schema: dict | None = None,
                session_id: str = "") -> list[str]:
    args = [
        "claude", "-p", "--output-format", "stream-json", "--verbose",
        "--model", model,
        "--settings", json.dumps(ISOLATION_SETTINGS),
        "--permission-mode", "acceptEdits", "--permission-prompts", "none",
        "--setting-sources", "project,local",
        "--max-turns", str(turns), "--max-budget-usd", f"{max(budget, 0.05):.2f}",
        "--allowedTools", tools, "--disallowedTools", DISALLOWED_TOOLS,
    ]
    if append:
        args += ["--append-system-prompt", append]
    if schema:
        args += ["--json-schema", json.dumps(schema)]
    if session_id:
        args += ["--session-id", session_id]
    return args


LEAKS: set[str] = set()  # archivos globales que se colaron en alguna corrida de este proceso
UNVERIFIED: set[str] = set()  # corridas cuyo transcript no apareció (aislamiento sin verificar)


def leaked_memory(session_id: str) -> list[str] | None:
    """Archivos de memoria de tu home que se colaron en una corrida.

    [] = verificado limpio. None = no se encontró el transcript: NO verificado (no es lo mismo que limpio).
    """
    home = Path.home()
    transcripts = list((home / ".claude" / "projects").glob(f"*/{session_id}.jsonl"))
    if not transcripts:
        return None
    found = set()
    for transcript in transcripts:
        text = transcript.read_text(encoding="utf-8", errors="replace")
        found.update(re.findall(r"Contents of (" + re.escape(str(home)) + r"/(?:\.claude/|CLAUDE)[^\s]*?) \(", text))
    return sorted(found)


def claude(cwd: Path, prompt: str, log: Path, **opts) -> RunOutcome:
    env = {**os.environ, **ISOLATION_ENV}
    session_id = str(uuid.uuid4())
    proc = subprocess.run(claude_args(session_id=session_id, **opts), cwd=cwd, input=prompt, capture_output=True, text=True, env=env)
    log.write_text(proc.stdout + ("\n# stderr\n" + proc.stderr if proc.stderr.strip() else ""), encoding="utf-8")
    out = parse_stream(proc.stdout.splitlines())
    if not out.ok and out.error == "la corrida terminó sin evento result":
        out.error = proc.stderr.strip()[-500:] or f"exit {proc.returncode}"
    leaks = leaked_memory(session_id)
    if leaks is None:
        UNVERIFIED.add(log.stem)
        print(f"AVISO: no encontré el transcript de {log.stem}; su aislamiento no está verificado.", flush=True)
    elif leaks:
        out.leaks = leaks
        LEAKS.update(leaks)
        print(f"AVISO: se colaron archivos globales en una corrida: {', '.join(leaks)}", flush=True)
    return out


def prompt_file(name: str, **values: str) -> str:
    text = (SKILL_DIR / "prompts" / f"{name}.md").read_text(encoding="utf-8")
    for key, val in values.items():
        text = text.replace("{" + key + "}", val)
    return text


NOTES_SCHEMA = {
    "type": "object",
    "properties": {
        "keep_base": {"type": "boolean", "description": "true si no hay cambio defendible"},
        "notes": {"type": "string", "description": "una línea por decisión: cambio, motivo y el momento de la trayectoria que lo respalda"},
    },
    "required": ["keep_base", "notes"],
}
SELECT_SCHEMA = {
    "type": "object",
    "properties": {"why": {"type": "string"}, "choice": {"type": "string"}},
    "required": ["why", "choice"],
}
REFLECT_SCHEMA = {
    "type": "object",
    "properties": {
        "edits": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "componente": {"type": "string"},
                    "cambio": {"type": "string"},
                    "observado": {"type": "string"},
                    "veredicto": {"type": "string", "enum": ["ayudó", "empeoró", "sin efecto observado", "confundido"]},
                },
                "required": ["componente", "cambio", "observado", "veredicto"],
            },
        },
        "leccion": {
            "type": ["object", "null"],
            "properties": {
                "situacion": {"type": "string"},
                "leccion": {"type": "string"},
                "evidencia": {"type": "string"},
                "confianza": {"type": "string", "enum": ["alta", "media", "baja"]},
            },
        },
    },
    "required": ["edits", "leccion"],
}


# ---------------------------------------------------------------- orquestación


@dataclass
class Stage:
    label: str
    kind: str  # exec | editor | select | reflect
    cost_usd: float = 0.0
    ok: bool = False
    error: str = ""
    notes: str = ""
    sha: str = ""
    checks: list = field(default_factory=list)
    tree_diff: str = ""
    denials: list = field(default_factory=list)


def run_parallel(jobs: list) -> None:
    threads = [threading.Thread(target=job) for job in jobs]
    for t in threads:
        t.start()
    for t in threads:
        t.join()


class Run:
    def __init__(self, root: Path, task: str, checks: list[str], budget: float, executor: str):
        self.root, self.task, self.checks, self.budget, self.executor = root, task, checks, budget, executor
        self.id = time.strftime("%Y%m%d-%H%M%S")
        self.dir = RUNS / self.id
        self.stages: dict[str, Stage] = {}
        self.trees: dict[str, dict[str, str]] = {}
        self.outcomes: dict[str, RunOutcome] = {}
        self.diffs: dict[str, str] = {}
        self.lock = threading.Lock()
        self.base = sh(["git", "rev-parse", "HEAD"], root).strip()
        self.start: dict[str, str] = {}

    def spent(self) -> float:
        return sum(s.cost_usd for s in list(self.stages.values()))

    def left(self) -> float:
        return self.budget - self.spent()

    def log(self, msg: str) -> None:
        line = f"[{time.strftime('%H:%M:%S')}] {msg}"
        print(line, flush=True)
        with open(self.dir / "progress.log", "a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    def save(self, extra: dict | None = None) -> None:
        data = {
            "id": self.id, "repo": str(self.root), "base": self.base, "task": self.task, "checks": self.checks,
            "budget_usd": self.budget, "spent_usd": round(self.spent(), 4),
            "stages": {k: asdict(v) for k, v in list(self.stages.items())}, "leaks": sorted(LEAKS), "unverified": sorted(UNVERIFIED), **(extra or {}),
        }
        (self.dir / "result.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def add_stage(self, label: str, kind: str) -> Stage:
        st = Stage(label, kind)
        with self.lock:
            self.stages[label] = st
        return st

    # -- una corrida de la tarea con un harness
    def execute(self, label: str, tree: dict[str, str], share: float) -> None:
        st = self.add_stage(label, "exec")
        try:
            wt = add_worktree(self.root, self.id, label, self.base)
            extra = install_tree(wt, tree, self.start)
            self.trees[label] = tree
            (self.dir / "trees" / label).mkdir(parents=True, exist_ok=True)  # también vacío (R0 sin harness)
            write_tree(self.dir / "trees" / label, tree)  # sobrevive a limpiar; lo usan adopt y lesson
            append = EXECUTOR_RULES + ("\n\n" + extra if extra.strip() else "")
            tools = ALLOWED_TOOLS + SKILL_SCRIPT_TOOLS + "".join(f",Bash({c}*)" for c in self.checks)
            out = claude(wt, self.task, self.dir / f"{label}.jsonl", model=self.executor, tools=tools,
                         turns=EXECUTOR_TURNS, budget=share, append=append)
            st.cost_usd, st.ok, st.error, st.denials = out.cost_usd, out.ok, out.error, out.denials
            self.outcomes[label] = out
            st.sha, self.diffs[label] = commit_work(wt, label)
            st.checks = run_checks(wt, self.checks)
            self.log(f"{label}: {'ok' if st.ok else st.error} · US$ {st.cost_usd:.2f} · checks {sum(c['ok'] for c in st.checks)}/{len(st.checks)}")
        except Exception as exc:  # una etapa caída no tumba el resto
            st.error = str(exc)
            self.log(f"{label}: falló ({exc})")

    def evidence(self, labels: list[str], workdir: Path) -> None:
        """Escribe la evidencia de las corridas como archivos (el prompt solo apunta a ellos)."""
        ev = workdir / "evidencia"
        ev.mkdir(parents=True, exist_ok=True)
        (ev / "tarea.md").write_text(self.task, encoding="utf-8")
        for label in labels:
            st, out = self.stages.get(label), self.outcomes.get(label)
            if not st:
                continue
            d = ev / "corridas" / label
            d.mkdir(parents=True, exist_ok=True)
            (d / "trayectoria.md").write_text(out.trajectory if out else "(sin trayectoria)", encoding="utf-8")
            (d / "cambios.diff").write_text(self.diffs.get(label, ""), encoding="utf-8")
            checks = "\n".join(f"- {'✓' if c['ok'] else '✗'} `{c['cmd']}`\n```\n{c['tail'][-800:]}\n```" for c in st.checks)
            (d / "checks.md").write_text(checks or "(sin checks)", encoding="utf-8")
            if label != "R0" and label in self.trees and "R0" in self.trees:
                (d / "harness.diff").write_text(tree_diff(self.trees["R0"], self.trees[label]), encoding="utf-8")
        lib = LIB / repo_key(self.root)
        if (lib / "INDEX.md").exists():
            shutil.copytree(lib, ev / "libreria", dirs_exist_ok=True)

    # -- una sesión de editor (método, dominio o compositor)
    def propose(self, label: str, prompt_name: str, start: dict[str, str], labels: list[str], share: float) -> dict[str, str] | None:
        st = self.add_stage(label, "editor")
        work = Path(tempfile.mkdtemp(prefix=f"{label}-", dir=self.dir))
        self.evidence(labels, work)
        reason = ""
        for attempt in range(1, PROPOSAL_ATTEMPTS + 1):
            shutil.rmtree(work / "harness", ignore_errors=True)
            write_tree(work / "harness", start)
            prompt = prompt_file(prompt_name)
            if reason:
                prompt += f"\n\nEL INTENTO ANTERIOR FUE RECHAZADO: {reason}\nCorregilo."
            out = claude(work, prompt, self.dir / f"{label}.a{attempt}.jsonl", model=EDITOR_MODEL,
                         tools=EDITOR_TOOLS, turns=EDITOR_TURNS, budget=share - st.cost_usd, schema=NOTES_SCHEMA)
            st.cost_usd += out.cost_usd
            if not out.ok or not out.structured:
                st.error = out.error or "sin salida estructurada"
                break
            st.notes = out.structured.get("notes", "")
            if out.structured.get("keep_base"):
                st.ok, st.error = True, ""
                self.log(f"{label}: KEEP_BASE · US$ {st.cost_usd:.2f}")
                return None
            tree = read_tree(work / "harness")
            errors = validate_tree(tree)
            if not errors and tree != start:
                st.ok, st.error, st.tree_diff = True, "", tree_diff(start, tree)
                self.log(f"{label}: propuesta ok · US$ {st.cost_usd:.2f}")
                return tree
            reason = " ".join(errors) or "no cambiaste nada en harness/ y no marcaste keep_base."
            st.error = reason
        self.log(f"{label}: sin propuesta válida ({st.error})")
        return None

    def select(self, labels: list[str]) -> tuple[str | None, str]:
        cands = []
        for label in labels:
            st = self.stages[label]
            code = self.diffs.get(label, "")
            cands.append(Candidate(label, st.ok, sum(c["ok"] for c in st.checks), len(st.checks), code, bool(code.strip())))
        alive = check_gate(cands)
        if not alive:
            return None, "Ningún candidato produjo cambios."
        if len(alive) == 1:
            return alive[0].label, f"Es el que pasa más checks ({alive[0].checks_passed}/{alive[0].checks_total})."
        fallback = sorted(alive, key=lambda c: c.label)[0].label
        if self.left() < MIN_STAGE_USD:
            return fallback, "Empate en checks y sin presupuesto para el selector: el primero."
        ids = anonymize(alive, f"{self.id}|{self.task}")
        work = self.dir / "seleccion"
        (work / "candidatos").mkdir(parents=True, exist_ok=True)
        (work / "tarea.md").write_text(self.task, encoding="utf-8")
        for cid, c in ids.items():
            (work / "candidatos" / f"{cid}.diff").write_text(c.diff, encoding="utf-8")
        st = self.add_stage("S", "select")
        out = claude(work, prompt_file("selector", ids=", ".join(ids)), self.dir / "S.jsonl", model=EDITOR_MODEL,
                     tools="Read,Glob,Grep", turns=20, budget=min(self.left(), 3.0), schema=SELECT_SCHEMA)
        st.cost_usd, st.ok, st.error = out.cost_usd, out.ok, out.error
        choice = str((out.structured or {}).get("choice", "")).strip().upper()[:1]
        if choice in ids:
            st.notes = out.structured.get("why", "")
            return ids[choice].label, st.notes
        st.error = st.error or "el selector no eligió un id válido"
        return fallback, "El selector falló: el primero entre los empatados."

    def reflect(self, chosen: str, labels: list[str]) -> dict | None:
        if self.left() < MIN_STAGE_USD:
            return None
        work = self.dir / "reflexion"
        work.mkdir(exist_ok=True)
        self.evidence(labels, work)
        (work / "evidencia" / "elegido.md").write_text(f"Se eligió {chosen}.\n", encoding="utf-8")
        st = self.add_stage("L", "reflect")
        out = claude(work, prompt_file("reflector"), self.dir / "L.jsonl", model=EDITOR_MODEL, tools="Read,Glob,Grep",
                     turns=30, budget=min(self.left(), 4.0), schema=REFLECT_SCHEMA)
        st.cost_usd, st.ok, st.error = out.cost_usd, out.ok, out.error
        return out.structured

    def go(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        self.save()
        self.log(f"harness-auto-learn {self.id} · base {self.base[:8]} · tope US$ {self.budget:.2f}")

        start = self.start = harness_at(self.root, self.base)
        self.execute("R0", start, self.left() * 0.25)
        self.save()

        proposals: dict[str, dict[str, str] | None] = {}
        if "R0" in self.outcomes and self.left() >= 2 * MIN_STAGE_USD:
            share = self.left() * 0.15
            run_parallel([
                lambda: proposals.__setitem__("E1", self.propose("E1", "metodo", start, ["R0"], share)),
                lambda: proposals.__setitem__("E2", self.propose("E2", "dominio", start, ["R0"], share)),
            ])
            self.save()

        probes = [(f"P{i}", proposals.get(f"E{i}")) for i in (1, 2) if proposals.get(f"E{i}")]
        if probes and self.left() >= MIN_STAGE_USD:
            share = self.left() * 0.5 / len(probes)
            run_parallel([lambda l=l, t=t: self.execute(l, t, share) for l, t in probes])
            self.save()

        executed = [l for l in ("R0", "P1", "P2") if l in self.stages and self.stages[l].sha]
        if len(executed) > 1 and self.left() >= 2 * MIN_STAGE_USD:
            final = self.propose("C", "compositor", start, executed, self.left() * 0.3)
            if final and final not in proposals.values():
                self.execute("F", final, self.left() * 0.8)
            self.save()

        candidates = [l for l in ("R0", "P1", "P2", "F") if l in self.stages and self.stages[l].sha]
        chosen, why = self.select(candidates)
        self.log(f"elegido: {chosen} · {why}")
        lesson = self.reflect(chosen, candidates) if chosen else None
        self.save({"chosen": chosen, "why": why, "reflection": lesson,
                   "offer_lesson": should_offer_lesson((lesson or {}).get("leccion"))})
        report(self.dir)
        self.log(f"listo · gastado US$ {self.spent():.2f} de {self.budget:.2f} · {self.dir / 'report.md'}")


# ---------------------------------------------------------------- informe y comandos


def report(run_dir: Path) -> str:
    data = json.loads((run_dir / "result.json").read_text(encoding="utf-8"))
    chosen = data.get("chosen")
    lines = [f"# harness-auto-learn {data['id']}", "", f"**Tarea:** {data['task']}", "",
             f"**Gastado:** US$ {data['spent_usd']:.2f} de {data['budget_usd']:.2f}", "",
             "| Etapa | Estado | US$ | Checks |", "|---|---|---|---|"]
    for label, st in data["stages"].items():
        checks = f"{sum(c['ok'] for c in st['checks'])}/{len(st['checks'])}" if st["checks"] else "—"
        state = "ok" if st["ok"] else (st["error"] or "—")[:60]
        lines.append(f"| {label}{' ★' if label == chosen else ''} | {state} | {st['cost_usd']:.2f} | {checks} |")
    denied = {label: st.get("denials") for label, st in data["stages"].items() if st.get("denials")}
    if denied:
        lines += ["", "**Permisos negados** (el agente intentó y no pudo):"]
        lines += [f"- {label}: {', '.join(d)}" for label, d in denied.items()]
    if data.get("unverified"):
        lines += ["", f"**Aislamiento no verificado** (sin transcript): {', '.join(data['unverified'])}."]
    if data.get("leaks"):
        lines += ["", f"**AVISO: aislamiento roto.** Se colaron: {', '.join(data['leaks'])}. Las comparaciones no son limpias."]
    lines += ["", f"**Elegido:** {chosen or 'ninguno'} — {data.get('why', '(en curso)')}"]
    if chosen:
        st = data["stages"][chosen]
        lines += [f"**Rama:** `autolearn/{data['id']}/{chosen}` · commit de código `{st['sha'][:10]}` "
                  f"(para traerlo sin commitear: `git cherry-pick -n {st['sha'][:10]}`)"]
        src = {"P1": "E1", "P2": "E2", "F": "C"}.get(chosen)
        if src and data["stages"].get(src, {}).get("tree_diff"):
            lines += ["", "## Qué cambió en el harness", "```diff", data["stages"][src]["tree_diff"], "```"]
    refl = data.get("reflection") or {}
    if refl.get("edits"):
        lines += ["", "## Qué hizo cada cambio", "| Componente | Cambio | Observado | Veredicto |", "|---|---|---|---|"]
        lines += [f"| {e['componente']} | {e['cambio']} | {e['observado']} | {e['veredicto']} |" for e in refl["edits"]]
    if refl.get("leccion"):
        l = refl["leccion"]
        lines += ["", "## Lección propuesta", f"- **Situación:** {l.get('situacion')}", f"- **Lección:** {l.get('leccion')}",
                  f"- **Evidencia:** {l.get('evidencia')}", f"- **Confianza:** {l.get('confianza')}", "",
                  "Se ofrece guardarla." if data.get("offer_lesson") else "No se ofrece guardarla (should_offer_lesson)."]
    text = "\n".join(lines) + "\n"
    (run_dir / "report.md").write_text(text, encoding="utf-8")
    return text


def load(run_id: str) -> tuple[Path, dict]:
    run_dir = RUNS / run_id
    if not (run_dir / "result.json").exists():
        sys.exit(f"No existe la corrida {run_id}.")
    return run_dir, json.loads((run_dir / "result.json").read_text(encoding="utf-8"))


def winning_tree(run_dir: Path, data: dict) -> dict[str, str]:
    chosen = data.get("chosen")
    if not chosen or not (run_dir / "trees" / chosen).is_dir():
        sys.exit("Esta corrida no tiene harness ganador guardado.")
    return read_tree(run_dir / "trees" / chosen)


def cmd_adopt(run_id: str, apply: bool) -> None:
    """Muestra (o con --apply escribe) las skills y agentes ganadores en .claude/ del repo."""
    run_dir, data = load(run_id)
    tree = winning_tree(run_dir, data)
    root = Path(data["repo"])
    files = {k: v for k, v in tree.items() if k != "prompt.md"}
    diff = tree_diff(harness_of(root), files)
    if diff:
        print(diff)
    if tree.get("prompt.md", "").strip():
        print("\n--- prompt extra (no se adopta solo: si te sirve, pegalo en el CLAUDE.md del repo)\n" + tree["prompt.md"])
    if not diff:
        print("Las skills y agentes ganadores son iguales a los del repo: nada que escribir.")
        return
    if not apply:
        print("\n(Vista previa. Con --apply se escriben las skills y agentes en .claude/ del repo.)")
        return
    write_tree(root / ".claude", files)
    print(f"Escrito en {root / '.claude'}. Revisalo y commitealo vos.")


def cmd_lesson(run_id: str) -> None:
    run_dir, data = load(run_id)
    lesson = (data.get("reflection") or {}).get("leccion")
    chosen = data.get("chosen")
    if not lesson or not chosen:
        sys.exit("Esta corrida no tiene lección.")
    lib = LIB / repo_key(Path(data["repo"]))
    entry = lib / "entradas" / run_id
    write_tree(entry / "harness", winning_tree(run_dir, data))
    entry.mkdir(parents=True, exist_ok=True)
    (entry / "EXPERIENCE.md").write_text(
        f"# {run_id}\n\n- **Tarea:** {data['task']}\n- **Elegido:** {chosen} — {data.get('why', '')}\n"
        f"- **Situación:** {lesson.get('situacion')}\n- **Lección:** {lesson.get('leccion')}\n"
        f"- **Evidencia:** {lesson.get('evidencia')}\n- **Confianza:** {lesson.get('confianza')}\n", encoding="utf-8")
    rows = []
    for exp in sorted((lib / "entradas").glob("*/EXPERIENCE.md")):
        situ = next((l for l in exp.read_text(encoding="utf-8").splitlines() if l.startswith("- **Situación:**")), "")
        rows.append(f"| entradas/{exp.parent.name} | {situ.removeprefix('- **Situación:** ')} |")
    (lib / "INDEX.md").write_text("# Librería de harness-auto-learn\n\n| Entrada | Situación |\n|---|---|\n" + "\n".join(rows) + "\n", encoding="utf-8")
    print(f"Lección guardada en {entry}")


def cmd_limpiar(run_id: str) -> None:
    run_dir, data = load(run_id)
    root = Path(data["repo"])
    for wt in sorted(p for p in run_dir.iterdir() if p.is_dir() and (p / ".git").exists()):
        sh(["git", "worktree", "remove", "--force", str(wt)], root, check=False)
    branches = sh(["git", "branch", "--list", f"autolearn/{run_id}/*", "--format=%(refname:short)"], root).split()
    for br in branches:
        sh(["git", "branch", "-D", br], root, check=False)
    sh(["git", "worktree", "prune"], root, check=False)
    print(f"Limpio: {len(branches)} ramas. El informe sigue en {run_dir / 'report.md'}")


def main() -> None:
    ap = argparse.ArgumentParser(prog="harness-auto-learn")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--task-file", required=True)
    r.add_argument("--check", action="append", default=[], help="comando de check; repetible")
    r.add_argument("--budget", type=float, default=DEFAULT_BUDGET)
    r.add_argument("--model", default=EXECUTOR_MODEL, help="modelo de las corridas de la tarea")
    r.add_argument("--repo", default=".")
    for name in ("status", "lesson", "limpiar"):
        sub.add_parser(name).add_argument("id")
    a = sub.add_parser("adopt")
    a.add_argument("id")
    a.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    if args.cmd == "run":
        root = repo_root(Path(args.repo).resolve())
        if sh(["git", "status", "--porcelain"], root).strip():
            print("Aviso: hay cambios sin commitear; las corridas parten del último commit y no los ven.", flush=True)
        task = Path(args.task_file).read_text(encoding="utf-8").strip()
        Run(root, task, args.check, args.budget, args.model).go()
    elif args.cmd == "status":
        print(report(load(args.id)[0]))
    elif args.cmd == "adopt":
        cmd_adopt(args.id, args.apply)
    elif args.cmd == "lesson":
        cmd_lesson(args.id)
    elif args.cmd == "limpiar":
        cmd_limpiar(args.id)


if __name__ == "__main__":
    main()
