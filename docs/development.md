# Development

The committed Nix flake and lockfile own builds, checks, and runtime images. Python dependencies come from `uv.lock` through uv2nix, preferring wheels on Python 3.14. Frontend dependencies come from `frontend/package-lock.json` through `importNpmLock`, which fetches each package by the integrity hash in the lockfile; npm ships with the pinned Node.js. The sandbox image is a Nix image without an FHS layout; see [sandbox image](sandbox.md#sandbox-image) for how foreign binaries still run in it.

The local Python package source includes only `pyproject.toml`, `README.md`, and `src/`. Python check inputs are scoped separately, so changes under `docs/` or `frontend/`, and changelog updates, do not invalidate Python builds and checks.

The server image and Python checks use a Python 3.14 override with `stripConfig`, `stripIdlelib`, and `stripTests` enabled. This removes the static interpreter archive and development-only standard-library files without changing the wheel ABI. The customized interpreter builds from source on a cold store; release and same-repository PR CI cache Linux x64 builds in Cachix. The native developer shell keeps the cached `pkgs.python314` interpreter and uv manages its separate `.venv`.

## Prerequisites

- **Nix** with flakes enabled, e.g. [Determinate Nix](https://docs.determinate.systems/). The dev shell brings everything else.
- **Docker** for sandboxes, the skill builder and the relay: Docker Engine on Linux, Docker Desktop on macOS.
- **Apple Silicon**: Determinate's Native Linux Builder, because the [dev stack](#dev-stack) builds Linux sandbox and builder images (see [native Linux images](#native-linux-images-on-apple-silicon)).
- Optional: [direnv](https://direnv.net/) with [nix-direnv](https://github.com/nix-community/nix-direnv), to enter the dev shell automatically.

## Native developer shell

```sh
nix develop
uv sync --dev
```

The shell provides Python 3.14, uv, Node.js 24 (with npm), Git, Helm, Skopeo, jq, process-compose, Redis and socat. uv manages `.venv`; `UV_PYTHON` selects the Nix interpreter and `UV_PYTHON_DOWNLOADS=never` prevents another interpreter download. With direnv and nix-direnv, run `direnv allow` once in each checkout or worktree to load `.envrc` automatically.

## Documentation site

Edit `README.md` for the landing page and `docs/*.md` for the guides. Start each guide with a single `# Title` and add its slug to the sidebar in `site/astro.config.mjs`. Use relative Markdown links as on GitHub. The site turns links to other guides into page URLs and links to other repository files and directories into GitHub links.

Build and check the [published site](https://thiesgerken.github.io/carapace/) locally with `nix build .#docs`. The build checks repository targets, local links, fragments and images. For live preview in the dev shell:

```sh
cd site
npm ci
npm run dev
```

Open the `/carapace/` URL printed by Astro. `watchexec` watches the original README and docs. The generated content in `site/src/content/docs/` and `site/public/docs/` is disposable. Search needs the production build. The [Pages workflow](../.github/workflows/pages.yml) publishes pushes to `main` independently of releases.

## Dev stack

[`process-compose.yaml`](../process-compose.yaml) runs a complete stack from the checkout. The server (`uv run carapace-server`) and the frontend (`npm run dev`) run live from the source and Redis runs natively. Only what needs Docker runs in containers: the sandboxes, the [skill builder](builder.md) and a small relay. Several stacks run side by side on one Docker daemon, one per checkout or worktree, next to a Compose deployment, and none touches another's sandboxes, networks or ports.

```sh
nix develop                 # or direnv
process-compose up          # with its TUI; or `up --detached`, then `process-compose attach`
process-compose down
```

Run it in the dev shell: the shell hook exports the stack's ports and Docker names (`CARAPACE_DEV_*`). `.env` needs `CARAPACE_TOKEN` (the password of the bootstrapped `admin`) and `CARAPACE_BUILDER_TOKEN`, plus model keys for real turns (see `.env.example`); process-compose passes it to every process. The first start builds `sandbox-image-lite` and `builder-image` for Linux (on a Mac through the [native Linux builder](#native-linux-images-on-apple-silicon)), loads them into Docker and tags them with their store path's hash, so worktrees with different sandbox or builder code use different images. Later starts load nothing unless an image changed. The `result-dev-*` links keep the images from being garbage-collected.

The server keeps its data in `./data` (SQLite). It doesn't reload code: restart the `server` process (in the TUI, or `process-compose process restart server`) after a change. The frontend reloads on its own.

### Stack numbers and ports

Each stack gets 10 ports from 7500 on, starting at `7500 + 10·N`, where `N` is `CARAPACE_DEV_STACK` from the checkout's `.env`: 0 (the default) for the main checkout, 1 to 9 for worktrees, set by hand. The shell hook reads only that key from `.env`, never the whole file. With direnv, `.envrc` reloads the shell when `.env` changes; without it, leave and reenter `nix develop`.

| Port | Service | Stack 0 |
| --- | --- | --- |
| +0 | frontend (Next dev) | 7500 |
| +1 | server API | 7501 |
| +2 | server sandbox API | 7502 |
| +3 | server internal API | 7503 |
| +4 | session proxy | 7504 |
| +5 | Redis | 7505 |
| +6 | builder API | 7506 |
| +7 | builder cache | 7507 |
| +8 | process-compose API (`PC_PORT_NUM`, so `attach` and `down` find their stack) | 7508 |
| +9 | spare | |

Open the frontend at `http://127.0.0.1:<base>`. Scripts reach the server port directly, `http://127.0.0.1:7501` for stack 0 ([scripting](auth.md#scripting-with-the-http-api)).

### Instance and Docker resources

The stack's [sandbox instance](sandbox.md#instances) is `dev-<checkout directory name>`, e.g. `dev-carapace` or `dev-wt-carapace-foo`. Its Docker resources carry the instance in their names: the sandbox network `carapace-sandbox-<instance>`, the relay `carapace-relay-<instance>`, the builder `carapace-builder-<instance>` and the builder's store volume `carapace-builder-nix-<instance>`. Sandbox containers keep their names (`carapace-sandbox-<id>`) and carry the instance as a label, so the stack's orphan cleanup never sees the sandboxes of another stack or of a Compose deployment.

Stopping the stack stops and removes the builder and relay containers. The network and the builder volume stay for the next start. To remove a stack for good, also run `docker network rm carapace-sandbox-<instance>` and `docker volume rm carapace-builder-nix-<instance>`, and delete its `./data`.

### How sandboxes reach the server

Sandboxes sit on an internal network, so they reach nothing but its containers. The relay (`alpine/socat`) is one of them. It listens on the stack's proxy and sandbox API ports, and the server gives sandboxes the relay's name as its address (`CARAPACE_SANDBOX_SERVER_HOST`, see [server address](sandbox.md#server-address)). The server itself listens on loopback only. How the relay gets there depends on the platform:

- **Linux**: two host-side `socat` processes (`relay-socket-proxy`, `relay-socket-sandbox`) expose the two loopback ports as unix sockets in `./data/relay`, which the relay mounts. The relay stays on the internal network only, and no traffic goes from Docker to the host's network stack, so host firewalls (such as NixOS's, which drops docker0 to host) need no rule.
- **macOS**: Docker Desktop can't connect to sockets in bind mounts, but it forwards `host.docker.internal` to the Mac's loopback. The relay forwards there, and is also on Docker's default bridge, because the internal network has no route out of Docker, not even to the host. The two socket processes exit right away.

Each sandbox's [egress self-test](security.md#sandbox-egress-self-test) sends a request through the relay that only the server's proxy answers, so a relay that can't reach the server blocks sandbox startup instead of passing. Real turns use the same path: the knowledge clone, domains through the proxy and git pushes.

The builder stays a container on purpose: skill flakes are agent-authored, `nix eval` runs unsandboxed, harmonia serves the whole store, and Darwin's build sandbox is weak. Its ports are published on loopback, see [builder.md](builder.md#dev-stack).

### A worktree with demo data

```sh
git worktree add ../wt-carapace-foo -b foo origin/main
cd ../wt-carapace-foo
printf 'CARAPACE_DEV_STACK=1\nCARAPACE_TOKEN=%s\nCARAPACE_BUILDER_TOKEN=%s\n' "$(openssl rand -hex 12)" "$(openssl rand -hex 20)" > .env
nix develop                         # or direnv allow
process-compose up --detached
process-compose process start demo  # once the server is up
```

Then open `http://127.0.0.1:7510` and log in as `demo` with password `carapace-demo`. The `demo` process runs [`scripts/seed_demo.py`](#screenshots) against the stack's `./data`. It never starts on its own, and the seed refuses a data dir that already has sessions. The shell hook doesn't write `.env` for you.

### Testing images locally

The dev stack runs the server and frontend from source. To try locally built images of all services, run them in Compose under the names it expects: copy the image archives into Docker as `ghcr.io/thiesgerken/<name>:<tag>` and start Compose with `CARAPACE_IMAGE_TAG=<tag>`. `skopeo copy` loads an archive straight under that name, whereas `docker load` would move the shared `:local` tags that other setups may use. Compose uses an image that is present locally instead of pulling it. That is the Compose deployment of that checkout, on its `./data`.

```sh
copy() { skopeo --insecure-policy copy "docker-archive:result-$1-image" "docker-daemon:ghcr.io/thiesgerken/$2:dev"; }
copy server carapace
copy frontend carapace-frontend
copy bitwarden carapace-bitwarden-cli
copy sandbox carapace-sandbox
copy builder carapace-builder
CARAPACE_IMAGE_TAG=dev docker compose up -d
```

## Screenshots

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

1. Bring up a [dev stack with demo data](#a-worktree-with-demo-data), in a fresh worktree so its `./data` has no sessions yet. Order matters: server startup closes approval requests left open by a previous process, and two demo sessions show open ones, so seed (`process-compose process start demo`) once the server is up. The seed refuses a database outside the data dir and a data dir that already has sessions.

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

Clean up with `process-compose down`, then remove the stack's [Docker resources](#instance-and-docker-resources) and the worktree.

## Native Linux images on Apple Silicon

Install [Determinate Nix](https://docs.determinate.systems/) and authorize its Native Linux Builder with a free FlakeHub account:

```sh
determinate-nixd auth login
determinate-nixd status
nix build .#packages.aarch64-linux.server-image --out-link result-server-image
nix build .#packages.aarch64-linux.frontend-image --out-link result-frontend-image
nix build .#packages.aarch64-linux.bitwarden-image --out-link result-bitwarden-image
nix build .#packages.aarch64-linux.sandbox-image-lite --out-link result-sandbox-image
nix build .#packages.aarch64-linux.builder-image --out-link result-builder-image
```

Run them in Compose as described in [testing images locally](#testing-images-locally). These are native ARM Linux builds, not x86 emulation. Only x86_64 Linux images are published. Non-Nix x64 users pull release images as described in the [quickstart](quickstart.md).

On Linux x64, use `packages.x86_64-linux.` in the Nix output paths and the full `sandbox-image`.

`sandbox-image` cannot be built on the Native Linux Builder: it fails with "Too many open files in system" once a single build opens about 100k files, and the nixpkgs source that the image ships has 90k. Build `sandbox-image-lite` there instead (the commands above do); CI or a real Linux builder builds the full image. The lite image is the same except for that source, so its first `nix run nixpkgs#…` fetches nixpkgs (from `cache.nixos.org`, a few seconds) where the full image needs no network. Building on a Mac also reads macOS's case-insensitive store, so in local images names that differ only in case carry a `~nix~case~hack~1` suffix (terminfo entries, for example). Published x64 images are built on Linux and are not affected.

The server, frontend, and Bitwarden images use UID/GID 999, a read-only root, dropped capabilities, and writable `/tmp`. The server data directory and Bitwarden state need persistent writable mounts. The frontend listens on 8080; Compose's proxy and the chart keep their public ports unchanged.

The Bitwarden runtime keeps the upstream bundle and the transitive package closure of its literal `require()` calls, preserving nested `node_modules` resolution and required peers. Its install check loads every discovered external from the installed bundle's directory. The wrapper and auxiliary script shebangs use the slim Node.js interpreter matching `bitwarden-cli.nodejs`, keeping the npm-enabled toolchain out of the runtime closure. The sidecar entrypoint is unchanged.

## Checks and runtime smoke

On Linux:

```sh
nix flake check
```

`checks.<system>` includes `pytest`, `pyrefly`, `ruff`, `frontend-lint`, `frontend-test`, `frontend-build`, `docs`, `helm`, and the skill checks: `skill-wrapper-contract`, the examples (`skill-example-*`, `skill-examples-run`) and the bundled skills (`skill-bundled-*`, `skill-bundled-run`). For the commands below, `<system>` is `x86_64-linux` or `aarch64-linux`.

SHA-256-pinned `cl100k_base` and `o200k_base` BPE files populate a shared tiktoken cache used by checks and the server image, so tokenization needs no first-use network download on a fresh pod.

Checks set `SSL_CERT_FILE` to the pinned CA bundle because HTTP clients initialize TLS even when tests do not make network requests.

```sh
nix build .#checks.<system>.pytest
nix build .#ciBuilds.<system>.server-image
```

On Apple Silicon, `nix flake check --system aarch64-linux` runs the Linux checks through the builder. A plain `nix flake check` also evaluates the native macOS development/tooling outputs.

`ciBuilds.<host-system>` contains every mandatory check, runtime package/image, the Helm chart archive, and the CI tool profile; `ciBuilds.x86_64-linux` also holds the Presswerk CLI the release jobs run. To realize them with the locked runner:

```sh
nix build --inputs-from . nixpkgs#nix-fast-build --out-link result-build-tool
# Linux x64:
result-build-tool/bin/nix-fast-build --no-nom --flake .#ciBuilds.x86_64-linux --systems x86_64-linux --out-link result-ci
# Apple Silicon:
result-build-tool/bin/nix-fast-build --no-nom --flake .#ciBuilds.aarch64-darwin --systems "aarch64-darwin aarch64-linux" --out-link result-ci
```

Load the five runtime images and run:

```sh
python3 scripts/smoke-images.py
# with sandbox-image-lite (Apple Silicon): the offline nixpkgs check cannot pass there
CARAPACE_SMOKE_SANDBOX_LITE=1 python3 scripts/smoke-images.py
```

The smoke uses disposable volumes and dynamic ports. It checks authenticated server readiness with Postgres and Redis, starts a session sandbox on the internal network to exercise its egress self-test (the data volume's mountpoint serves as `CARAPACE_HOST_DATA_DIR`, so sandbox workspaces bind like in `docker-compose.yml`), rejects a real knowledge-repo push through the sentinel for a missing session, verifies effective UID 999 and read-only roots, and checks the frontend's CSP header. Bitwarden runs without a network under the runtime restrictions: status, password generation, server configuration round-trip, and the explicit unauthenticated `bw serve` rejection. No LLM credentials or vault account are needed. In the sandbox image, without capabilities as on Kubernetes, it checks `cgate`, that the `mcp` bridge loads its SDK, the tools of the sandbox's egress probe (bash `/dev/tcp`, `timeout`, `head`, `getent`), that `python3` is python-build-standalone managed by uv, `uv sync` of numpy, `npm ci` of sharp, a downloaded glibc binary through nix-ld, and `nix run nixpkgs#hello` with nixpkgs resolved offline (not for the lite image, see below). The builder runs with the Compose security options, must pass its sandbox probe, builds a skill flake without inputs, answers a second request from the stored result, runs its API as UID 999 and harmonia as UID 998, and serves the built path from its binary cache with the builder's signature. The sandbox checks need internet access. Real vault login, unlock, sync, and an authenticated Bitwarden API listener remain outside this smoke.

Focused host checks remain available:

```sh
uv run pyrefly check
uv run pytest -n auto
uvx ruff check src/
npm --prefix frontend run lint
npm --prefix frontend test
helm lint charts/carapace --set postgres.image.tag=19-alpine
```

`prek run` remains separate because its hooks fetch from the network.

## Dependency refresh

Renovate updates `flake.lock`, uv, frontend dependencies, and image digests. Frontend updates need no Nix follow-up: the Nix build reads `frontend/package-lock.json` directly, so there is no separate dependency hash to refresh.

npm blocks dependency install scripts unless `allowScripts` in `frontend/package.json` lists the package. When an update introduces a new install script, `npm install` names it; review it, then record the decision with `npm install-scripts approve --no-allow-scripts-pin <pkg>` or `npm install-scripts deny <pkg>`.

`engines.npm` keeps Renovate on npm 11, the major that ships with `nodejs_24` in the dev shell and the Nix build. Renovate otherwise installs the latest npm, and npm 12 refuses to resolve this lockfile (`EALLOWREMOTE`). Raise the range together with the Node.js major in `nix/tools.nix`; a Renovate rule keeps it from moving on its own.

The `overrides` entry in `frontend/package.json` lets the ESLint plugins bundled by `eslint-config-next` use the project's ESLint 10 although their peer ranges still end at 9. Without it, npm treats the conflict as unresolved and `npm ci` tries to reach the registry, which fails in the Nix sandbox. Drop it once those plugins declare ESLint 10 support.

Frontend fonts are licensed variable WOFF2 inputs committed in `frontend/src/fonts/`, with notices in `frontend/public/fonts/`. Twemoji's pinned archive is fetched by Nix; `postFetch` retains only `v/17.0.2/svg` in the store. The build prepopulates the existing emoji script cache, so the script needs no network access. If its pinned Twemoji revision/version changes, update `nix/frontend.nix` and refresh `nix/twemoji-hash` with the fixed-output mismatch reported by Nix.

The only Python source-build override supplies setuptools to `http-ece`, whose release has no wheel. Keep overrides tied to observed build failures.

### Bundled skill pins

The bundled skills with commands (`src/carapace/assets/skills/*/flake.nix`) pin a Carapace commit for their helpers. So does `src/carapace/assets/skills/flake.lock`, the lock of the `skills/flake.nix` a new knowledge repo gets; through it, every skill it lists follows that one commit. That lock also pins the bundled skills the seeded flake takes from Carapace (`?dir=src/carapace/assets/skills/<name>`), so a new repo starts with them as of that commit. When a release changed the helpers (`nix/skills`) or one of those skills, point them all at that release commit in a regular commit, which then ships with the next release:

```sh
rev=$(git rev-parse vX.Y.Z^{commit})
for flake in src/carapace/assets/skills/flake.nix src/carapace/assets/skills/*/flake.nix; do
  nix flake lock "path:$(dirname "$flake")" --override-input carapace "github:thiesgerken/carapace/$rev?dir=nix/skills"
done
# The bundled skills the seeded skills/flake.nix takes from carapace, by attribute and directory.
awk '/^    [a-z-]+ = \{$/ { attr = $1 } match($0, /dir=src\/carapace\/assets\/skills\/[a-z-]+/) { print attr, substr($0, RSTART + 31, RLENGTH - 31) }' \
  src/carapace/assets/skills/flake.nix | while read -r attr dir; do
  nix flake lock path:src/carapace/assets/skills --override-input "$attr" "github:thiesgerken/carapace/$rev?dir=src/carapace/assets/skills/$dir"
done
```

A release commit cannot pin itself, so this cannot be part of the release commit, and releases happen on every push to `main`, so bumping after each one would only churn. CI builds every bundled skill against its pin and against the current helpers, and every skill the seeded `skills/flake.nix` lists through its lock, so a pin that falls behind still has to build.

## CI and publishing

[CI](../.github/workflows/ci.yml) calls [Nix verification](../.github/workflows/nix-verify.yml). Workflows read the public [`thiesgerken` Cachix cache](https://thiesgerken.cachix.org) and skip outputs already in it. Release runs and same-repository PRs push to it; fork PRs get no secrets and only read it. A same-repository PR could poison the cache, but whoever can push a branch can push `main` today too (one collaborator, no review requirement on `main`), so this grants nothing new. Revisit it once someone else gets push access or `main` requires reviews. The flake offers the cache to local builds through `nixConfig` (accept it when Nix asks; it takes effect for trusted users). It holds only x86_64-linux outputs. PR verification has read-only repository access, smoke-tests loaded images, and uploads the verified x64 image archives and chart data.

Failed Nix builds retain expanded log tails in CI. Locally, `nix log .#checks.<system>.<name>` shows the stored build log for a failing check.

[PR publication](../.github/workflows/publish-pr.yml) runs the trusted workflow from `main` after successful CI. It checks that the tested SHA still belongs to an open same-repository PR against `main`, then publishes those archives with Skopeo. It does not check out or execute PR code with registry write access. Chart previews use `<base>-pr.<number>` and `<base>-pr.<number>.g<sha>`.

Releases are made by [Presswerk](https://presswerk.dev/) on every push to `main` that brings a release-worthy commit since the last release. The release is declared in the flake's `presswerk.default` output: the version files, the Gitmoji analyzer, the changelog, and the publishers (the five Nix images and the chart on GHCR, the GitHub Release). The CLI comes from the flake's pinned `presswerk` input.

The [release workflow](../.github/workflows/release.yml) runs on every push to `main`. Its prepare job makes a `🔖 Release vX.Y.Z` commit with the bumped version files and changelog and pushes it to `main`. The same run then verifies exactly that commit with Nix verification, which pushes the Nix images and the chart to Cachix. The publish job then runs `presswerk publish`, which fetches the images and the chart from Cachix and pushes the tag, the images, the chart and the GitHub Release. Presswerk checks every destination before writing anything, so a failed or cancelled release is safe to repeat: rerun the failed jobs, or dispatch the release commit as the candidate:

```sh
gh workflow run release.yml --ref main -f candidate=<full SHA of the release commit>
```

A repeated release publishes the same images, since they are matched by store path. Until that release is published, the next push run fails because a release is pending. To see what the next release would contain, run `nix run --inputs-from . presswerk -- plan` on an up-to-date `main` (with `GITHUB_TOKEN="$(gh auth token)"`, since it checks the previous GitHub Release). See Presswerk's [recovery guide](https://presswerk.dev/guide/recovery/) for anything else.

The checks (tests, type checks, linters, `helm`) see the version files with the placeholder version `0.0.0` ([`nix/version-stable.nix`](../nix/version-stable.nix)), so the release commit leaves their hashes alone: its verification substitutes the checks the merged PR's CI already pushed, or that an earlier release built, instead of rerunning them. That needs the PR head to be up to date with `main` when it merges; otherwise only the checks whose inputs the merge left unchanged are hits. Only what ships the version rebuilds: packages, images, the chart, and the frontend build. A new check that reads a version file takes its source from `toSource` there; the module fails evaluation when a version file no longer has the expected layout.

See the native builder's [known constraints](https://docs.determinate.systems/troubleshooting/native-linux-builder/) for shared-store filesystem and builder configuration issues.

The pytest check can abort with `SIGILL` inside the native Linux builder VM while loading cryptography's Rust extension. Run `uv run pytest` on the host instead; x86_64 CI runs the full Nix pytest check.

## Python module map

This map describes the Python modules under `src/carapace/`. It is meant as a navigation aid for contributors; runtime data under `data/` and generated cache folders are not part of this map.

### Top-level package

| Module         | Responsibility                                                                                |
| -------------- | --------------------------------------------------------------------------------------------- |
| `__init__.py`  | Package version helper (`get_version`).                                                       |
| `__main__.py`  | `python -m carapace` entry point; delegates to the server CLI entry point.                    |
| `api_keys.py`  | API keys: scopes, grants, and their database store.                                           |
| `artifact_shares.py` | Public share tokens for artifacts and their database store.                             |
| `artifacts.py` | Artifact lookup in a knowledge repo: slug validation, `index.html` resolution, and its title. |
| `auth.py`      | Database-backed users, password hashing, signed session cookies, and bootstrap admin handling. |
| `bootstrap.py` | First-run data and knowledge directory seeding, including bundled knowledge files and skills. |
| `cache.py`     | Redis cache for paginated session-list responses.                                             |
| `codex_auth.py` | Per-user ChatGPT subscription credentials, login flow, and `openai-codex` providers.         |
| `config.py`    | Config construction from env vars, knowledge path resolution, and workspace-file loading.     |
| `automations.py`      | Automation persistence in the database, cron scheduling and the next run, and automation-run prompt construction. |
| `automation_runs.py`  | The run history: one row per automation run from its trigger to its turn's end, and each run's share of the turn's cost. |
| `knowledge.py` | Per-user knowledge repo registry and `contained_target`, the guard for reads inside a repo.   |
| `llm.py`       | Pydantic AI model factory and model settings helpers.                                         |
| `platform_store.py` | Database store for platform settings and the model catalog.                              |
| `prompt_prefix.py` | System prompt prefix shared by the agent, compaction and memory tasks (see [persistent context](persistent-context.md#system-prompt-loading)). |
| `prompt_preview.py` | What every LLM role sends, split into sections with token counts.                        |
| `skills.py`    | The skill list from `skills/flake.lock`.                                                       |
| `skill_usage.py` | When each user last activated each skill, and its database store.                          |
| `spans.py`     | Timing spans of a running turn (`TurnTrace`, `span()`, `attach_sandbox_call`) and the span names clients match on. |
| `usage.py`     | Usage tracking, cost estimation, budget gauges, and LLM request activity records.             |
| `user_defaults.py` | A user's effective default models and budgets for new sessions, automations and memory.          |
| `usernames.py` | Username normalization.                                                                       |
| `ws_models.py` | WebSocket protocol models and client-message parser.                                          |

### Agent package

| Module              | Responsibility                                                                                                                         |
| ------------------- | -------------------------------------------------------------------------------------------------------------------------------------- |
| `agent/__init__.py` | Re-exports agent creation and turn runner APIs.                                                                                        |
| `agent/autonomy.py` | Autonomy limit: caps the tool calls the agent attempts since the last human interaction.                                               |
| `agent/deps.py`     | Pydantic AI dependency model injected into agent tools.                                                                                |
| `agent/history_compaction.py` | Compaction inside an agent run, so a long autonomous turn never outgrows the context window.                                 |
| `agent/loop.py`     | Channel-agnostic single-turn runner, streaming callbacks, and deferred tool approval retry loop.                                       |
| `agent/security_messages.py` | Hands the agent the security gate's system messages: sentinel comments on allowed pushes and exec reports.                    |
| `agent/tool_stream.py` | Streams tool calls to clients while the model is still writing them.                                                                |
| `agent/tools.py`    | Agent construction, system prompt assembly, and registered tools (`list_skills`, `read_skill`, `read`, `write`, `str_replace`, `exec`, `send_file`, `show_artifact`, `read_tool_output`). |

### Credentials package

| Module                     | Responsibility                                              |
| -------------------------- | ----------------------------------------------------------- |
| `credentials/__init__.py`  | Credential registry facade and builder exports.             |
| `credentials/bitwarden.py` | Bitwarden backend using a running `bw serve` API.           |
| `credentials/file.py`      | File-backed credential backend for local/dev secrets.       |
| `credentials/oauth.py`     | OAuth state in the vault: refreshes it, hands sandboxes only the access token. |
| `credentials/protocol.py`  | Backend protocols and shared credential backend types.      |
| `credentials/registry.py`  | Multi-backend credential registry and backend construction. |

### Database package

| Module                 | Responsibility                                                           |
| ---------------------- | ------------------------------------------------------------------------ |
| `database/__init__.py` | Re-exports the declarative base, engine factory and migration runner.    |
| `database/base.py`     | Declarative base and the JSON/UTC column types.                          |
| `database/engine.py`   | Database URL resolution (SQLite or Postgres), engine and session factory, Alembic migrations. |
| `database/models.py`   | ORM tables for users, sessions, automations and their runs, notifications, API keys, platform settings, and memory. |
| `database/cli.py`      | Command that upgrades the schema.                                        |
| `database/alembic/`    | Alembic migrations.                                                      |

### Git package

| Module            | Responsibility                                                           |
| ----------------- | ------------------------------------------------------------------------ |
| `git/__init__.py` | Git integration facade.                                                  |
| `git/flake_lock.py` | Plain-text summary of the inputs a push changes in a `flake.lock`, for the sentinel. |
| `git/http.py`     | Sandbox-facing Git Smart HTTP backend wrapper around `git http-backend`. |
| `git/pre_receive.py` | The pre-receive hook, run standalone by Git with only the standard library. |
| `git/store.py`    | Knowledge repo initialization, commit/push/pull, and hook management.    |

### Memory package

| Module                   | Responsibility                                                                                         |
| ------------------------ | ------------------------------------------------------------------------------------------------------ |
| `memory/__init__.py`     | Package marker only; no re-exports, which would create an import cycle.                                 |
| `memory/models.py`       | Extraction and digest schemas, provenance, task enums and records, API view models.                    |
| `memory/periods.py`      | Pure period math: ISO weeks in the user timezone, week-to-month by Thursday, period ends.              |
| `memory/input.py`        | Pure rendering of session events into the extraction input (clamping, seq labels, hash, token count). |
| `memory/digest_input.py` | Pure rendering of extractions or weekly digests into the digest input text.                           |
| `memory/coverage.py`     | Pure coverage of a digest (which source records it consumed) and the hash that marks it stale.        |
| `memory/prompts.py`      | Prompt templates and their computed `prompt_version`s.                                                 |
| `memory/prompt_block.py` | The memory block of the main agent's system prompt.                                                    |
| `memory/budget.py`       | Pure spend windows, budget gate and estimate math.                                                     |
| `memory/llm.py`          | Single-shot pydantic-ai calls for extractions and digests, with usage and cost.                       |
| `memory/handlers.py`     | `TaskHandler` protocol and one handler per task kind (extract, week, month, mirror).                  |
| `memory/outdated.py`     | What a fresh run would record per task kind, and why a stored record is outdated.                      |
| `memory/render.py`       | Pure rendering of current records into the `memory/` Markdown mirror.                                  |
| `memory/store.py`        | `MemoryStore`, the only module that queries the memory tables.                                         |
| `memory/spawner.py`      | Eligibility, staleness and settled rules: which tasks to spawn and which records to purge.            |
| `memory/worker.py`       | Queue loop: auto-mode promotion, budget gate, claim, dispatch, record results.                         |
| `memory/service.py`      | `MemoryService` facade used by the server.                                                              |

### Models package

| Module                  | Responsibility                                                         |
| ----------------------- | ---------------------------------------------------------------------- |
| `models/__init__.py`    | Package marker only.                                                   |
| `models/compaction.py`  | Compaction summary tree persisted alongside a session's history.       |
| `models/config.py`      | Runtime configuration models and secret resolution.                    |
| `models/credentials.py` | Credential metadata, declarations, and registry protocol models.       |
| `models/git.py`         | Git status and action result models for the UI.                        |
| `models/automations.py`        | Scheduled automation configuration models.                                    |
| `models/session.py`     | Session state, attributes, budgets, automation-run context, and audit models. |
| `models/skills.py`      | Skill catalog and carapace-specific skill metadata models.             |
| `models/tooling.py`     | Tool callback/result types and tool-argument normalization.            |
| `models/user.py`        | Per-user settings: credentials, git, default models, memory.          |

### Notifications package

| Module                      | Responsibility                                                    |
| --------------------------- | ----------------------------------------------------------------- |
| `notifications/__init__.py` | Package marker only.                                              |
| `notifications/models.py`   | Web push subscription, preference, delivery, and presence models. |
| `notifications/presence.py` | Short-lived active-client presence registry.                      |
| `notifications/router.py`   | Notification dispatch and clear-routing logic.                    |
| `notifications/sender.py`   | Web Push sender implementation.                                   |
| `notifications/store.py`    | Notification subscription persistence in the database.            |
| `notifications/vapid.py`    | VAPID key generation, loading, and public-key derivation.         |

### Sandbox package

| Module                         | Responsibility                                                                             |
| ------------------------------ | ------------------------------------------------------------------------------------------ |
| `sandbox/__init__.py`          | Sandbox package namespace.                                                                 |
| `sandbox/destinations.py`      | Which addresses the session proxy may connect a sandbox to (internal-destination block and allowlist). |
| `sandbox/egress_check.py`      | Each sandbox checks before use that it cannot reach the internet or resolve names except through its proxy. |
| `sandbox/container_scripts.py` | Python snippets executed inside sandboxes for setup and helper operations.                 |
| `sandbox/docker.py`            | Docker runtime implementation.                                                             |
| `sandbox/exec_flow.py`         | Exec orchestration: leftover killer, exec scope, opening and closing its tunnels.          |
| `sandbox/tunnels.py`           | `cgate --tunnel` tunnels: host:port parsing, loopback addresses, open and close scripts.   |
| `sandbox/exec_scope.py`        | `RunningExec`: what one running exec has been granted, and its id for exec-scoped reviews. |
| `sandbox/file_ops.py`          | Read/write/replace file operation helpers and size/window limits.                          |
| `sandbox/k8s_exec_v5.py`       | Pod exec with stdin over the `v5.channel.k8s.io` websocket subprotocol.                    |
| `sandbox/kubernetes.py`        | Kubernetes StatefulSet/PVC runtime implementation.                                         |
| `sandbox/hot.py`               | Hot sandboxes: their in-memory records, pre-session tokens and the per-user assignment.    |
| `sandbox/prefetch.py`          | Hot sandbox prefetch: recently used skills' closures, one at a time, within a budget.       |
| `sandbox/manager.py`           | High-level sandbox session manager used by tools and server routes.                        |
| `sandbox/overview.py`          | Every sandbox of the instance for the admin overview, with its newest stats sample.        |
| `sandbox/proxy.py`             | HTTP/HTTPS forward proxy that lets through only domains approved for the running exec.     |
| `sandbox/runtime.py`           | Abstract runtime protocol and shared sandbox runtime types.                                |
| `sandbox/session_lifecycle.py` | Container lifecycle state and ensure/cleanup/reload operations.                            |
| `sandbox/skill_profile.py`     | Keeps each sandbox's skill profile (the skill commands on `PATH`) at its activated skills. |
| `sandbox/snapshot.py`          | The persisted sandbox snapshot model.                                                      |
| `sandbox/state.py`             | Load/save of the sandbox snapshot on the session row, per-user counts, owner/title joins.  |

### Builder package

| Module                    | Responsibility                                                                         |
| ------------------------- | -------------------------------------------------------------------------------------- |
| `builder/app.py`          | The builder's HTTP API: a skill directory archive in, store paths and metadata out.    |
| `builder/cache.py`        | The builder's binary cache: its own store through harmonia, then the upstream caches.  |
| `builder/nix.py`          | The Nix commands the builder runs, each as an unprivileged subprocess.                 |
| `builder/store.py`        | Build results and GC roots on the builder's store volume, and garbage collection.      |
| `builder/models.py`       | Wire format between the server and the builder.                                        |
| `builder/client.py`       | The server's side of the builder API.                                                  |
| `builder/skill_builds.py` | Server side: which skills are built, building or failed (per build key), and their commands. |
| `builder/profile.py`      | What a skill profile should hold: activated skills minus colliding command names.      |
| `builder/skill_config.py` | `skills/config.json` as the skill pages edit it, one skill's entry at a time.      |
| `builder/skill_dir.py`    | A built skill's directory in the store: its `SKILL.md`, file list and single files.    |
| `builder/skill_updates.py` | Whether a skill has something newer than `skills/flake.lock` pins.                   |
| `builder/skills_head.py`  | `skills/` of a knowledge repo at HEAD, read from Git objects for builds and update checks. |

### Security package

| Module                       | Responsibility                                                                    |
| ---------------------------- | --------------------------------------------------------------------------------- |
| `security/__init__.py`       | Records tool calls; evaluates domains, credentials, up-front requests and pushes. |
| `security/context.py`        | Session security state, action log entries, approval records, and callback types. |
| `security/sentinel.py`       | LLM-powered sentinel agent and persistent shadow conversation handling.           |

### Server package

| Module                    | Responsibility                                                                                                                        |
| ------------------------- | ------------------------------------------------------------------------------------------------------------------------------------- |
| `server/__init__.py`      | FastAPI app facade, startup/shutdown lifecycle, shared state, router wiring, and `main()`.                                            |
| `server/admin_sandboxes.py` | Admin sandbox overview route (`/api/admin/sandboxes`).                                                                              |
| `server/api_keys.py`      | API key create, list, and revoke routes.                                                                                              |
| `server/artifact_rendering.py` | CSP sandbox headers for artifact pages.                                                                                          |
| `server/artifacts.py`     | Artifact pages, share controls, and the anonymous public artifact route.                                                              |
| `server/auth.py`          | Login/logout, cookie-session and API-key FastAPI dependencies, WebSocket auth, and admin user-management routes.                      |
| `server/codex_auth.py`    | ChatGPT subscription status, login, and disconnect routes.                                                                            |
| `server/history.py`       | Session history, LLM contexts and requests, turn list and turn timeline routes.                                                       |
| `server/automations.py`          | Automation CRUD and run routes.                                                                                                              |
| `server/internal_api.py`  | Loopback-only `internal_app`: the sentinel's review of a sandbox push, called by the pre-receive hook.                                |
| `server/knowledge.py`     | Knowledge repo browsing, skill builds, updates and config, and credentials list.                                                      |
| `server/knowledge_git.py` | Sandbox git (`/sessions/{id}/sandbox/git…`) and global knowledge git routes (`/git/*`).                                               |
| `server/home.py`          | Home page route (`/api/home`): notices from `MemoryService` and the engine's active sessions.                                         |
| `server/memory.py`        | Long-term memory routes (`/api/memory`): status, tasks, sessions, periods, facts; delegates to `MemoryService`.                       |
| `server/meta.py`          | Server version, enabled models, and the VAPID public key.                                                                             |
| `server/notifications.py` | Notification subscription, test, and presence routes.                                                                                 |
| `server/platform_settings.py` | Admin platform settings routes (model catalog, defaults, provider keys).                                                          |
| `server/prompts.py`       | Prompt preview route (`/api/prompts/preview`).                                                                                        |
| `server/runtime.py`       | Per-user knowledge Git runtime.                                                                                                       |
| `server/sandbox_api.py`   | `sandbox_app`, the API sandboxes call: knowledge repo git, credentials, `cgate` requests, OAuth access tokens.                         |
| `server/session_events.py` | Live session list: a WebSocket (`/api/sessions/events`) that sends each status change of a session, and each change of an automation run (`automation_run`), to its owner. |
| `server/session_sandbox.py` | Sandbox usage, start, stop, wipe, upload and sent-file download routes.                                                             |
| `server/session_actions.py` | REST actions on a session: send, cancel, answer approvals, retry, reset, title generation, compaction.                              |
| `server/sessions.py`      | Session CRUD, search, fork, knowledge commit, usage, and artifacts.                                                                   |
| `server/skill_catalogs.py` | Skill catalogs: reading other skills flakes for the Discover tab, adding and removing entries of `skills/catalogs.json`. |
| `server/state.py`         | Helper for extracted route modules to access the mutable `carapace.server` facade.                                                    |
| `server/user_settings.py` | User settings routes (credential backends, git, default models).                                                                      |
| `server/websocket.py`     | Chat WebSocket route and `WebSocketSubscriber`.                                                                                       |

### Session package

| Module                       | Responsibility                                                                                                                   |
| ---------------------------- | -------------------------------------------------------------------------------------------------------------------------------- |
| `session/__init__.py`        | Session package facade.                                                                                                          |
| `session/approvals.py`       | Security approval callbacks, escalations, and tool-call event recording.                                                         |
| `session/archive.py`         | Session-to-knowledge archive/commit/delete service.                                                                              |
| `session/attachments.py`     | The hidden preamble that tells the agent about user-uploaded files.                                                              |
| `session/compaction.py`      | Pure compaction strategies over the model history.                                                                               |
| `session/compaction_engine.py` | Engine mixin that compacts a session's history, on request (`POST …/compaction`) or automatically inside a run.                                   |
| `session/compaction_summarizer.py` | LLM summaries for compaction (folded turns, large tool outputs).                                                           |
| `session/engine.py`          | Public session engine facade, lifecycle management, dependency wiring, subscribers, retry/reset/fork APIs, and title generation. |
| `session/escalation_waiters.py` | Routes escalation answers to the callbacks waiting for them.                                                                  |
| `session/live_stream.py`  | What the running model request has streamed and no event holds yet, replayed to a client that connects.                               |
| `session/manager.py`         | Database-backed session persistence for state, history, events, usage, spans, sandbox snapshots, and LLM activity.               |
| `session/model_selection.py` | Available model catalog and per-session model override logic.                                                                    |
| `session/open_approvals.py`  | Detection and system denial of approval requests whose turn ended without a decision.                                            |
| `session/sent_files.py`      | Storage for files the agent sends the user with `send_file`.                                                                     |
| `session/timeline.py`        | Turn list and turn timeline read model (spans joined with LLM requests).                                                         |
| `session/titler.py`          | Lightweight LLM title generation.                                                                                                |
| `session/transcript.py`      | Transcript/history helpers for retry, reset, fork, and unattended-output normalization.                                          |
| `session/turns.py`           | Agent-turn execution, cancellation/failure handling, and subscriber notifications.                                               |
| `session/types.py`           | Shared session runtime datatypes and `SessionSubscriber` protocol.                                                               |
| `session/usage_budget.py`    | Session budget parsing, gauges, usage payloads, and LLM activity recording.                                                      |

### Bundled skill modules

| Module                                                | Responsibility                                                              |
| ----------------------------------------------------- | --------------------------------------------------------------------------- |
| `assets/__init__.py`                                  | Resource package for bundled prompt/policy files and bundled skills.        |
| `assets/skills/web/src/web_skill/__init__.py`         | Web skill package marker.                                                   |
| `assets/skills/web/src/web_skill/backends.py`         | Search backend protocol and Brave Search backend.                           |
| `assets/skills/web/src/web_skill/fetch.py`            | URL fetch and readable-content extraction CLI.                              |
| `assets/skills/web/src/web_skill/search.py`           | Web search CLI.                                                             |
| `assets/skills/wikipedia/src/wiki_skill/__init__.py`  | Wikipedia skill package marker.                                             |
| `assets/skills/wikipedia/src/wiki_skill/fetch.py`     | Wikipedia article fetch CLI.                                                |
| `assets/skills/wikipedia/src/wiki_skill/search.py`    | Wikipedia search CLI.                                                       |
