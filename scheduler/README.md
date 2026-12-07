# Refresh dispatcher

A Cloudflare Worker that starts the data refresh workflows on time through GitHub's
`workflow_dispatch` API, because GitHub's own schedule events arrive hours late or not
at all. Timetable and rules: `src/plan.mjs`. The owner deploys it and holds its token;
setup, checks and rollback are in `docs/RUNBOOK.md` section 10.

Tests: `node --test scheduler/test/*.test.mjs` (also run by `tests/test_refresh_dispatcher.py`).
