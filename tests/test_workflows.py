"""GitHub Actions contract (2026-09-06): the four workflows parse, the refresh
modes are explicit and resolved by one testable function, an hourly run can
never masquerade as a full refresh, validation gates every upload, the
data-write concurrency group is intact, the Git writers commit through
scripts/publish_artifacts.sh, memos depend on a validated full refresh, and the lean dependency
sets cover their modules' imports."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
WF = ROOT / ".github" / "workflows"

import sys  # noqa: E402

sys.path.insert(0, str(ROOT))
from scripts.workflow_mode import MODES, SCHEDULE_MODES, resolve  # noqa: E402


def _load(name: str) -> dict:
    return yaml.safe_load((WF / name).read_text())


def _on(doc: dict) -> dict:
    # PyYAML parses the bare key `on` as boolean True.
    return doc.get("on") or doc.get(True)


@pytest.mark.parametrize("name", ["refresh-data.yml", "intraday-refresh.yml", "daily-memo.yml", "weekly-memo.yml"])
def test_workflows_parse(name):
    assert isinstance(_load(name), dict)


def test_refresh_dispatch_modes_and_schedules_are_explicit():
    doc = _load("refresh-data.yml")
    on = _on(doc)
    opts = on["workflow_dispatch"]["inputs"]["mode"]["options"]
    assert opts == list(MODES)
    crons = [s["cron"] for s in on["schedule"]]
    assert set(crons) == set(SCHEDULE_MODES)
    # No schedule fires at the top of the hour.
    assert all(not c.startswith("0 ") for c in crons)


@pytest.mark.parametrize(
    "event, schedule, inp, expected",
    [
        ("schedule", "17 11 * * *", "", "full"),
        ("schedule", "23 0 * * 2-6", "", "full"),
        ("schedule", "41 * * * *", "", "news-only"),
        ("schedule", "0 * * * *", "", "verify-only"),  # an unknown cron never becomes a full refresh
        ("workflow_dispatch", "", "market-only", "market-only"),
        ("workflow_dispatch", "", "verify-only", "verify-only"),
        ("workflow_dispatch", "", "bogus", "full"),
        ("push", "", "", "verify-only"),
    ],
)
def test_mode_resolution(event, schedule, inp, expected):
    assert resolve(event, schedule, inp) == expected


def test_hourly_news_cannot_run_heavy_steps():
    doc = _load("refresh-data.yml")
    steps = doc["jobs"]["refresh"]["steps"]
    by_name = {s["name"]: s for s in steps}
    heavy = ["Run FRED pipeline (fetch + regimes + signals)", "Compute backtest results", "Generate regime playbook", "Reload event calendar (idempotent)"]
    for n in heavy:
        assert by_name[n]["if"] == "steps.mode.outputs.mode == 'full'", n
    news = by_name["Refresh news feed"]
    assert "news-only" in news["if"] and "full" in news["if"]
    assert "market-only" not in news["if"]


def test_validation_gates_every_upload():
    for name in ("refresh-data.yml", "intraday-refresh.yml"):
        doc = _load(name)
        job = next(iter(doc["jobs"].values()))
        steps = job["steps"]
        names = [s["name"] for s in steps]
        v = names.index("Validate the refreshed database")
        u = next(i for i, n in enumerate(names) if n.startswith("Publish"))
        assert v < u, name
        publish = steps[u]
        assert "steps.validate.outputs.upload == 'true'" in publish["if"], name
        assert "--clobber" in publish["run"] and "gh release upload data-latest data/macro_radar.db" in publish["run"]
        # the previous asset is kept for comparison, so a regression is detectable
        fetch = next(s for s in steps if s["name"].startswith("Fetch current DB snapshot"))
        assert "cp data/macro_radar.db data/previous.db" in fetch["run"]


def test_concurrency_and_commit_pattern_preserved():
    for name in ("refresh-data.yml", "intraday-refresh.yml"):
        doc = _load(name)
        assert doc["concurrency"] == {"group": "data-write", "cancel-in-progress": False}, name
    for name in ("refresh-data.yml", "daily-memo.yml", "weekly-memo.yml"):
        text = (WF / name).read_text()
        assert "git stash" not in text and "pull --rebase" not in text, name
        # The commit goes through the fresh-checkout publisher; the soft-reset loop
        # reverted PRs merged during a run (2026-11-04). The race itself, retries and
        # backoff are pinned in tests/test_publish_artifacts.py.
        assert "git reset --soft" not in text, name
        assert "bash scripts/publish_artifacts.sh " in text, name
    assert "data/macro_radar.db merge=ours" in (ROOT / ".gitattributes").read_text()


def test_db_never_committed():
    for name in ("refresh-data.yml", "intraday-refresh.yml", "daily-memo.yml", "weekly-memo.yml"):
        text = (WF / name).read_text()
        assert "git add data/macro_radar.db" not in text, name
    assert re.search(r"^data/macro_radar\.db$", (ROOT / ".gitignore").read_text(), re.M)


def test_memos_depend_on_validated_full_refresh():
    # CS-2: the refresh workflow records each validated full main attempt and wakes both memo queues…
    steps = {s["name"]: s for s in _load("refresh-data.yml")["jobs"]["refresh"]["steps"]}
    assert "Dispatch the memo workflows (validated morning full refresh only)" not in steps
    wake = steps["Wake the memo queues"]
    assert "== 'full'" in wake["if"] and "verdict == 'pass'" in wake["if"] and "refs/heads/main" in wake["if"]
    assert "slot" not in wake["if"]
    assert 'gh workflow run daily-memo.yml -f wake="$RUN_ID"' in wake["run"]
    assert 'gh workflow run weekly-memo.yml -f wake="$RUN_ID"' in wake["run"]
    assert _load("refresh-data.yml")["permissions"]["actions"] == "write"
    meta = steps["Record the validated run for downstream memos"]
    assert "verdict == 'pass'" in meta["if"] and "== 'full'" in meta["if"]
    art = steps["Upload the validated snapshot as a run artifact"]
    assert art["with"]["name"] == "validated-db" and art["if"] == "steps.memo_meta.outcome == 'success'"
    names = [s["name"] for s in _load("refresh-data.yml")["jobs"]["refresh"]["steps"]]
    assert names.index("Upload the validated snapshot as a run artifact") < names.index("Record memo sources") < names.index("Wake the memo queues")
    # …and each memo run sources its database only from the attempt the plan names, checked by hash, or (manual
    # runs, never recorded) from the current release asset.
    for name, generate in (("daily-memo.yml", "Generate daily memo"), ("weekly-memo.yml", "Generate weekly memo")):
        doc = _load(name)
        on = _on(doc)
        assert set(on) == {"workflow_dispatch"} and set(on["workflow_dispatch"]["inputs"]) == {"wake", "run_id", "resend_key"}
        job = next(iter(doc["jobs"].values()))
        steps = {s["name"]: s for s in job["steps"]}
        plan = steps["Plan the memo"]
        assert plan["id"] == "plan" and plan["if"] == "env.MEMO_MODE != 'manual' && github.ref == 'refs/heads/main'"
        dl = steps["Download the source snapshot"]
        assert dl["with"]["name"] == "validated-db" and dl["with"]["run-id"] == "${{ steps.plan.outputs.origin_run_id }}"
        check = steps["Check the source snapshot"]["run"]
        assert "memo_queue.py verify" in check and "--db-sha256" in check and "--validation-sha256" in check
        for s in job["steps"]:
            if s["name"] in (generate, "Send memo email", "Download the source snapshot", "Check the source snapshot"):
                assert s["if"] == "steps.plan.outputs.go == 'true'", (name, s["name"])
            if s["name"].endswith("(manual run)"):
                assert s["if"].startswith("env.MEMO_MODE == 'manual'"), (name, s["name"])


def test_no_secret_is_echoed_to_logs():
    for name in ("refresh-data.yml", "intraday-refresh.yml", "daily-memo.yml", "weekly-memo.yml"):
        doc = _load(name)
        for job in doc["jobs"].values():
            for step in job["steps"]:
                run = step.get("run") or ""
                if "secrets." not in run:
                    continue
                # A secret may be written to .env (removed before publish); it
                # is never echoed to stdout or to the step summary.
                assert "> .env" in run or ">> .env" in run, (name, step["name"])
                assert "GITHUB_STEP_SUMMARY" not in run, (name, step["name"])
            # A job that writes .env removes it (with if: always()) before the end.
            writes = [s for s in job["steps"] if "> .env" in (s.get("run") or "")]
            if writes:
                cleanup = [s for s in job["steps"] if "rm -f .env" in (s.get("run") or "")]
                assert cleanup and all(c.get("if") == "always()" for c in cleanup), name
    assert "EODHD_API_TOKEN" not in (WF / "refresh-data.yml").read_text()


def _module_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text())
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            out.add(node.module.split(".")[0])
    return out


STDLIB = set(sys.stdlib_module_names)
DIST_TO_MODULE = {"python-dotenv": "dotenv", "pyyaml": "yaml", "scikit-learn": "sklearn", "feedparser": "feedparser", "requests": "requests", "pandas": "pandas", "numpy": "numpy", "yfinance": "yfinance"}


def _requirement_modules(req: Path) -> set[str]:
    mods = set()
    for line in req.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        dist = re.split(r"[<>=!\[]", line, maxsplit=1)[0].strip().lower()
        mods.add(DIST_TO_MODULE.get(dist, dist.replace("-", "_")))
    return mods


def test_lean_requirement_sets_cover_their_modules():
    news_mods = _module_imports(ROOT / "src/analytics/news.py") | _module_imports(ROOT / "src/analytics/perplexity.py") | _module_imports(ROOT / "src/db_helpers.py")
    # B4: the AI spend ledger and the monthly cap run on the lean news set too
    news_mods |= _module_imports(ROOT / "src/analytics/ai_spend.py")
    third_party = {m for m in news_mods if m not in STDLIB and m != "src"}
    assert third_party <= _requirement_modules(ROOT / "requirements-news.txt") | {"feedparser"}, third_party
    market_mods = _module_imports(ROOT / "src/market_data/fetch_market.py") | _module_imports(ROOT / "src/market_data/yfinance_client.py")
    # B6: the session rule and the watermark writer run on the lean market set too
    market_mods |= _module_imports(ROOT / "src/market_data/session.py") | _module_imports(ROOT / "src/watermarks.py")
    third_party = {m for m in market_mods if m not in STDLIB and m != "src"}
    assert third_party <= _requirement_modules(ROOT / "requirements-market.txt"), third_party
    # validate_db.py must stay stdlib + api/ (it runs on the lean sets); since Analyst Desk P0c it also imports
    # src/market_data/quality.py, which is itself stdlib + api/, through src/ packages that import nothing
    v = {m for m in _module_imports(ROOT / "scripts/validate_db.py") if m not in STDLIB}
    assert v <= {"api", "src"}, v
    for pkg in ("src/__init__.py", "src/market_data/__init__.py"):
        assert not _module_imports(ROOT / pkg), pkg
    for mod in ("api/freshness.py", "api/calendar.py", "src/market_data/quality.py"):
        deps = {m for m in _module_imports(ROOT / mod) if m not in STDLIB}
        assert deps <= {"api"}, (mod, deps)


def test_earnings_calendar_loads_after_the_calendar_reload_in_full_mode_only():
    """B5 (2026-09-19): large-cap earnings dates load right after the
    hand-maintained calendar (so a manual row is in place to win), in full
    mode only, with the Finnhub key from secrets. The module prints one
    summary line and exits 0 on a missing key or a Finnhub error, so the step
    cannot fail the refresh; full mode installs requirements.txt, which covers
    its imports."""
    steps = _load("refresh-data.yml")["jobs"]["refresh"]["steps"]
    names = [s["name"] for s in steps]
    step = steps[names.index("Reload event calendar (idempotent)") + 1]
    assert step["name"] == "Load earnings calendar"
    assert step["if"] == "steps.mode.outputs.mode == 'full'"
    assert step["env"] == {"FINNHUB_API_KEY": "${{ secrets.FINNHUB_API_KEY }}"}
    assert step["run"].strip() == "python -m src.events.earnings"
    assert names.index("Load earnings calendar") < names.index("Validate the refreshed database")
    third_party = {m for m in _module_imports(ROOT / "src/events/earnings.py") if m not in STDLIB and m != "src"}
    assert third_party <= _requirement_modules(ROOT / "requirements.txt"), third_party


def test_the_earnings_cache_step_runs_after_the_news_feed_in_full_mode_and_cannot_fail_the_refresh():
    """Options Finder earnings cache (plan D1, 2026-10-29): one step after the
    news feed and before the trim, WAL checkpoint and validation, in full mode
    only, never failing the refresh (continue-on-error, a 10-minute bound), with
    only the two keys it reads; full mode installs requirements.txt, which
    covers its imports and the store's."""
    steps = _load("refresh-data.yml")["jobs"]["refresh"]["steps"]
    names = [s["name"] for s in steps]
    # EC7 (Amendment A-1): the ledger fetch step sits between the news feed and the cache step
    assert steps[names.index("Refresh news feed") + 1]["name"] == "Fetch earnings cache ledger"
    step = steps[names.index("Refresh news feed") + 2]
    assert step["name"] == "Load earnings cache (Options Finder)"
    assert step["if"] == "steps.mode.outputs.mode == 'full'"
    assert step["continue-on-error"] is True and step["timeout-minutes"] == 10
    # EC7: plus the built-in GH_TOKEN for the ledger uploads; no new secret
    assert step["env"] == {"FINNHUB_API_KEY": "${{ secrets.FINNHUB_API_KEY }}",
                           "EARNINGS_CACHE_KEY": "${{ secrets.EARNINGS_CACHE_KEY }}",
                           "GH_TOKEN": "${{ secrets.GITHUB_TOKEN }}"}
    assert step["run"].strip() == "python -m src.events.earnings_cache"
    after = names.index("Load earnings cache (Options Finder)")
    for later in ("Trim intraday data to last 30 days (prevent DB bloat)", "Checkpoint WAL into main DB file",
                  "Validate the refreshed database"):
        assert after < names.index(later), later
    assert after > names.index("Load earnings calendar")  # the cross-check reads the dashboard's rows
    assert sum((s.get("run") or "").strip() == "python -m src.events.earnings_cache" for s in steps) == 1
    assert sum("earnings_cache" in (s.get("run") or "") for s in steps) == 3  # EC7: + the two ledger steps
    mods = _module_imports(ROOT / "src/events/earnings_cache.py") | _module_imports(ROOT / "src/events/earnings_store.py")
    third_party = {m for m in mods if m not in STDLIB and m != "src"}
    assert third_party <= _requirement_modules(ROOT / "requirements.txt"), third_party


