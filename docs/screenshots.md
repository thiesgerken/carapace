# Screenshots

UI PRs show the pages they change: before and after, light and dark, plus phone width when the layout changes. carapace is public, so screenshots only ever show demo data. Never point the capture at a real data dir.

`scripts/seed_demo.py` fills a throwaway data dir with a demo user and ready-made sessions, written directly as events. Nothing calls an LLM, the session IDs and contents are fixed, and the timestamps are relative to the seeding time, so the same steps give the same pictures. To show live state, configure a model and start a real turn on top.

| Session ID | Title | Shows |
| --- | --- | --- |
| `demo-sandbox-tour` | Getting To Know The Sandbox | thinking, a titled `exec` with a domain access, sandbox panel |
| `demo-pancake-recipe` | Classic Fluffy Pancake Recipe | `read_skill` waiting for a build and a profile sync, ungated `exec` calls whose domain access the sentinel reviews and whose credential the user releases, the debug view (`&view=debug`) with the turn's timeline and a request timeline per role |
| `demo-recipe-skill` | Creating A Recipe Skill | file read and write, a read of an image, a git push whose `exec` has a stderr section, an `exec` without output, code blocks |
| `demo-blocked-post` | HTTP POST Blocked In Ask Mode | ask mode, a domain the sentinel denied, and the failed `exec` with its stderr, duration and exit code |
| `demo-internal-host` | Checking The Document Server | a domain the proxy refused as an internal destination, with the reason |
| `demo-change-request` | Fixing The Pancake Ingredients | a push the sentinel denied for bundling an extra change (its `exec` with stdout, stderr and exit 1), then the narrowed push, allowed with a comment for the agent |
| `demo-pending-approval` | Cleaning Up NAS Backups | a pending escalation of an up-front request (a credential and a domain) |
| `demo-daily-digest` | Morning Digest | the persistent session of the seeded `daily-digest` automation: the user's own turn, then a run with its trigger header |
| `demo-budget-stop` | Triage Open Issues | a budget stop with the error box |
| `demo-unexpected-error` | LED Controller Pinout | a turn that stopped on an unexpected error: the failed call and the error box with its traceback; unread, so its row shows the failure marker |
| `demo-autonomy-limit` | Checking Outdated Dependencies | an autonomy-limit approval card |
| `demo-sales-dashboard` | Q3 Sales Dashboard | artifact references: a first reference, an artifact update, and a deleted artifact; its commits are in the demo user's knowledge repo |
| `demo-mail-triage-1` … `-8` | Invoice Needs Approval, Newsletters Filed | runs of the seeded `mail-triage` automation (`start_in_background`, its prompt in markdown), each title with an emoji of its own but the failed one's: the newest brought forward by its agent with a reason (the sidebar's reason line, its turn's `send_file` and `move_session` rows, the move's event line), seven in the background over the last three days, so a revealed group shows "more"; `-3` failed and is unread, so it shows the failure marker |
| `demo-weekly-review` | Weekly Review | the persistent session of the seeded `weekly-review` automation: three answered runs and this week's, still running (a server restart fails it) |
| `demo-price-watch-1` … `-3`, `demo-backup-check-1` | Price Watch, Road Bike At 1,349 €, Backup Finished | background runs of `price-watch` (the newest failed) and of the paused `backup-check` |
| `demo-phone-plans`, `demo-repotting` | Comparing Phone Plans, Repotting The Monstera | background chats without owner |
| `demo-subscription` | Refactoring Date Parsing | a Codex (subscription) agent with a paid sentinel, actual and equivalent cost limits, an `exec` note about a killed leftover process |

A session opens at `/?session=<ID>`. The six seeded automations cover every card state on the Automations page: `daily-digest` with a run waiting queued, `mail-triage` ok, `weekly-review` running, `price-watch` failed, `backup-check` paused and `paper-inbox` never ran. Every run gets a run record and one priced agent request, so the history and the cards show costs.

The demo user also has memory data for the Memory pages and the home page: `memory_low` runs on the subscription model, today's budget window holds a session extraction on Sonnet (`demo-pancake-recipe`) and one on Codex (`demo-subscription`), and `demo-recipe-skill` has a pending extraction task for the run dialog. Today's spend sits close to the memory budget's day limits, so the home page shows the budget notice.

