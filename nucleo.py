"""Núcleo puro de harness-auto-learn: árbol de harness, lectura del stream de `claude -p` y selección.

Sin efectos: lo prueba test_autolearn.py sin lanzar nada.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import random
import re
from dataclasses import dataclass, field
from pathlib import Path

PROMPT_MAX_CHARS = 8_000
OBS_MAX = 1_500  # caracteres por observación al renderizar una trayectoria

# ---------------------------------------------------------------- harness tree

SKILL_RE = re.compile(r"^skills/[a-z0-9][a-z0-9-]*/[A-Za-z0-9_.-][A-Za-z0-9_./-]*$")
AGENT_RE = re.compile(r"^agents/[a-z0-9][a-z0-9-]*\.md$")


def read_tree(root: Path) -> dict[str, str]:
    """Árbol de harness como {ruta relativa: contenido}."""
    if not root.is_dir():
        return {}
    return {
        p.relative_to(root).as_posix(): p.read_text(encoding="utf-8", errors="replace")
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def write_tree(root: Path, tree: dict[str, str]) -> None:
    for rel, text in tree.items():
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")


def frontmatter(text: str) -> dict[str, str]:
    m = re.match(r"^---\n(.*?)\n---", text, re.S)
    if not m:
        return {}
    fields = {}
    for line in m.group(1).splitlines():
        if ":" in line:
            key, val = line.split(":", 1)
            fields[key.strip()] = val.strip().strip('"')
    return fields


def validate_tree(tree: dict[str, str]) -> list[str]:
    """Errores de una propuesta. Vacío = se acepta."""
    errors = []
    for rel, text in tree.items():
        if rel == "prompt.md":
            if len(text) > PROMPT_MAX_CHARS:
                errors.append(f"prompt.md tiene {len(text)} caracteres (máximo {PROMPT_MAX_CHARS}).")
            if "{{" in text:
                errors.append("prompt.md tiene '{{': nada de plantillas en el prompt.")
        elif AGENT_RE.match(rel) or (SKILL_RE.match(rel) and rel.endswith("/SKILL.md")):
            fm = frontmatter(text)
            if not fm.get("name") or not fm.get("description"):
                errors.append(f"{rel}: falta frontmatter con name y description (la línea de disparo).")
        elif not SKILL_RE.match(rel):
            errors.append(f"{rel}: fuera de la superficie editable (solo skills/, agents/ y prompt.md).")
    # Un script nombrado en una skill tiene que existir dentro de esa skill.
    for rel, text in tree.items():
        if not rel.endswith("/SKILL.md"):
            continue
        skill_dir = rel.rsplit("/", 1)[0]
        for ref in set(re.findall(r"[\w./-]*?[\w-]+\.(?:py|sh)\b", text)):
            name = ref.rsplit("/", 1)[-1]
            if not any(k.startswith(skill_dir + "/") and k.endswith("/" + name) for k in tree):
                errors.append(f"{rel} nombra {ref}, que no existe en la skill.")
    return errors


def tree_diff(before: dict[str, str], after: dict[str, str]) -> str:
    """Diff unificado entre dos árboles (para mostrar y para el compositor)."""
    chunks = []
    for rel in sorted(set(before) | set(after)):
        a, b = before.get(rel), after.get(rel)
        if a == b:
            continue
        chunks.extend(
            difflib.unified_diff(
                (a or "").splitlines(keepends=True),
                (b or "").splitlines(keepends=True),
                fromfile=f"a/{rel}" if a is not None else "/dev/null",
                tofile=f"b/{rel}" if b is not None else "/dev/null",
            )
        )
    return "".join(chunks)


# ---------------------------------------------------------------- stream-json


@dataclass
class RunOutcome:
    ok: bool
    cost_usd: float
    result: str
    structured: dict | None
    error: str
    trajectory: str
    leaks: list = field(default_factory=list)
    denials: list = field(default_factory=list)  # herramientas que intentó usar y se negaron


def _clip(text, limit: int = OBS_MAX) -> str:
    text = text if isinstance(text, str) else json.dumps(text, ensure_ascii=False)
    return text if len(text) <= limit else text[:limit] + f"… [+{len(text) - limit} caracteres]"


def parse_stream(lines: list[str]) -> RunOutcome:
    """Lee el stream-json de `claude -p`: costo, resultado y una trayectoria legible."""
    steps, result = [], None
    for raw in lines:
        try:
            ev = json.loads(raw)
        except json.JSONDecodeError:
            continue
        kind = ev.get("type")
        if kind == "result":
            result = ev
            continue
        msg = ev.get("message")
        content = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(content, list):
            continue
        for block in content:
            btype = block.get("type")
            if kind == "assistant" and btype == "text" and block.get("text", "").strip():
                steps.append(f"[ASISTENTE] {_clip(block['text'])}")
            elif kind == "assistant" and btype == "tool_use":
                steps.append(f"[ACCIÓN] {block.get('name')} {_clip(block.get('input', {}), 400)}")
            elif kind == "user" and btype == "tool_result":
                body = block.get("content")
                if isinstance(body, list):
                    body = "\n".join(c.get("text", "") for c in body if isinstance(c, dict))
                tag = "[ERROR]" if block.get("is_error") else "[OBSERVACIÓN]"
                steps.append(f"{tag} {_clip(body or '')}")
    if result is None:
        return RunOutcome(False, 0.0, "", None, "la corrida terminó sin evento result", "\n".join(steps))
    is_error = bool(result.get("is_error")) or result.get("subtype") not in (None, "success")
    return RunOutcome(
        ok=not is_error,
        cost_usd=float(result.get("total_cost_usd") or 0.0),
        result=result.get("result") or "",
        structured=result.get("structured_output"),
        error=(result.get("subtype") or "error") if is_error else "",
        trajectory="\n".join(steps),
        denials=[_denial(d) for d in result.get("permission_denials") or []],
    )


def _denial(d) -> str:
    if not isinstance(d, dict):
        return str(d)[:120]
    arg = d.get("tool_input", {}).get("command") or d.get("tool_input", {}).get("file_path") or ""
    return f"{d.get('tool_name', '?')}({str(arg)[:100]})"


# ---------------------------------------------------------------- selección


@dataclass
class Candidate:
    label: str
    ok: bool
    checks_passed: int
    checks_total: int
    diff: str
    has_changes: bool = True


def check_gate(cands: list[Candidate]) -> list[Candidate]:
    """Candidatos que siguen en carrera según los checks.

    Regla: entre los que produjeron cambios, quedan los que pasan MÁS checks.
    Un candidato con checks en rojo nunca le gana a uno en verde.
    """
    alive = [c for c in cands if c.has_changes]
    if not alive:
        return []
    best = max(c.checks_passed for c in alive)
    return [c for c in alive if c.checks_passed == best]


def anonymize(cands: list[Candidate], seed: str) -> dict[str, Candidate]:
    """Ids A, B, C… mezclados de forma estable (el selector no ve etiquetas)."""
    order = sorted(cands, key=lambda c: c.label)
    random.Random(hashlib.sha1(seed.encode()).hexdigest()).shuffle(order)
    return {chr(ord("A") + i): c for i, c in enumerate(order)}


def should_offer_lesson(lesson: dict | None) -> bool:
    """¿Se ofrece guardar la lección del reflector?"""
    # Hay lección, con evidencia, y la confianza no es "baja".
    if not lesson:
        return False
    if not all(str(lesson.get(k, "")).strip() for k in ("situacion", "leccion", "evidencia")):
        return False
    return str(lesson.get("confianza", "")).lower() != "baja"