def test_the_earnings_cache_ledger_steps_are_bounded_and_the_publish_one_always_runs():
    """EC7 (Amendment A-1, design EC 9.2): the ledger is fetched just before the
    cache step and a pending final state is uploaded after the database publish
    even when validation fails or the job is cancelled. Both steps are full mode
    only, cannot fail the refresh, are bounded, and see only the built-in token.
    The database's upload stays gated on validation exactly as before."""
    steps = _load("refresh-data.yml")["jobs"]["refresh"]["steps"]
    names = [s["name"] for s in steps]
    fetch = steps[names.index("Fetch earnings cache ledger")]
    publish = steps[names.index("Publish earnings cache ledger")]
    assert names.index("Fetch earnings cache ledger") + 1 == names.index("Load earnings cache (Options Finder)")
    assert fetch["if"] == "steps.mode.outputs.mode == 'full'"
    assert publish["if"] == "always() && steps.mode.outputs.mode == 'full'"
    for step, flag in ((fetch, "--fetch-ledger"), (publish, "--publish-ledger")):
        assert step["continue-on-error"] is True and step["timeout-minutes"] == 2
        assert step["env"] == {"GH_TOKEN": "${{ secrets.GITHUB_TOKEN }}"}
        assert step["run"].strip() == f"python -m src.events.earnings_cache {flag}"
    for earlier in ("Validate the refreshed database", "Publish validated DB snapshot to data-latest release",
                    "Publish the validation verdict"):
        assert names.index(earlier) < names.index("Publish earnings cache ledger"), earlier
    db_publish = steps[names.index("Publish validated DB snapshot to data-latest release")]
    assert db_publish["if"] == "steps.mode.outputs.mode != 'verify-only' && steps.validate.outputs.upload == 'true'"
    assert "earnings-cache-ledger" not in (db_publish.get("run") or "")


