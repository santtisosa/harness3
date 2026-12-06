# harness-auto-learn

Una skill de [Claude Code](https://docs.claude.com/claude-code) que hace una tarea de código **y mejora el harness de Claude en el camino**. Adapta la idea de [Harness²](https://github.com/google-research/harness2) (Google Research, arXiv 2610.14224) a Claude Code.

El modelo no cambia; lo que mejora es su entorno: las skills, los subagentes y un prompt extra del repo. La skill hace esto:

```
R0  referencia     la tarea, con el harness actual del repo
E1  editor método  Opus propone cambios a cómo trabaja el agente
E2  editor dominio Opus propone lo que un dev de ESTE repo sabría
P1  prueba         la tarea con el harness de E1
P2  prueba         la tarea con el harness de E2
C   compositor     arma el harness final con lo que la evidencia respalda
F   final          la tarea con ese harness
S   selección      gana el que pasa más checks; si empatan, Opus elige a ciegas
L   reflector      registra qué hizo cada cambio y, si hay evidencia, una lección
```

Cada corrida es `claude -p` en su propio git worktree y desde el mismo commit.

## Instalar

```sh
git clone https://github.com/santtisosa/harness-auto-learn ~/.claude/skills/harness-auto-learn
```

Requiere Claude Code con sesión iniciada, git y Python 3.10 o más nuevo. No usa dependencias externas.

## Modo harness2 (por defecto)

Con el hook instalado, en todos tus repos, ante cada tarea de código nueva Claude te pregunta si la hace con `/harness-auto-learn` o normal. Vos decidís cada vez.

- `/harness2`: muestra el estado en este repo.
- `/harness2 off`: lo apaga en este repo, y las tareas van normal sin preguntar.
- `/harness2 on`: lo vuelve a prender.

Para instalarlo, enlazá la skill y agregá el hook en `~/.claude/settings.json`:

```sh
ln -s ~/.claude/skills/harness-auto-learn/harness2 ~/.claude/skills/harness2
```

```json
"hooks": {
  "UserPromptSubmit": [
    { "hooks": [{ "type": "command", "command": "python3 ~/.claude/skills/harness-auto-learn/modo.py hook", "timeout": 5 }] }
  ]
}
```

## Usar

En cualquier repo con git, dentro de Claude Code:

```
/harness-auto-learn agregá validación de email al formulario de registro, con tests
```

1. Claude te confirma la tarea, los checks (tests, typecheck, lint), el presupuesto (US$ 20 por defecto) y si hay cambios sin commitear.
2. Lanza `autolearn.py` en segundo plano. El progreso va a `~/.harness-auto-learn/runs/<id>/progress.log`.
3. Al terminar te muestra la rama ganadora, qué cambió en el harness, el costo y la lección.
4. Cada una de estas acciones necesita tu sí:
   - **traer el código:** `git cherry-pick -n <sha>`, que lo deja sin commitear para que lo revises;
   - **adoptar el harness:** `autolearn.py adopt <id>` para la vista previa, y `--apply` para escribir en `.claude/` del repo;
   - **guardar la lección:** `autolearn.py lesson <id>`; la librería solo la leen los editores en tareas futuras;
   - **limpiar:** `autolearn.py limpiar <id>` borra los worktrees y las ramas, y el informe queda.

También se puede correr a mano:

```sh
python3 ~/.claude/skills/harness-auto-learn/autolearn.py run --task-file tarea.md --check "go test ./..." --budget 20
python3 ~/.claude/skills/harness-auto-learn/autolearn.py status <id>
```

## Qué cuida

- **Aislamiento:** las corridas no cargan tu `~/.claude/CLAUDE.md`, tus rules, tus hooks ni tu memoria automática. Se usa `--setting-sources project,local` más `claudeMdExcludes`. Después de cada corrida el script revisa el transcript, y si algo se coló, el informe lo marca.
- **Qué pueden tocar los editores:** solo skills, subagentes y el prompt extra. Nunca hooks, settings, plugins ni permisos.
- **Permisos:** las corridas no tienen `bypassPermissions`. Tienen una lista fija de herramientas y tienen prohibidos `push`, `merge`, `commit`, `rm -rf` y la red.
- **Scripts de skills:** pueden ejecutarse dentro del worktree, que no recibe copias de tus `.env`.
- **Tu rama:** no se toca hasta que digas que sí.

## Cuánto cuesta

Una tarea cuesta entre 4 y 6 veces una corrida normal: 4 ejecuciones más 3 o 4 sesiones de Opus. Vale para tareas medianas o que se repiten, no para un fix de una línea.

## Estado

Probado de punta a punta en un repo de juguete. Todavía no hay una comparación A/B en repos reales que diga cuánto ayuda.

## Licencia

Apache 2.0. Ver [NOTICE](NOTICE) para la atribución a Harness².
