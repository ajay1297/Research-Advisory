# Research-Advisory

This repository supports Claude and Codex using the same skills and Python tools.

## Running research from this checkout

When the user explicitly asks to use `report-generator`, read
`skills/report-generator/SKILL.md`, then follow its three-step pipeline. This also
works when the skill has not been installed in Codex's skill selector: the user
can ask to use that file directly. A casual mention of a company does not start
a report. `portfolio-analysis` is an unimplemented placeholder.

In Codex, read `skills/report-generator/reference/agent_runtime.md` before
executing the pipeline. Resolve script and reference paths from the real skill
directory. Store research state and outputs under `~/.report-generator/`.

## Maintaining this repository

The rule against writing inside the plugin applies to research runs, not to
user-requested development of the plugin. Keep Claude and Codex metadata
compatible with the shared `skills/` tree; avoid copying the research pipeline.
Do not generate company reports or send Telegram messages just to test metadata.

After changing skill docs, run:

```sh
python3 -B skills/report-generator/scripts/helpers/check_reference_links.py
```

After changing any script, run the tests (standard library only; nothing is
downloaded or sent, and results go to temporary folders):

```sh
python3 -B -m unittest discover -s tests
```

Use the Codex plugin and skill validators when available. Add a test for
behavior you change. Keep generated test artifacts
outside the repository and do not modify users' existing research caches.