def test_intraday_validates_its_own_feeds():
    """B6 (2026-09-18): intraday runs validate with --mode intraday, which judges
    market_intraday and treats a stale daily close as a warning, so one missed
    post-close run cannot freeze intraday publishing."""
    doc = _load("intraday-refresh.yml")
    job = next(iter(doc["jobs"].values()))
    step = next(s for s in job["steps"] if s["name"] == "Validate the refreshed database")
    assert "--mode intraday " in step["run"] and "--mode market-only" not in step["run"]


def test_the_stored_histories_step_runs_on_the_full_mode_install():
    """fix/prelaunch-1: `python -m src.market_data.asset_history` runs in full
    mode, which installs requirements.txt and requirements-snapshot.txt only,
    and it reaches the API's provider layer (EODHD first, Yahoo the disclosed
    fallback). Every third-party module that path imports must be installed
    there, or the morning run fails at import."""
    files = ["src/market_data/asset_history.py", "src/watermarks.py", "api/calendar.py"]
    files += [str(p.relative_to(ROOT)) for p in sorted((ROOT / "api/providers").glob("*.py"))]
    mods: set[str] = set()
    for f in files:
        mods |= _module_imports(ROOT / f)
    third_party = {m for m in mods if m not in STDLIB and m not in {"src", "api"}}
    full = _requirement_modules(ROOT / "requirements.txt") | _requirement_modules(ROOT / "requirements-snapshot.txt")
    assert third_party <= full, third_party - full
    wf = (WF / "refresh-data.yml").read_text()
    assert "python -m src.market_data.asset_history" in wf
    assert "pip install -r requirements.txt -r requirements-snapshot.txt" in wf


def _pins(req: Path) -> dict[str, str]:
    """Normalized name -> version for every exact `name==version` line."""
    out = {}
    for line in req.read_text().splitlines():
        m = re.fullmatch(r"([A-Za-z0-9._-]+)\s*==\s*(\S+)", line.split("#", 1)[0].strip())
        if m:
            out[re.sub(r"[-_.]+", "-", m.group(1)).lower()] = m.group(2)
    return out


def test_the_snapshot_build_pins_exchange_calendars_like_the_api():
    """fix/snapshot-deps: "Build the public static snapshot" runs the API in
    process on the full-mode install (requirements.txt and
    requirements-snapshot.txt), and /api/credit/oas reads rates through
    src/desk/event_study, which imports exchange_calendars at module level
    (fix/freshness). Without it every full refresh failed at that step and
    published nothing. The pin is the API's, so the snapshot's calendar is the
    one the API serves."""
    api = _pins(ROOT / "requirements-api.txt")
    snapshot = _pins(ROOT / "requirements-snapshot.txt")
    assert "exchange-calendars" in api
    assert snapshot.get("exchange-calendars") == api["exchange-calendars"], (snapshot.get("exchange-calendars"), api["exchange-calendars"])


# ── launch-1: the static site is told when a full refresh publishes ─────────


def test_a_published_full_refresh_asks_vercel_for_a_deploy():
    """The bundle ships the validated snapshot, so a publish that changes it
    triggers a rebuild — but only on a full run that actually uploaded."""
    wf = _load("refresh-data.yml")
    steps = wf["jobs"]["refresh"]["steps"]
    hook = next((s for s in steps if "Vercel" in s.get("name", "")), None)
    assert hook is not None, "no Vercel deploy-hook step"
    cond = hook["if"]
    assert "mode == 'full'" in cond and "upload == 'true'" in cond, cond
    assert hook["env"]["VERCEL_DEPLOY_HOOK"] == "${{ secrets.VERCEL_DEPLOY_HOOK }}"
    body = hook["run"]
    # Absent secret: a note and exit 0, never a failure.
    assert 'if [ -z "$VERCEL_DEPLOY_HOOK" ]' in body and "exit 0" in body
    # Present secret: one POST, and a non-2xx answer warns rather than fails.
    assert len(re.findall(r"\bcurl\s+-", body)) == 1 and "-X POST" in body  # one invocation
    assert "::warning::" in body
    assert "set -e" not in body
    # The hook URL is a secret: it must never be echoed.
    assert "echo \"$VERCEL_DEPLOY_HOOK\"" not in body and "echo $VERCEL_DEPLOY_HOOK" not in body


def test_the_deploy_hook_runs_after_the_release_upload():
    """Order matters: the site rebuilds only once the new snapshot is on the
    release it downloads from."""
    steps = _load("refresh-data.yml")["jobs"]["refresh"]["steps"]
    names = [s.get("name", "") for s in steps]
    publish = next(i for i, n in enumerate(names) if n.startswith("Publish validated DB snapshot"))
    hook = next(i for i, n in enumerate(names) if "Vercel" in n)
    assert hook > publish, names[publish:hook + 1]


# The step body itself, run the way Actions runs it (bash -e) with a stub curl
# on PATH (launch-1 verify loop 1: the text checks above let a doubled "000000"
# and an unbounded curl through).

