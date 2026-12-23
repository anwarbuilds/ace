# Testing ACE

Use Python 3.12 and Node.js 22. Install `backend/requirements.txt` and run `npm ci` in `web/`. See the [README](../../README.md#local-setup) for isolated demo setup and the [CI workflow](../../.github/workflows/ci.yml) for the full hosted sequence.

## Fast checks

From the repository root:

```bash
.venv/bin/python -m pytest backend/tests -q --ignore=backend/tests/browser
node extension/test-rules.js
node extension/test-memory.js
node --check extension/content.js
python3 scripts/no_user_facing_dashes.py
cd web
npm run test:extension-dom
npm run test:company-logos
npm run test:inbox
node --test tests/analytics-calculations.test.mjs
npx next typegen
npm run typecheck
npm run lint -- src tests
npm run build
```

Choose focused backend files during implementation. A fresh checkout needs `next typegen` before TypeScript can resolve generated route types. A passing local test does not establish production behavior.

## Browser suites

Use only a newly seeded fictional database. These suites mutate marks and other records. Never set their URLs or database configuration to production or the retained legacy database.

The main workflow installs Python dependencies plus `websocket-client`, starts the fictional API on port 8000, then runs:

```bash
ACE_BROWSER_TEST_URL=http://127.0.0.1:8000 \
  .venv/bin/python -m pytest backend/tests/browser -q -rs
```

These Python tests exercise extension mechanics on fictional pages. They are retained after local legacy retirement. They are not an instruction to restart the old UI or legacy stack.

For the Next.js suites, install Playwright's browser dependencies on suitable hardware, build the website, and start it with `API_ORIGIN=http://127.0.0.1:8000` on port 3000. The default [Playwright configuration](../../web/playwright.config.ts) uses that website. The focused Inbox/Analytics specs require `backend.scripts.seed_analytics_demo`, which uses `/tmp/ace-analytics-fictional.db`. Other app specs use `backend.scripts.seed_demo`. Follow CI's fixture transitions rather than mixing the two databases.

```bash
cd web
npx playwright install --with-deps chromium
npx playwright test tests/e2e/inbox-review.spec.ts tests/e2e/analytics-redesign.spec.ts
```

The dedicated [Inbox workflow](../../.github/workflows/inbox-intelligence-review.yml) retains focused hosted verification. Existing assertions and failure visibility must remain intact. Do not skip tests or weaken expectations to conceal baseline failures.

## On the owner's Mac (since 2026-12-23)

The old laptop's limits on Chrome and CPU no longer apply; the browser suites have not been tried on the Mac, so hosted CI remains their proof. Ports 3000, 5000 and 5432 belong to another project: use 8100 for the API and 3100 for the website, and set `DATABASE_URL='postgresql+psycopg://ace:ace@127.0.0.1:9/ace_test_placeholder'` for the backend tests. On macOS 14 cases in `test_scheduler_runtime.py` fail because `time.CLOCK_BOOTTIME` exists only on Linux; they pass in CI. Local results, hosted browser results and production checks are separate evidence.

## CI interpretation

Read the current run's jobs and failed test names. Since requirements chat 1 (2026-11-05) the full browser sequence is expected to pass, so any failure is a new failure, not a baseline: each browser step stops the next, so one failure hides everything after it. Before changing a failing test, check it against the newest owner decision (`git log -S` on the assertion and the code). A test that fell behind a decision is updated and listed for the owner; a test is never skipped or weakened to get green. Green arithmetic, source hashes and health checks do not certify semantic email accuracy, complete source/mailbox observation or signed-in production visuals.

To try browser specs quickly, push the commit with a temporary workflow to a throwaway `ci-quick-tmp` branch, and delete the branch afterwards.
