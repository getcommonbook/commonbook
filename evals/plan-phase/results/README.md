# Results

`run.py` writes here; everything except this README is gitignored.

Per run, named `<UTC yyyymmdd-hhmmss>-<variant>`:

- `<run>.json` — the full report: settings, isolation facts, summary and one entry per prompt.
- `<run>.md` — the same as a table.
- `<run>/<id>.jsonl` — the raw stream-json transcript of each prompt (the MCP token is redacted if it ever appears), plus `<id>.stderr.txt` when claude wrote to stderr.

Transcripts hold Commonbook search results, which name repos and owners in your organisation. Do not paste them anywhere public.