def _hook_step() -> dict:
    steps = _load("refresh-data.yml")["jobs"]["refresh"]["steps"]
    return next(s for s in steps if "Vercel" in s.get("name", ""))


def _run_hook(tmp_path, *, secret: str | None, curl: str) -> tuple[int, str, str, str]:
    import os
    import subprocess

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    stub = bin_dir / "curl"
    stub.write_text("#!/bin/sh\necho called >> \"$CURL_LOG\"\n" + curl)
    stub.chmod(0o755)
    summary = tmp_path / "summary.md"
    summary.write_text("")
    log = tmp_path / "curl.log"
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "GITHUB_STEP_SUMMARY": str(summary), "CURL_LOG": str(log)}
    if secret is not None:
        env["VERCEL_DEPLOY_HOOK"] = secret
    r = subprocess.run(["bash", "-e", "-c", _hook_step()["run"]], env=env, capture_output=True, text=True, timeout=30)
    calls = log.read_text() if log.exists() else ""
    return r.returncode, r.stdout + r.stderr, summary.read_text(), calls


HOOK = "https://api.vercel.com/v1/integrations/deploy/prj_SECRET/HOOKTOKEN"


def test_the_hook_step_without_the_secret_notes_it_and_succeeds(tmp_path):
    for secret in (None, ""):
        code, out, summary, calls = _run_hook(tmp_path, secret=secret, curl="printf 201\n")
        assert code == 0 and calls == "" and "No VERCEL_DEPLOY_HOOK secret" in summary


@pytest.mark.parametrize("answer, accepted", [("200", True), ("201", True), ("202", True), ("404", False), ("500", False)])
def test_the_hook_step_with_the_secret_posts_once_and_never_fails(tmp_path, answer, accepted):
    code, out, summary, calls = _run_hook(tmp_path, secret=HOOK, curl=f"printf {answer}\n")
    assert code == 0 and calls.count("called") == 1
    assert ("accepted" in summary) is accepted
    assert ("::warning::" in out) is (not accepted)
    assert "HOOKTOKEN" not in out + summary


def test_a_connection_failure_reads_000_once(tmp_path):
    """curl prints 000 itself when it cannot connect, then exits non-zero; the
    step used to append a second 000."""
    code, out, summary, calls = _run_hook(tmp_path, secret=HOOK, curl="printf 000\nexit 7\n")
    assert code == 0
    assert "answered 000 " in summary and "000000" not in summary + out
    assert "HOOKTOKEN" not in out + summary


def test_the_hook_step_is_bounded_and_cannot_fail_the_refresh():
    """A hook that accepts the connection and never answers must not hold the
    data-write queue for GitHub's six hours."""
    step = _hook_step()
    assert "--max-time" in step["run"]
    assert step.get("timeout-minutes") and int(step["timeout-minutes"]) <= 5
    assert step.get("continue-on-error") is True


def test_both_writers_publish_the_validation_verdict_in_a_step_that_never_blocks():
    """FRAME3_API_PLAN.md S-01 (R-07): right after each database publish step,
    under the same condition, a separate step writes publish/validation.json
    with exactly {verdict, mode, timestamp, db_sha256} (the sha256 of
    data/macro_radar.db, scripts/validation_asset.py) and uploads it with
    --clobber; bounded at two minutes and continue-on-error, so a failure only
    leaves the verdict absent. The database's publish step never mentions it."""
    for name, mode in (("refresh-data.yml", None), ("intraday-refresh.yml", "intraday")):
        steps = next(iter(_load(name)["jobs"].values()))["steps"]
        names = [s.get("name", "") for s in steps]
        u = next(i for i, n in enumerate(names) if n.startswith("Publish") and "DB snapshot" in n)
        publish, step = steps[u], steps[u + 1]
        assert step["name"] == "Publish the validation verdict", (name, names[u + 1])
        assert step["if"] == publish["if"], name
        # two minutes since 2026-12-01: room for its two upload attempts (test_every_release_read_and_write_is_retried)
        assert int(step["timeout-minutes"]) == 2 and step["continue-on-error"] is True, name
        assert step["env"]["GH_TOKEN"] == "${{ secrets.GITHUB_TOKEN }}", name
        run = step["run"]
        assert "python scripts/validation_asset.py validation.json data/macro_radar.db publish/validation.json" in run, name
        assert "gh release upload data-latest publish/validation.json --clobber" in run, name
        assert "validation.json" not in publish["run"], f"{name}: a verdict failure must never reach the database upload"
        validate = next(s for s in steps if s.get("name") == "Validate the refreshed database")
        assert "--json validation.json" in validate["run"], name
        if mode:
            assert f"--mode {mode}" in validate["run"], "the intraday validator stays in its own mode"
    # the script the steps run: stdlib only, so the lean market install runs it
    tree = ast.parse((ROOT / "scripts" / "validation_asset.py").read_text())
    mods = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    mods |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
    assert mods <= {"__future__", "hashlib", "json", "sys", "pathlib"}, mods


def test_the_keep_warm_workflow_pings_the_api_every_ten_minutes_and_touches_nothing():
    """desk/usability item 10 (DESK_FRAME3_SPEC §14.10): a cron every ten minutes asks the deployed API's
    liveness route; it reads no secret, holds no permission, writes nothing, and a failed ping fails only itself."""
    doc = _load("keep-api-warm.yml")
    assert doc["name"] == "Keep the API warm"
    on = _on(doc)
    assert on["schedule"] == [{"cron": "*/10 * * * *"}] and "workflow_dispatch" in on
    assert doc["permissions"] == {}
    (job,) = doc["jobs"].values()
    assert job["timeout-minutes"] <= 5
    text = (WF / "keep-api-warm.yml").read_text()
    assert "secrets." not in text and "git push" not in text and "gh release" not in text
    run = "\n".join(s.get("run", "") for s in job["steps"])
    assert "/health/live" in run and "macro-economic-radar-api.onrender.com" in "\n".join(str(s.get("env", "")) for s in job["steps"])


# ── the memo jobs install what their steps import (2026-11-12) ────────────────
# Daily memo run 43176419966 (the first queued memo, session 2026-11-11) failed at
# "Pin the private copy to the session": scripts/memo_queue.py pin reads
# close_sentinel.asset_symbols(), which imports src.market_data.asset_history,
# which imports api.providers.eodhd, which needs httpx. The job installed only
# requirements.txt. The checks below follow every first-party import (function-level
# ones too) from every Python entry point the job runs, and require each third-party
# module they reach to come from a file the job's install step names.

FIRST_PARTY = {"api", "src", "scripts"}
# Modules that arrive as a dependency of a listed distribution, or under another name.
MODULE_PROVIDED_BY = {
    "starlette": "fastapi", "scipy": "scikit-learn", "sklearn": "scikit-learn",
    "riskfolio": "riskfolio-lib", "yaml": "pyyaml", "dotenv": "python-dotenv",
    "jinja2": "jinja2", "exchange_calendars": "exchange_calendars",
}


def _first_party_file(mod: str) -> Path | None:
    p = ROOT.joinpath(*mod.split("."))
    if (p / "__init__.py").exists():
        return p / "__init__.py"
    if p.with_suffix(".py").exists():
        return p.with_suffix(".py")
    return None


