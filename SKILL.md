---
name: harness-auto-learn
description: Hace una tarea de código mejorando el harness de Claude Code en el camino (idea de Harness²): corre una referencia, dos editores proponen skills/subagentes nuevos, se prueban en worktrees, se componen y gana el que pasa los checks. Usala cuando el usuario escriba /harness-auto-learn, diga "hacelo con harness-auto-learn" o pida mejorar el harness con una tarea real. Cuesta 4-6 veces una tarea normal.
---

# /harness-auto-learn

Se llega acá por `/harness-auto-learn <tarea>` o porque, con el modo harness2 activo, el usuario eligió "con harness2" para una tarea.

Orquesta `autolearn.py` (en esta carpeta). El script hace todo el trabajo pesado: vos confirmás, lanzás y presentás.

## 1. Antes de lanzar (preguntá todo junto, una vez)
- **Repo**: tiene que ser un repo git. Si `git status --porcelain` muestra cambios, avisá: las corridas parten del último commit y no los ven.
- **Tarea**: redactala clara y autocontenida (qué, dónde, cómo se sabe que está bien). Mostrásela al usuario tal cual va a ir.
- **Checks**: proponé los comandos de verificación del proyecto mirando el repo (package.json, go.mod, Cargo.toml, Makefile): por ejemplo `go test ./...`, `npx vitest run`, `npx tsc --noEmit`, `cargo test`. El usuario los aprueba o corrige. Sin checks la selección queda solo en el juicio del modelo: avisalo.
- **Presupuesto**: US$ 20 por defecto para todo el ciclo. Modelo de la tarea: sonnet por defecto (los editores usan opus).
- **Efectos fuera del worktree** (migraciones, DB compartida, puertos fijos, Docker): avisá que las corridas en paralelo se pueden pisar.
- **Sin `.env`**: los worktrees no reciben copias de los `.env` (los scripts de skills corren sin supervisión). Si los checks necesitan variables de entorno, avisá que van a fallar o que hay que pasarlas por otro lado.

## 2. Lanzar
Escribí la tarea en un archivo temporal y corré EN SEGUNDO PLANO (tarda; no esperes con sleep):

```
python3 ~/.claude/skills/harness-auto-learn/autolearn.py run --task-file <archivo> --check "<cmd1>" --check "<cmd2>" --budget 20
```

Decile al usuario el id de la corrida (sale en la primera línea) y que el progreso está en `~/.harness-auto-learn/runs/<id>/progress.log`.

## 3. Al terminar
Leé `~/.harness-auto-learn/runs/<id>/report.md` y presentá, en corto:
- quién ganó y por qué (checks de cada candidato), y el costo total;
- el diff de código ganador (`git show <sha>` en el repo);
- qué cambió en el harness, si cambió;
- la lección propuesta, si la hay.

Después ofrecé estas acciones. **Cada una necesita un sí explícito del usuario; no hagas ninguna por tu cuenta:**
1. **Traer el código**: `git cherry-pick -n <sha>` en la rama actual del usuario: trae los cambios sin commitear, para que el usuario los revise y commitee con su nombre (el sha está en el informe; es solo el commit de código, sin el harness).
2. **Adoptar el harness**: primero `autolearn.py adopt <id>` (vista previa); con OK, `autolearn.py adopt <id> --apply`. Escribe en `.claude/` del repo; el usuario lo revisa y commitea.
3. **Guardar la lección**: `autolearn.py lesson <id>` (solo si el informe dice que se ofrece).
4. **Limpiar**: `autolearn.py limpiar <id>` borra los worktrees y ramas `autolearn/<id>/*` (el informe queda).

## Otros comandos
- `autolearn.py status <id>`: informe de una corrida (también a mitad de camino).

## Reglas
- Nunca uses bypassPermissions ni edites settings, hooks o permisos para que una corrida pase.
- No mergees, no pushees, no borres ramas sin un sí.
- Si el usuario pide algo chico (un fix de una línea), sugerí hacerlo normal: harness-auto-learn vale para tareas medianas o que se repiten.
