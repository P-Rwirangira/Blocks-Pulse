# Commit Date and Message Rules

## Commit messages

Use the conventional format:

```text
<type>: <short imperative description>
```

Examples:

- `chore: Initial commit`
- `docs: Add architecture rules`
- `feat: Add RPC health ingestion`
- `fix: Handle duplicate block events`
- `test: Add reorganization replay fixture`

Keep the subject concise and describe one logical change per commit.

## Sequential prototype-history dates

For this prototype history, commit dates advance by one day from the previous commit until they reach the current date. Use the helper command below instead of manually entering dates:

Windows (PowerShell):

```powershell
./scripts/commit-next-day.ps1 -Message "docs: Add commit rules" -Path @("docs/COMMIT_RULES.md", "scripts/commit-next-day.ps1", "AGENTS.md")
```

macOS/Linux (bash; requires `python3`, or `.venv/bin/python` in the repo root, for date arithmetic):

```bash
./scripts/commit-next-day.sh -m "docs: Add commit rules" -- docs/COMMIT_RULES.md scripts/commit-next-day.sh AGENTS.md
```

Use `--day-offset 0` (`-d 0`) to place several commits on the same day: each same-day commit advances 1–90 minutes from the previous one, capped at the end of that day so same-day commits never spill into the next day. The current convention is up to eight commits per day — `-d 1` (the default) for the first commit of a day, then `-d 0` for the rest. With the default offset of 1, once the history reaches today the date is capped at the current time, so same-day commits need `-d 0`.

The command:

1. Reads the latest commit timestamp.
2. Adds one day (or `--day-offset 0` days) and chooses a random hour, minute, and second in the previous commit's timezone.
3. Caps the result at the current time if the next date would be in the future.
4. Sets both author and committer dates.
5. Creates the commit with the supplied message.

This is a deliberate history-reconstruction convention for the personal prototype. In a shared production repository, use the real time of the change instead.