def _imports_of(path: Path) -> list[tuple[str, int]]:
    pkg = path.relative_to(ROOT).with_suffix("").parts[:-1]
    out: list[tuple[str, int]] = []
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            out += [(a.name, node.lineno) for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = ".".join(pkg[: len(pkg) - node.level + 1]) if node.level else ""
            mod = ".".join(x for x in (base, node.module or "") if x)
            out.append((mod, node.lineno))
            out += [(f"{mod}.{a.name}", node.lineno) for a in node.names]
    return out


def _third_party_reached(entries: list[Path]) -> dict[str, str]:
    """{third-party top-level module: first file:line that imports it}, over the
    transitive first-party import closure of ``entries``."""
    seen: set[Path] = set()
    found: dict[str, str] = {}
    todo = list(entries)
    while todo:
        f = todo.pop()
        if f in seen:
            continue
        seen.add(f)
        for mod, line in _imports_of(f):
            top = mod.split(".")[0]
            if top in FIRST_PARTY:
                parts = mod.split(".")
                todo += [r for i in range(1, len(parts) + 1) if (r := _first_party_file(".".join(parts[:i])))]
            elif top and top not in STDLIB:
                found.setdefault(top, f"{f.relative_to(ROOT)}:{line}")
    return found


def _job_entry_points(job: dict) -> list[Path]:
    entries: list[Path] = []
    for step in job["steps"]:
        run = step.get("run") or ""
        for script in re.findall(r"\bpython3?\s+((?:scripts|src)/[\w/]+\.py)", run):
            entries.append(ROOT / script)
        for mod in re.findall(r"\bpython3?\s+-m\s+((?:scripts|src|api)(?:\.\w+)+)", run):
            entries.append(_first_party_file(mod))
    assert entries and all(e is not None and e.exists() for e in entries), entries
    return entries


def _job_installed(job: dict) -> set[str]:
    installs = [s for s in job["steps"] if (s.get("run") or "").lstrip().startswith("pip install")]
    assert len(installs) == 1, [s["name"] for s in installs]
    files = re.findall(r"-r\s+(\S+)", installs[0]["run"])
    assert files, installs[0]["run"]
    dists: set[str] = set()
    for req in files:
        for line in (ROOT / req).read_text().splitlines():
            line = line.split("#", 1)[0].strip()
            if line:
                dists.add(re.split(r"[<>=!\[;\s]", line, maxsplit=1)[0].strip().lower())
    return dists


@pytest.mark.parametrize("name", ["daily-memo.yml", "weekly-memo.yml"])
def test_memo_job_installs_every_module_its_steps_import(name):
    job = _load(name)["jobs"]["email-memo"]
    dists = _job_installed(job)
    reached = _third_party_reached(_job_entry_points(job))
    missing = {m: where for m, where in reached.items()
               if MODULE_PROVIDED_BY.get(m, m).lower() not in dists and m.replace("_", "-") not in dists}
    assert not missing, missing


def test_the_import_walk_reaches_httpx_through_the_pin_step():
    # The walk itself: memo_queue.py reaches httpx only through a function-level import
    # (close_sentinel.asset_symbols -> asset_history -> api.providers.eodhd).
    reached = _third_party_reached([ROOT / "scripts/memo_queue.py"])
    assert "httpx" in reached, reached


# ── release I/O retries, fail-closed fetch, Node 24 artifact actions (2026-12-01) ──
# Refresh Data #2465 (2026-11-17) failed once on "release not found" from a release that
# existed, and every gh release call had one attempt. The fetch step treated an unreadable
# release on this repo as "no release yet" and built without data/previous.db, which turns
# off the validator's row-loss and regression checks. The artifact actions at @v4 ran on
# Node 20 and warned on every run.

import json  # noqa: E402
import subprocess  # noqa: E402

DATA_WORKFLOWS = ("refresh-data.yml", "intraday-refresh.yml", "daily-memo.yml", "weekly-memo.yml")
RETRY = ROOT / "scripts" / "gh_retry.sh"
SOURCE = ". scripts/gh_retry.sh"
GH_RELEASE = re.compile(r"\bgh release (view|create|download|upload)\b")
UPLOAD_FORM = re.compile(r'^gh_upload_retry gh release upload data-latest \S+ --clobber --repo "\$DATA_RELEASE_REPO"$')
LOWERED = re.compile(r"^GH_RETRY_ATTEMPTS=(\d+)\b")
# The time budget a bounded step must leave for its release calls (independent review, P3:
# counting only the waits left about 25 s for everything else in a one-minute step). Waits
# between attempts are 5, 10, 20 s; each attempt of a view or download is allowed 15 s, each
# upload attempt 25 s (the upload plus the release read that confirms it), and the step's own
# work (its Python script, hashing) 10 s. An allowance, not a guarantee: a step cut off by its
# timeout only loses best-effort metadata (every bounded step here is continue-on-error).
WAITS = (5, 10, 20)
CALL_S, UPLOAD_S, STEP_S = 15, 25, 10


def _budget_s(calls: list[str], attempts: int) -> int:
    waits = sum(WAITS[: attempts - 1])
    per = [UPLOAD_S if ln.startswith("gh_upload_retry") else CALL_S for ln in calls if "retry gh release" in ln]
    return STEP_S + sum(waits + attempts * p for p in per)


def _all_steps(name: str) -> list[dict]:
    return [s for job in _load(name)["jobs"].values() for s in job["steps"]]


@pytest.mark.parametrize("name", DATA_WORKFLOWS)
def test_every_release_read_and_write_is_retried(name):
    seen = 0
    for step in _all_steps(name):
        run = step.get("run") or ""
        calls = [ln.strip() for ln in run.splitlines() if GH_RELEASE.search(ln)]
        if not calls:
            continue
        seen += 1
        for ln in calls:
            verb = GH_RELEASE.search(ln).group(1)
            if verb == "create":
                # creating the release is not repeatable; it only follows a failed (retried) view
                assert "retry" not in ln, (step["name"], ln)
                continue
            if verb == "upload":
                # an upload is retried only after the release shows it did not land (gh_upload_retry)
                assert UPLOAD_FORM.match(ln), (step["name"], ln)
                continue
            assert re.search(r"\bgh_retry gh release " + verb + r"\b", ln), (step["name"], ln)
        lines = [ln.strip() for ln in run.splitlines()]
        assert SOURCE in lines, f"{step['name']}: sources the helper"
        first_call = min(i for i, ln in enumerate(lines) if GH_RELEASE.search(ln))
        assert lines.index(SOURCE) < first_call, f"{step['name']}: the helper is sourced before the first call"
        lowered = [int(m.group(1)) for ln in lines if (m := LOWERED.match(ln))]
        assert len(lowered) <= 1, step["name"]
        if lowered:
            # only a bounded best-effort step lowers its attempts, right after sourcing, and keeps a retry
            assert step.get("timeout-minutes") and step.get("continue-on-error") is True, step["name"]
            assert lines.index(SOURCE) + 1 == next(i for i, ln in enumerate(lines) if LOWERED.match(ln)), step["name"]
            assert 2 <= lowered[0] < 4, step["name"]
        # a bounded step still has room for every attempt it can make, not only the waits
        if step.get("timeout-minutes"):
            attempts = lowered[0] if lowered else 4
            assert _budget_s(calls, attempts) <= int(step["timeout-minutes"]) * 60, (step["name"], _budget_s(calls, attempts))
    assert seen >= 1, name
    # the job checks the repo out before any step sources the helper
    for job in _load(name)["jobs"].values():
        names = [s.get("uses", "") for s in job["steps"]]
        first_source = next((i for i, s in enumerate(job["steps"]) if SOURCE in (s.get("run") or "")), None)
        if first_source is not None:
            assert any(u.startswith("actions/checkout@") for u in names[:first_source]), name


def _retry(script: str, tmp_path: Path, **env) -> subprocess.CompletedProcess:
    """Source the helper with a recording `sleep`, then run `script` under the runner's `bash -e`."""
    prelude = f". {RETRY}\nsleep() {{ echo \"$1\" >> {tmp_path}/slept; }}\n"
    full_env = {"PATH": "/usr/bin:/bin", **env}
    return subprocess.run(["bash", "-e", "-c", prelude + script], cwd=tmp_path, env=full_env,
                          capture_output=True, text=True, timeout=30)


def _flaky(tmp_path: Path, failures: int, code: int = 1) -> str:
    """A command that fails `failures` times with `code`, then succeeds, counting its calls."""
    cmd = tmp_path / "flaky"
    cmd.write_text("#!/usr/bin/env bash\n"
                   f"n=$(( $(cat {tmp_path}/calls 2>/dev/null || echo 0) + 1 )); echo $n > {tmp_path}/calls\n"
                   f"[ $n -gt {failures} ] && {{ echo ok; exit 0; }}; exit {code}\n")
    cmd.chmod(0o755)
    return str(cmd)


def _read(path: Path) -> list[str]:
    return path.read_text().split() if path.exists() else []


@pytest.mark.parametrize("failures", [0, 1, 3])
def test_gh_retry_returns_on_the_first_success(tmp_path, failures):
    done = _retry(f"gh_retry {_flaky(tmp_path, failures)} release download x\necho after", tmp_path)
    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == ["ok", "after"]
    assert _read(tmp_path / "calls") == [str(failures + 1)]
    assert _read(tmp_path / "slept") == ["5", "10", "20"][:failures]


def test_gh_retry_gives_up_after_four_attempts_with_the_last_exit_code_and_stops_a_bash_e_step(tmp_path):
    done = _retry(f"gh_retry {_flaky(tmp_path, 99, code=7)} release upload x\necho after", tmp_path)
    assert done.returncode == 7 and "after" not in done.stdout
    assert _read(tmp_path / "calls") == ["4"]
    assert _read(tmp_path / "slept") == ["5", "10", "20"]
    assert "failed 4 times (last exit 7); giving up" in done.stderr
    # the arguments after the subcommand (asset paths, --repo) are never printed
    assert "--repo" not in done.stderr


def test_gh_retry_failure_is_visible_to_if_and_or(tmp_path):
    flaky = _flaky(tmp_path, 99)
    done = _retry(f"if ! gh_retry {flaky} a b; then echo caught; fi\n"
                  f"gh_retry {flaky} a b || echo fallback\necho end", tmp_path, GH_RETRY_DELAY="0")
    assert done.returncode == 0 and done.stdout.split() == ["caught", "fallback", "end"]


def test_gh_retry_attempts_can_only_be_lowered_and_the_delay_never_set_by_a_workflow(tmp_path):
    done = _retry(f"gh_retry {_flaky(tmp_path, 99)} a b || true", tmp_path, GH_RETRY_ATTEMPTS="2")
    assert _read(tmp_path / "calls") == ["2"] and _read(tmp_path / "slept") == ["5"]
    for name in DATA_WORKFLOWS:
        text = (WF / name).read_text()
        assert "GH_RETRY_DELAY" not in text, name
        # the attempts are lowered only inside bounded steps (test_every_release_read_and_write_is_retried)
        for job in _load(name)["jobs"].values():
            assert "GH_RETRY_ATTEMPTS" not in json.dumps(job.get("env", {})), name
            for step in job["steps"]:
                assert "GH_RETRY_ATTEMPTS" not in json.dumps(step.get("env", {})), (name, step.get("name"))


@pytest.mark.parametrize("name", ["refresh-data.yml", "intraday-refresh.yml"])
@pytest.mark.parametrize("failures, ok", [(0, True), (3, True), (4, False)])
def test_the_db_fetch_retries_then_stops_the_run_without_a_previous_database(tmp_path, name, failures, ok):
    step = next(s for s in _all_steps(name) if s["name"] == "Fetch current DB snapshot from data-latest release")
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "gh_retry.sh").write_text(RETRY.read_text())
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "gh").write_text(
        "#!/usr/bin/env bash\n"
        f"n=$(( $(cat {tmp_path}/calls 2>/dev/null || echo 0) + 1 )); echo $n > {tmp_path}/calls\n"
        f'if [ "$1 $2" = "release download" ] && [ $n -gt {failures} ]; then mkdir -p data && printf db > data/macro_radar.db; exit 0; fi\n'
        "echo 'release not found' >&2; exit 1\n")
    (bindir / "gh").chmod(0o755)
    env = {"PATH": f"{bindir}:/usr/bin:/bin", "DATA_RELEASE_REPO": "o/r", "GITHUB_REPOSITORY": "o/r",
           "GH_TOKEN": "t", "GH_RETRY_DELAY": "0"}
    done = subprocess.run(["bash", "-e", "-c", step["run"]], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30)
    if ok:
        assert done.returncode == 0, done.stderr
        assert (tmp_path / "data" / "previous.db").read_bytes() == b"db"
    else:
        assert done.returncode == 1
        assert "::error::Could not read data-latest" in done.stdout
        assert not (tmp_path / "data" / "previous.db").exists()
        assert _read(tmp_path / "calls") == ["4"]


