# Agent runtime — Claude and Codex

Read once before running this skill. The research requirements, source depth,
tracker schemas, and verification gates are shared across hosts. Tool names and
network behavior in older examples describe the original Claude environment;
use the equivalents actually available in the current session.

## Invocation and paths

- Claude: `/research-advisory:report-generator <company>` or
  `/report-generator <company>`.
- Codex: explicitly select the skill or use `$report-generator <company>`.
  `agents/openai.yaml` preserves explicit-only invocation. When running from an
  uninstalled checkout, read the skill file directly on the user's request.
- Resolve the actual directory containing this `SKILL.md`, following symlinks.
  All `scripts/`, `reference/`, `pipeline/`, and `assets/` paths are relative to
  that directory, not the user's current project. Invoke scripts by absolute
  path or set the shell working directory to the skill directory.
- Keep data under `~/.report-generator/` on both hosts. The existing scripts
  use this location; do not redirect only some steps to a different cache.
  Avoid concurrent runs for the same company across hosts because the JSON
  histories are shared and do not provide cross-process locking.
- Use absolute output paths in commands and final file links. Expand `~`
  before passing paths to tools; a shell does not expand a quoted tilde.
- Set `PYTHONDONTWRITEBYTECODE=1` for pipeline Python commands (or use `python3 -B`)
  so importing the verifier/helpers does not write `__pycache__` into the plugin.
  Create intermediate HTML, images, and assembly scripts in the company's
  working directory under `~/.report-generator/`, not beside the skill scripts.

## Tool equivalents

| Original instruction | Codex equivalent |
|---|---|
| `WebSearch` | Available web-search tool; open the supporting source before relying on a snippet |
| `WebFetch` / `mcp__workspace__web_fetch` | Available web open/fetch tool for page text; a permitted download mechanism for binary PDFs |
| Claude in Chrome | Available browser/computer-use tool, following its own instructions |
| `Bash` | Available shell execution tool |
| `Read`, `Grep`, `Write`, `Edit` | Available file tools or shell; prefer `rg` and bounded line reads, and patch/write tools |
| View a rendered page | Available local image-viewing tool after `pdftoppm` renders the PDF |

A web tool opening a PDF does **not** prove that its bytes were saved locally.
For extraction, download the discovered URL into the company's sources directory
using an available download tool or permitted `curl -fL --output <absolute-path>`.
Check that the saved file is a PDF rather than an HTML error page, then run the
existing extraction and manifest steps. Never replace a missing source PDF with
a generated document or use a web summary as if it were extracted source text.

## Permissions and prerequisites

Check Python, the packages in the skill's `requirements.txt`, and the `pdftotext` /
`pdftoppm` commands. Use a working host-provided Python runtime or an external
virtual environment; invoke that same interpreter throughout the run. WeasyPrint
also needs its native libraries. Do not automatically use the historical
`--break-system-packages` examples when an isolated environment is available.

Network access and writable roots vary by session. Neither BSE access nor any
host-specific 403 behavior is guaranteed. In Codex, request the normal approval
for a required network call or write outside the permitted workspace, including
`~/.report-generator/`, when the host requires it. Do not disable the sandbox,
change global permission settings, or switch tools to evade a denied action.
If access is unavailable, record the affected sourcing gap honestly.

The source-depth, quote, financial, rendering, and freshness checks still apply.
If browsing, extraction, or rendering is unavailable, do not report an unperformed
check as passed or a partial report as complete.

## Delivery

Always save and link the local Markdown and PDF deliverables. In Codex, run
`send_telegram.py` only if the user has explicitly authorized Telegram delivery
in the current conversation or a persisting instruction. Credential presence
alone is not authorization. Reuse existing authorization without asking again.
Without authorization, finish local delivery and state that Telegram was not
sent. With authorization, follow the normal post-verification Telegram step and
report its actual result. Never print the credential file or token.
