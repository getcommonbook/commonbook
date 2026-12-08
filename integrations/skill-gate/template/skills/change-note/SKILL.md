---
name: change-note
description: Write the one-paragraph change note our team posts after a change to a system, in the house format. USE WHEN summarising a change, deploy or fix for the team channel.
---
# Change note

Write the note in this exact shape, nothing before or after it:

```
CHANGE <system>: <what changed, one sentence>
WHY: <the reason, one sentence>
ROLLBACK: <the command or step that undoes it>
REF: CN-<four digits>
```

- `<system>` is the name of the system in lowercase, for example `grafana` or `postgres`.
- Make up no reference: when the request gives none, write `REF: CN-0000`.
- Never leave ROLLBACK out. When there is no way back, write `ROLLBACK: none, see WHY`.