@pytest.mark.parametrize("name", ["refresh-data.yml", "intraday-refresh.yml"])
def test_an_empty_download_also_stops_the_run(tmp_path, name):
    step = next(s for s in _all_steps(name) if s["name"] == "Fetch current DB snapshot from data-latest release")
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "gh_retry.sh").write_text(RETRY.read_text())
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "gh").write_text("#!/usr/bin/env bash\nmkdir -p data && : > data/macro_radar.db\n")
    (bindir / "gh").chmod(0o755)
    env = {"PATH": f"{bindir}:/usr/bin:/bin", "DATA_RELEASE_REPO": "o/r", "GITHUB_REPOSITORY": "o/r", "GH_TOKEN": "t"}
    done = subprocess.run(["bash", "-e", "-c", step["run"]], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30)
    assert done.returncode == 1 and "::error::Could not read data-latest" in done.stdout
    assert not (tmp_path / "data" / "previous.db").exists()


# A fake `gh` over a directory standing in for the release (independent review of PR 77).
# Each `release upload` takes the next behaviour from plan.txt (the last one repeats):
#   ok           the asset is replaced and gh succeeds
#   accept-fail  GitHub keeps the new asset but gh reports a failure (a lost response)
#   delete-fail  --clobber deletes the asset, then the upload fails
#   fail         nothing changes and gh fails (GitHub refused before deleting)
# Without --clobber an upload fails whenever an asset of that name exists, as gh's does.
# `api repos/.../releases/tags/...` answers "<state> <digest>" for the asset, nothing when it
# is absent, and fails while api-down exists (once, when the file is not empty). nodigest
# makes it answer a null digest, starter a partial upload's state; appear.bin is copied in as the asset right after a read
# that found none (another copy arriving between the read and the retry).
FAKE_GH = r"""#!/usr/bin/env bash
T="$FAKE_ROOT"; mkdir -p "$T/remote"
sum() { if command -v sha256sum >/dev/null; then sha256sum "$1"; else shasum -a 256 "$1"; fi; }
if [ "$1 $2" = "release upload" ]; then
  n=$(( $(cat "$T/uploads" 2>/dev/null || echo 0) + 1 )); echo $n > "$T/uploads"
  echo "$*" >> "$T/upload-args"
  name=$(basename "$4")
  case " $* " in *" --clobber "*) clob=1 ;; *) clob=0 ;; esac
  if [ $clob = 0 ] && [ -f "$T/remote/$name" ]; then echo "asset under the same name already exists" >&2; exit 1; fi
  how=$(sed -n "${n}p" "$T/plan.txt"); [ -n "$how" ] || how=$(tail -n 1 "$T/plan.txt")
  case "$how" in
    ok) cp "$4" "$T/remote/$name"; exit 0 ;;
    accept-fail) cp "$4" "$T/remote/$name"; echo "HTTP 502: connection reset" >&2; exit 1 ;;
    delete-fail) [ $clob = 1 ] && rm -f "$T/remote/$name"; echo "HTTP 502" >&2; exit 1 ;;
    *) echo "HTTP 502" >&2; exit 1 ;;
  esac
fi
if [ "$1" = "api" ]; then
  echo x >> "$T/reads"
  if [ -e "$T/api-down" ]; then [ -s "$T/api-down" ] && rm "$T/api-down"; echo "HTTP 503" >&2; exit 1; fi
  name=$(printf '%s' "$4" | sed -n 's/.*\.name == "\([^"]*\)".*/\1/p')
  if [ -f "$T/remote/$name" ]; then
    state=uploaded; [ -e "$T/starter" ] && state=starter
    if [ -e "$T/nodigest" ]; then echo "$state null"; else echo "$state sha256:$(sum "$T/remote/$name" | cut -d' ' -f1)"; fi
  elif [ -f "$T/appear.bin" ]; then
    mv "$T/appear.bin" "$T/remote/$name"
  fi
  exit 0
fi
if [ "$1 $2" = "release download" ]; then
  shift 3; pat=; dir=.
  while [ $# -gt 0 ]; do case "$1" in -p|--pattern) pat=$2; shift 2 ;; -D|--dir) dir=$2; shift 2 ;; *) shift ;; esac; done
  [ -f "$T/remote/$pat" ] || { echo "no asset matching $pat" >&2; exit 1; }
  mkdir -p "$dir" && cp "$T/remote/$pat" "$dir/$pat"; exit 0
fi
exit 0
"""