1. Bring up a [dev stack with demo data](development.md#a-worktree-with-demo-data), in a fresh worktree so its `./data` has no sessions yet. Order matters: server startup closes approval requests left open by a previous process, and two demo sessions show open ones, so seed (`process-compose process start demo`) once the server is up. The seed refuses a database outside the data dir and a data dir that already has sessions.

2. Log in as `demo` with password `carapace-demo` at the stack's frontend if you want to look around.

3. Capture with headless Chrome. `scripts/screenshot.mjs` logs in as the demo user over the DevTools protocol (Node built-ins only), since the session cookie is HTTP-only. Per page it writes `NAME-light.png` and `NAME-dark.png` at 1280×800 with device scale factor 2, or `NAME-phone-light.png` and `NAME-phone-dark.png` at 390×844 with `--phone`. It prints the files; without `--out` they land in a fresh temp directory, so they can't end up in a commit. Light and dark come from `--blink-settings=preferredColorScheme=1` and `=0`. The UI is English and the time zone UTC. Each page gets the load event plus `--settle` milliseconds (default 3000) to render. Set `CHROME` to the Chrome binary outside macOS.

   ```sh
   node scripts/screenshot.mjs --base http://127.0.0.1:7510 --out /tmp/shots 'budget=/?session=demo-budget-stop'
   node scripts/screenshot.mjs --base http://127.0.0.1:7510 --out /tmp/shots --phone 'budget=/?session=demo-budget-stop'
   ```

   For "before" pictures, run the base branch's frontend (e.g. from a worktree on `origin/main`) against the same server, e.g. `CARAPACE_BACKEND_URL=http://127.0.0.1:7511 npm run dev -- --port 7519` in its `frontend/`, and capture from there into another directory.

4. Attach the pictures to the PR instead of committing them. gh 2.99 or newer uploads images natively and rewrites `![alt](./file.png)` references in the body:

   ```sh
   cd /tmp/shots
   gh pr edit 123 -R thiesgerken/carapace --body-file body.md --attach ./budget-light.png --attach ./budget-dark.png
   ```

The README screenshots in `docs/assets/screenshots/` are not regenerated automatically, and most of them can't come from `screenshot.mjs`: the chat opens scrolled to the bottom, and some shots need scrolling or expanded tool details, which the script doesn't do. To retake them, run steps 1 and 2, commit the four sessions' archives (**Knowledge** in the Environment tab) and start the sandboxes of `demo-sandbox-tour`, `demo-recipe-skill` and `demo-pancake-recipe`, so the inspector shows live state. Then log in as `demo` in a 1600×900 browser window with the inspector open, and take each one in light and in dark mode with the same page state, so the README's `<picture>` can show the variant of the reader's theme. DevTools' `prefers-color-scheme` emulation (Rendering panel) switches the theme without a reload, so expanded details and the scroll position stay. The light file keeps the name below; the dark one gets a `-dark` suffix (`sandbox_info-dark.png`). Wait until the inspector's resource charts span their whole window (10 minutes after the sandboxes start):

| README file | Page | Inspector tab | Position |
| --- | --- | --- | --- |
| `sandbox_info.png` | `demo-sandbox-tour` | Environment | top of the chat, tool group and `exec` expanded |
| `pancake_web.png` | `demo-pancake-recipe` | Session | user message on top, `web_search` and its credential access expanded |
| `pancake_skill.png` | `demo-recipe-skill` | Environment | the `git push` `exec` and its push decision expanded |
| `pancake_git.png` | `demo-recipe-skill` | Environment | the last turn: git log and workspace tree |
| `pancake_tree.png` | `/knowledge` | | the repo root |
| `skill_updates.png` | `/skills` | | after **Check for updates**; a bundled skill reports an update once its directory changed on Carapace's `main` since the seeded lock |
| `post_readonly.png` | `demo-blocked-post` | Session | tool group, `exec` and the denied domain expanded |

Clean up with `process-compose down`, then remove the stack's [Docker resources](development.md#instance-and-docker-resources) and the worktree.
