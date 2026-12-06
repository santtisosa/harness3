#!/usr/bin/env python3
"""Modo harness2: activado por defecto en todos los repos. Ante cada tarea de código nueva,
Claude te pregunta si la hace con /harness-auto-learn o normal; vos decidís cada vez.

  modo.py on|off|status   (desde cualquier carpeta del repo)
  modo.py hook            hook UserPromptSubmit: lee el JSON del prompt por stdin y, si el repo
                          no lo tiene apagado, le recuerda a Claude que pregunte.

Apagado = un archivo por repo en ~/.harness-auto-learn/modo/off/<repo>. Sin archivo = activo.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from autolearn import HOME, repo_key  # noqa: E402

MODE_DIR = HOME / "modo" / "off"
REMINDER = (
    "MODO HARNESS2 activo en este repo ({repo}). REGLA PRIORITARIA para este mensaje: si pide una tarea de "
    "código NUEVA (agregar, cambiar, arreglar o refactorizar código), tu respuesta tiene que EMPEZAR con esta "
    "pregunta, antes de leer archivos, planear o escribir una spec: "
    "\"¿La hago con harness2 (/harness-auto-learn: prueba variantes del harness en worktrees, 4 a 6 veces el costo) o normal?\" "
    "y esperar la respuesta. Si elige harness2, seguí la skill `harness-auto-learn`; si elige normal, seguí tu flujo de siempre. "
    "No vuelvas a preguntar si ya eligió para esta misma tarea. Si el mensaje es una pregunta, explicación, revisión "
    "o charla, ignorá esta regla. Se apaga en este repo con /harness2 off."
)


def toplevel(cwd: Path) -> Path | None:
    proc = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=cwd, capture_output=True, text=True)
    return Path(proc.stdout.strip()) if proc.returncode == 0 else None


def flag(root: Path) -> Path:
    return MODE_DIR / repo_key(root)


def command(action: str, cwd: Path) -> str:
    root = toplevel(cwd)
    if root is None:
        return "No estás en un repo git: el modo harness2 se activa por repo."
    path = flag(root)
    if action == "on":
        path.unlink(missing_ok=True)
        return f"Modo harness2 activo en {root.name}: ante cada tarea de código te pregunto si va con /harness-auto-learn o normal."
    if action == "off":
        MODE_DIR.mkdir(parents=True, exist_ok=True)
        path.write_text(str(root), encoding="utf-8")
        return f"Modo harness2 apagado en {root.name}: las tareas van normal sin preguntar."
    state = "apagado" if path.exists() else "activo (por defecto)"
    others = sorted(p.read_text(encoding="utf-8") for p in MODE_DIR.glob("*") if p != path) if MODE_DIR.exists() else []
    extra = f"\nApagado también en: {', '.join(others)}" if others else ""
    return f"Modo harness2 {state} en {root.name}.{extra}"


def hook() -> None:
    """UserPromptSubmit: nunca falla ni frena el prompt; solo agrega contexto si corresponde."""
    try:
        data = json.load(sys.stdin)
        prompt = str(data.get("prompt", "")).lstrip()
        if prompt.startswith("/harness2") or prompt.startswith("/harness-auto-learn"):
            return
        root = toplevel(Path(data.get("cwd") or "."))
        if root is not None and not flag(root).exists():
            print(REMINDER.format(repo=root.name))
    except Exception:  # un hook roto no puede bloquear tus mensajes
        return


def main() -> None:
    action = sys.argv[1] if len(sys.argv) > 1 else "status"
    if action == "hook":
        hook()
    elif action in ("on", "off", "status"):
        print(command(action, Path.cwd()))
    else:
        sys.exit("uso: modo.py on|off|status|hook")


if __name__ == "__main__":
    main()