def _fake_release(tmp_path: Path, plan: list[str], remote: dict | None = None) -> dict:
    root = tmp_path / "fake"
    (root / "remote").mkdir(parents=True)
    for name, data in (remote or {}).items():
        (root / "remote" / name).write_bytes(data)
    (root / "plan.txt").write_text("\n".join(plan) + "\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "gh").write_text(FAKE_GH)
    (bindir / "gh").chmod(0o755)
    return {"PATH": f"{bindir}:/usr/bin:/bin", "FAKE_ROOT": str(root), "DATA_RELEASE_REPO": "o/r",
            "GITHUB_REPOSITORY": "o/r", "GH_TOKEN": "t", "GH_RETRY_DELAY": "0"}


def _step(name: str, title: str) -> str:
    return next(s for s in _all_steps(name) if s["name"] == title)["run"]


def _run_in(workdir: Path, script: str, env: dict) -> subprocess.CompletedProcess:
    (workdir / "scripts").mkdir(parents=True, exist_ok=True)
    (workdir / "scripts" / "gh_retry.sh").write_text(RETRY.read_text())
    return subprocess.run(["bash", "-e", "-c", script], cwd=workdir, env=env, capture_output=True, text=True, timeout=30)


WRITERS = [("refresh-data.yml", "Publish validated DB snapshot to data-latest release"),
           ("intraday-refresh.yml", "Publish updated DB snapshot to data-latest release")]


def _publish_then_fetch(tmp_path: Path, name: str, title: str, env: dict):
    pub = tmp_path / "publish"
    (pub / "data").mkdir(parents=True)
    (pub / "data" / "macro_radar.db").write_bytes(b"new validated db")
    done = _run_in(pub, _step(name, title), env)
    nxt = tmp_path / "next"
    nxt.mkdir()
    fetched = _run_in(nxt, _step(name, "Fetch current DB snapshot from data-latest release"), env)
    return done, fetched, nxt


@pytest.mark.parametrize("name, title", WRITERS)
def test_an_upload_github_accepted_is_never_deleted_by_a_retry(tmp_path, name, title):
    # First review: GitHub saves the new database but gh reports a failure. A retry with
    # --clobber would delete that copy, and a failing replacement would leave no database, so the
    # next refresh's fetch would stop. The helper reads the release first and finds the copy.
    env = _fake_release(tmp_path, ["accept-fail", "delete-fail"], remote={"macro_radar.db": b"old db"})
    done, fetched, nxt = _publish_then_fetch(tmp_path, name, title, env)
    assert done.returncode == 0, done.stderr
    assert (tmp_path / "fake" / "remote" / "macro_radar.db").read_bytes() == b"new validated db"
    assert _read(tmp_path / "fake" / "uploads") == ["1"], "no second upload after the copy was found"
    assert "on the release with this file's digest" in done.stderr
    assert fetched.returncode == 0, fetched.stdout + fetched.stderr
    assert (nxt / "data" / "previous.db").read_bytes() == b"new validated db"


@pytest.mark.parametrize("name, title", WRITERS)
@pytest.mark.parametrize("case", ["other-digest", "no-digest"])
def test_a_copy_that_is_not_this_file_is_left_in_place(tmp_path, name, title, case):
    # Re-review P2: after a failed upload the release holds a database that is not this file
    # (GitHub refused before deleting, or reports no digest). Uploading again with --clobber
    # deleted it, and a failing replacement left none. Now the step fails and the copy stays.
    env = _fake_release(tmp_path, ["fail", "delete-fail"], remote={"macro_radar.db": b"old db"})
    if case == "no-digest":
        (tmp_path / "fake" / "nodigest").write_text("")
    done, fetched, nxt = _publish_then_fetch(tmp_path, name, title, env)
    assert done.returncode != 0
    assert "leaving it in place" in done.stderr
    assert _read(tmp_path / "fake" / "uploads") == ["1"]
    assert (tmp_path / "fake" / "remote" / "macro_radar.db").read_bytes() == b"old db"
    assert fetched.returncode == 0, fetched.stdout + fetched.stderr
    assert (nxt / "data" / "previous.db").read_bytes() == b"old db"


@pytest.mark.parametrize("name, title", WRITERS)
def test_a_copy_that_appears_before_the_retry_is_not_deleted(tmp_path, name, title):
    # Re-review P2: the release showed no database, then one appeared before the retry. The
    # retry has no --clobber, so it fails on the existing name instead of deleting it.
    env = _fake_release(tmp_path, ["delete-fail", "ok"], remote={"macro_radar.db": b"old db"})
    (tmp_path / "fake" / "appear.bin").write_bytes(b"another copy")
    done, fetched, nxt = _publish_then_fetch(tmp_path, name, title, env)
    assert done.returncode != 0 and "leaving it in place" in done.stderr
    assert (tmp_path / "fake" / "remote" / "macro_radar.db").read_bytes() == b"another copy"
    args = (tmp_path / "fake" / "upload-args").read_text().splitlines()
    assert len(args) == 2 and "--clobber" in args[0].split() and "--clobber" not in args[1].split()
    assert fetched.returncode == 0 and (nxt / "data" / "previous.db").read_bytes() == b"another copy"


@pytest.mark.parametrize("name, title", WRITERS)
def test_a_partial_upload_of_this_file_is_not_taken_for_success(tmp_path, name, title):
    # Codex round 6: an asset whose upload did not finish (state "starter") carries this file's
    # name and may carry its digest, but is not a published database. The helper does not call
    # it success and does not upload over it: the step fails and the asset is left to GitHub.
    env = _fake_release(tmp_path, ["accept-fail", "ok"], remote={"macro_radar.db": b"old db"})
    (tmp_path / "fake" / "starter").write_text("")
    pub = tmp_path / "publish"
    (pub / "data").mkdir(parents=True)
    (pub / "data" / "macro_radar.db").write_bytes(b"new validated db")
    done = _run_in(pub, _step(name, title), env)
    assert done.returncode != 0
    assert "leaving it in place" in done.stderr and "starter sha256:" in done.stderr
    assert _read(tmp_path / "fake" / "uploads") == ["1"]


def test_a_blind_retry_would_have_deleted_the_accepted_upload(tmp_path):
    # The hazard the helper avoids, shown with gh_retry around the same upload (PR 77 at afd8781).
    env = _fake_release(tmp_path, ["accept-fail", "delete-fail"], remote={"macro_radar.db": b"old db"})
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "macro_radar.db").write_bytes(b"new validated db")
    done = _run_in(tmp_path, '. scripts/gh_retry.sh\n'
                   'gh_retry gh release upload data-latest data/macro_radar.db --clobber --repo "$DATA_RELEASE_REPO"', env)
    assert done.returncode == 1
    assert not (tmp_path / "fake" / "remote" / "macro_radar.db").exists()


