---
name: harness3
description: Hace una tarea de código mejorando el harness de Claude Code en el camino (idea de Harness²): corre una referencia, dos editores proponen skills/subagentes nuevos, se prueban en worktrees, se componen y gana el que pasa los checks. Usala cuando el usuario escriba /harness3 (con una tarea, o con on/off/status para el modo), diga "hacelo con harness3" o pida mejorar el harness con una tarea real. Cuesta 4-6 veces una tarea normal.
---

# /harness3

## Modo: `/harness3 on`, `/harness3 off`, `/harness3` o `/harness3 status`
Si el argumento es solo `on`, `off`, `status` o no hay argumento, NO es una tarea: corré desde la carpeta actual
`python3 ~/.claude/skills/harness3/modo.py <on|off|status>`, mostrá la línea que imprime tal cual y terminá.
El modo es por repo y está activo por defecto: un hook recuerda en cada mensaje que, ante una tarea de código
nueva, se le pregunte al usuario si va con harness3 o normal.

## Tarea: `/harness3 <tarea>`

Se llega acá por `/harness3 <tarea>` o porque, con el modo harness3 activo, el usuario eligió "con harness3" para una tarea.

Orquesta `harness3.py` (en esta carpeta). El script hace todo el trabajo pesado: vos confirmás, lanzás y presentás.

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
python3 ~/.claude/skills/harness3/harness3.py run --task-file <archivo> --check "<cmd1>" --check "<cmd2>" --budget 20
```

Decile al usuario el id de la corrida (sale en la primera línea) y que el progreso está en `~/.harness3/runs/<id>/progress.log`.

## 3. Al terminar
Leé `~/.harness3/runs/<id>/report.md` y presentá, en corto:
- quién ganó y por qué (checks de cada candidato), y el costo total;
- el diff de código ganador (`git show <sha>` en el repo);
- qué cambió en el harness, si cambió;
- la lección propuesta, si la hay.

Después ofrecé estas acciones. **Cada una necesita un sí explícito del usuario; no hagas ninguna por tu cuenta:**
1. **Traer el código**: `git cherry-pick -n <sha>` en la rama actual del usuario: trae los cambios sin commitear, para que el usuario los revise y commitee con su nombre (el sha está en el informe; es solo el commit de código, sin el harness).
2. **Adoptar el harness**: primero `harness3.py adopt <id>` (vista previa); con OK, `harness3.py adopt <id> --apply`. Escribe en `.claude/` del repo; el usuario lo revisa y commitea.
3. **Guardar la lección**: `harness3.py lesson <id>` (solo si el informe dice que se ofrece).
4. **Limpiar**: `harness3.py limpiar <id>` borra los worktrees y ramas `harness3/<id>/*` (el informe queda).

## Otros comandos
- `harness3.py status <id>`: informe de una corrida (también a mitad de camino).

## Reglas
- Nunca uses bypassPermissions ni edites settings, hooks o permisos para que una corrida pase.
- No mergees, no pushees, no borres ramas sin un sí.
- Si el usuario pide algo chico (un fix de una línea), sugerí hacerlo normal: harness3 vale para tareas medianas o que se repiten.
