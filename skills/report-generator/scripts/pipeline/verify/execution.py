"""Tier 2, execution guardrails — did the run stay in bounds while working?
"""
import hashlib
import json
import os
import re
import time

from .registry import check, Arg


BASELINE_MAX_HOURS = 48


def _plugin_files(plugin_dir):
    for root, dirs, files in os.walk(plugin_dir):
        dirs[:] = [d for d in dirs if d != "__pycache__" and not d.startswith(".git")]
        for fname in files:
            if not fname.endswith(".pyc") and fname != ".DS_Store":
                yield os.path.join(root, fname)


def _snapshot(plugin_dir):
    out = {}
    for path in _plugin_files(plugin_dir):
        with open(path, "rb") as f:
            out[os.path.relpath(path, plugin_dir)] = hashlib.sha256(f.read()).hexdigest()
    return out


@check("scope", Arg("plugin_dir"), Arg("--minutes", type=int, default=120),
       Arg("--slug", default=None, help="compare with this company's start-of-run snapshot"),
       Arg("--start", action="store_true", help="take the snapshot; run once, before any work"))
# --- 2. EXECUTION GUARDRAILS ------------------------------------------------

def check_scope(plugin_dir, minutes, slug=None, start=False):
    """With --slug, compares file contents with a snapshot taken when the run began, so edits
    made to the plugin before the run are not blamed on it. Without one, falls back to
    "was anything modified in the last N minutes", which can't tell the two apart."""
    print(f"=== plugin write-scope check: {plugin_dir} ===")
    if not os.path.isdir(plugin_dir):
        print(f"FAIL: {plugin_dir} does not exist")
        return False
    if start and not slug:
        print("FAIL: --start needs --slug")
        return False
    if slug:
        if not re.fullmatch(r"[a-z0-9_]+", slug):
            print(f"FAIL: unsafe slug {slug!r}")
            return False
        path = os.path.expanduser(f"~/.report-generator/research_cache/{slug}/scope_baseline.json")
        if start:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            files = _snapshot(plugin_dir)
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"plugin_dir": os.path.realpath(plugin_dir), "files": files}, f)
            print(f"PASS: snapshot of {len(files)} plugin files saved")
            return True
        if (os.path.exists(path) and
                time.time() - os.path.getmtime(path) < BASELINE_MAX_HOURS * 3600):
            with open(path, encoding="utf-8") as f:
                base = json.load(f)
            if base["plugin_dir"] == os.path.realpath(plugin_dir):
                before, now = base["files"], _snapshot(plugin_dir)
                changed = sorted(k for k in before.keys() | now.keys() if before.get(k) != now.get(k))
                if changed:
                    print(f"FAIL: {len(changed)} plugin file(s) changed since this run began — a run "
                          f"must only write under ~/.report-generator/. Changed: {changed}")
                    return False
                print("PASS: no plugin file has changed since this run began")
                return True
        print("NOTE: no recent start-of-run snapshot for this company; using file times instead")

    cutoff = time.time() - minutes * 60
    recent = [f for f in _plugin_files(plugin_dir) if os.path.getmtime(f) > cutoff]
    if recent:
        print(f"FAIL: {len(recent)} file(s) under the plugin's own directory were modified in "
              f"the last {minutes} minutes — a run must only write under ~/.report-generator/. "
              f"If they were edited before the run began, say so; next time take a snapshot "
              f"first (--slug <slug> --start). Recently modified: {recent}")
        return False
    print("PASS: no recent writes inside the plugin's own directory")
    return True

def _word_ngrams(text, n):
    words = re.findall(r"\S+", text.lower())
    for i in range(len(words) - n + 1):
        yield " ".join(words[i:i + n])

@check("reproduction", Arg("source_path"), Arg("report_path"),
       Arg("--ngram", type=int, default=12))
def check_reproduction(source_path, report_path, ngram):
    print(f"=== reproduction-length check: {source_path} vs {report_path} (n={ngram}) ===")
    if not os.path.exists(source_path):
        print(f"FAIL: {source_path} does not exist")
        return False
    if not os.path.exists(report_path):
        print(f"FAIL: {report_path} does not exist")
        return False

    with open(source_path, "r", errors="ignore") as f:
        source_text = f.read()
    with open(report_path, "r", errors="ignore") as f:
        report_text = f.read()

    source_ngrams = set(_word_ngrams(source_text, ngram))
    report_ngrams = set(_word_ngrams(report_text, ngram))
    overlap = source_ngrams & report_ngrams

    if overlap:
        example = next(iter(overlap))
        print(f"FAIL: {len(overlap)} {ngram}-word sequence(s) copied verbatim from "
              f"the source into the report — e.g. {example!r}. Paraphrase this "
              f"content instead; the source's own disclaimer restricts "
              f"reproduction at length.")
        return False

    print(f"PASS: no {ngram}-word verbatim sequences found copied from source")
    return True