def _upload(tmp_path: Path, env: dict, data: bytes = b"new") -> subprocess.CompletedProcess:
    (tmp_path / "data").mkdir(exist_ok=True)
    (tmp_path / "data" / "macro_radar.db").write_bytes(data)
    return _run_in(tmp_path, '. scripts/gh_retry.sh\n'
                   'gh_upload_retry gh release upload data-latest data/macro_radar.db --clobber --repo "$DATA_RELEASE_REPO"\n'
                   'echo after', env)


@pytest.mark.parametrize("plan, uploads", [
    (["ok"], 1),
    (["accept-fail"], 1),                             # landed: found by its digest
    (["delete-fail", "ok"], 2),                       # confirmed gone: upload again
    (["delete-fail", "delete-fail", "ok"], 3),
])
def test_gh_upload_retry_uploads_again_only_into_a_confirmed_gap_and_never_with_clobber(tmp_path, plan, uploads):
    env = _fake_release(tmp_path, plan, remote={"macro_radar.db": b"old"})
    done = _upload(tmp_path, env)
    assert done.returncode == 0 and done.stdout.split() == ["after"], done.stderr
    assert (tmp_path / "fake" / "remote" / "macro_radar.db").read_bytes() == b"new"
    assert _read(tmp_path / "fake" / "uploads") == [str(uploads)]
    args = [ln.split() for ln in (tmp_path / "fake" / "upload-args").read_text().splitlines()]
    assert "--clobber" in args[0] and all("--clobber" not in a for a in args[1:])


def test_gh_upload_retry_does_not_upload_while_it_cannot_read_the_release(tmp_path):
    # the upload landed but its answer was lost and the first read fails too: wait and read again
    env = _fake_release(tmp_path, ["accept-fail", "delete-fail"], remote={"macro_radar.db": b"old"})
    (tmp_path / "fake" / "api-down").write_text("once")
    done = _upload(tmp_path, env)
    assert done.returncode == 0, done.stderr
    assert _read(tmp_path / "fake" / "uploads") == ["1"] and len(_read(tmp_path / "fake" / "reads")) == 2
    assert (tmp_path / "fake" / "remote" / "macro_radar.db").read_bytes() == b"new"


def test_gh_upload_retry_gives_up_counting_real_uploads_and_stops_a_bash_e_step(tmp_path):
    # the asset stays gone and every upload fails: four uploads, four reads
    env = _fake_release(tmp_path, ["delete-fail"], remote={"macro_radar.db": b"old"})
    done = _upload(tmp_path, env)
    assert done.returncode == 1 and "after" not in done.stdout
    assert _read(tmp_path / "fake" / "uploads") == ["4"]
    assert "not confirmed after 4 upload(s) and 4 read(s)" in done.stderr and "o/r" not in done.stderr
    # re-review P3: a release that stays unreadable gets one upload, and the message says one
    env2 = _fake_release(tmp_path / "b", ["fail"], remote={"macro_radar.db": b"old"})
    (tmp_path / "b" / "fake" / "api-down").write_text("")
    done = _upload(tmp_path / "b", {**env2, "GH_RETRY_ATTEMPTS": "2"})
    assert done.returncode == 1 and _read(tmp_path / "b" / "fake" / "uploads") == ["1"]
    assert "not confirmed after 1 upload(s) and 2 read(s)" in done.stderr
    assert (tmp_path / "b" / "fake" / "remote" / "macro_radar.db").read_bytes() == b"old"


def test_gh_upload_retry_refuses_any_other_form(tmp_path):
    env = _fake_release(tmp_path, ["ok"])
    done = _run_in(tmp_path, '. scripts/gh_retry.sh\ngh_upload_retry gh release upload data-latest x --repo o/r', env)
    assert done.returncode == 2 and "expects" in done.stderr
    assert not (tmp_path / "fake" / "uploads").exists()


@pytest.mark.parametrize("name", DATA_WORKFLOWS)
def test_artifact_actions_are_on_their_node24_majors(name):
    # upload-artifact v6 and download-artifact v7 are the first majors whose action.yml runs on node24;
    # neither changes how a named artifact is uploaded or downloaded (v7/v8 add direct uploads and ESM)
    uses = [s["uses"] for s in _all_steps(name) if "uses" in s]
    for u in uses:
        if u.startswith("actions/upload-artifact@"):
            assert u == "actions/upload-artifact@v6", (name, u)
        if u.startswith("actions/download-artifact@"):
            assert u == "actions/download-artifact@v7", (name, u)
    assert "artifact@v4" not in (WF / name).read_text(), name
