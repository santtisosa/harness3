---
name: harness2
description: Prende, apaga o muestra el modo harness2 del repo actual. Usala cuando el usuario escriba /harness2, /harness2 on, /harness2 off o pregunte si el modo harness2 está activo. Con el modo activo (por defecto), ante cada tarea de código nueva se le pregunta al usuario si la hace con /harness-auto-learn o normal.
---

# /harness2

Corré, desde la carpeta de trabajo actual:

- `/harness2` o `/harness2 status`: `python3 ~/.claude/skills/harness-auto-learn/modo.py status`
- `/harness2 on`: `python3 ~/.claude/skills/harness-auto-learn/modo.py on`
- `/harness2 off`: `python3 ~/.claude/skills/harness-auto-learn/modo.py off`

Mostrale al usuario la línea que imprime, tal cual. No hagas nada más.

El modo es por repo y está activo por defecto: con el modo activo, un hook te recuerda en cada mensaje que, ante una tarea de código nueva, le preguntes al usuario si va con `/harness-auto-learn` o normal.
