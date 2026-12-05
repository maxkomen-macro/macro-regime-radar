"""The refresh dispatcher (scheduler/, a Cloudflare Worker, 2026-12-01).

GitHub started about one scheduled refresh in ten by late November 2026, hours
late. The Worker starts the same runs through workflow_dispatch on a five-minute
cron. These tests run its own suite (node --test) and pin its timetable to the
GitHub crons it copies, its modes to the ones Refresh Data accepts, and its
config to holding no secret."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
SCHED = ROOT / "scheduler"
WF = ROOT / ".github" / "workflows"
sys.path.insert(0, str(ROOT))
from scripts.workflow_mode import MODES, SCHEDULE_MODES  # noqa: E402

NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node is not installed (Node 22 is the project's web toolchain)")


def _node_json(expr: str) -> object:
    script = f"import('{(SCHED / 'src' / 'plan.mjs').as_uri()}').then(m => console.log(JSON.stringify({expr})))"
    done = subprocess.run([NODE, "--input-type=module", "-e", script], capture_output=True, text=True, timeout=60, check=True)
    return json.loads(done.stdout)


@needs_node
def test_the_worker_suite_passes():
    files = sorted(str(p) for p in (SCHED / "test").glob("*.test.mjs"))
    assert len(files) >= 2, files
    # The TAP reporter by name: Node 23+ prints the "spec" reporter by default (reviewer P3, Node 26).
    done = subprocess.run([NODE, "--test", "--test-reporter=tap", *files], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stdout[-4000:] + done.stderr[-2000:]
    assert re.search(r"^# fail 0$", done.stdout, re.M), done.stdout[-2000:]


def _dow(field: str) -> list[int]:
    if field == "*":
        return list(range(7))
    lo, _, hi = field.partition("-")
    return list(range(int(lo), int(hi or lo) + 1))


@needs_node
def test_the_timetable_copies_the_github_crons():
    tt = _node_json("m.TIMETABLE")
    full = [c for c, mode in SCHEDULE_MODES.items() if mode == "full"]
    assert len(full) == len(tt["full"]) == 2
    for cron in full:
        minute, hour, _, _, dow = cron.split()
        match = [s for s in tt["full"] if s["hour"] == int(hour) and 0 <= int(minute) - s["minute"] < 5]
        assert len(match) == 1, (cron, tt["full"])
        assert match[0]["days"] == _dow(dow), cron
    (news,) = [c for c, mode in SCHEDULE_MODES.items() if mode == "news-only"]
    assert 0 <= int(news.split()[0]) - tt["news"]["minute"] < 5 and news.split()[1:] == ["*", "*", "*", "*"]
    assert tt["news"]["days"] == list(range(7))
    (cron,) = [s["cron"] for s in yaml.safe_load((WF / "intraday-refresh.yml").read_text())["on"]["schedule"]]
    minute, hours, _, _, dow = cron.split()
    assert minute.endswith("/5") and hours == f"{tt['intraday']['fromHour']}-{tt['intraday']['toHour']}"
    assert tt["intraday"]["days"] == _dow(dow)


@needs_node
def test_every_mode_it_starts_is_one_refresh_data_accepts():
    on = yaml.safe_load((WF / "refresh-data.yml").read_text())
    on = on.get("on") or on.get(True)
    accepted = on["workflow_dispatch"]["inputs"]["mode"]["options"]
    assert accepted == list(MODES)
    src = (SCHED / "src" / "plan.mjs").read_text()
    started = set(re.findall(r'mode: "([a-z-]+)"', src))
    assert started == {"full", "news-only"} and started <= set(accepted)
    intraday = yaml.safe_load((WF / "intraday-refresh.yml").read_text())
    intraday_on = intraday.get("on") or intraday.get(True)
    assert "workflow_dispatch" in intraday_on and not (intraday_on["workflow_dispatch"] or {}).get("inputs")
    # both workflows the Worker starts share the data-write group its waiting rule relies on
    for name in ("refresh-data.yml", "intraday-refresh.yml"):
        assert yaml.safe_load((WF / name).read_text())["concurrency"] == {"group": "data-write", "cancel-in-progress": False}
    assert _node_json("m.DATA_WRITE") == ["refresh-data.yml", "intraday-refresh.yml"]


def test_the_worker_config_holds_no_secret_and_targets_this_repo():
    cfg = tomllib.loads((SCHED / "wrangler.toml").read_text())
    assert cfg["main"] == "src/index.mjs" and (SCHED / cfg["main"]).is_file()
    assert cfg["triggers"]["crons"] == ["*/5 * * * *"]
    assert cfg["vars"] == {"GITHUB_REPO": "maxkomen-macro/macro-regime-radar", "DRY_RUN": "false"}
    # every tick runs in one SQLite-backed Durable Object (the only kind the Workers Free plan offers)
    assert cfg["durable_objects"]["bindings"] == [{"name": "GATE", "class_name": "DispatchGate"}]
    assert cfg["migrations"] == [{"tag": "v1", "new_sqlite_classes": ["DispatchGate"]}]
    text = "\n".join(p.read_text() for p in SCHED.rglob("*") if p.is_file())
    for pattern in (r"gh[pousr]_[A-Za-z0-9]{20,}", r"github_pat_[A-Za-z0-9_]{20,}"):
        assert not re.search(pattern, text), pattern
    index = (SCHED / "src" / "index.mjs").read_text()
    # the token only ever goes into the Authorization header, and the Worker calls only GitHub's API
    assert index.count("env.GITHUB_TOKEN") == 2 and index.count("console.log(") == 1 and "console.log(JSON.stringify(out))" in index
    # api.github.com is the only host it calls; the other URL is the Durable Object's own request
    # (a stub's fetch() never leaves Cloudflare), sent only through the GATE binding
    assert re.findall(r'https://[a-z.-]+', index) == ["https://api.github.com", "https://dispatch-gate.internal"]
    assert re.search(r'gate\.fetch\("https://dispatch-gate\.internal/tick"', index)


@needs_node
def test_the_step_that_proves_a_run_is_not_full_runs_only_in_full_mode():
    # The Worker reads a hand-started run's mode from its jobs: the full-only step
    # skipped means the run was news, market or verify (Codex S-02). Renaming the
    # step, or running it in another mode, would make every run look full.
    # Codex S-03: a skip proves another mode only when the mode step succeeded and
    # nothing between the two steps can fail the job.
    mode_name, name = _node_json("[m.MODE_STEP, m.FULL_ONLY_STEP]")
    jobs = yaml.safe_load((WF / "refresh-data.yml").read_text())["jobs"]
    holders = [(job, s) for job, body in jobs.items() for s in body.get("steps", []) if s.get("name") == name]
    assert len(holders) == 1, holders
    job, step = holders[0]
    assert step["if"] == "steps.mode.outputs.mode == 'full'"
    steps = jobs[job]["steps"]
    names = [s.get("name") for s in steps]
    assert names.count(mode_name) == 1, "the mode step must sit in the same job, once"
    lo, hi = names.index(mode_name), names.index(name)
    assert steps[lo].get("id") == "mode" and lo < hi
    for between in steps[lo + 1:hi]:
        assert between.get("continue-on-error") is True, between.get("name")
