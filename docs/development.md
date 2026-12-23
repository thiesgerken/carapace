# Dev setup

The committed Nix flake and lockfile own builds, checks, and runtime images. Python dependencies come from `uv.lock` through uv2nix, preferring wheels on Python 3.14. Frontend dependencies come from `frontend/package-lock.json` through `importNpmLock`, which fetches each package by the integrity hash in the lockfile; npm ships with the pinned Node.js. The sandbox image is a Nix image without an FHS layout; see [sandbox image](sandbox.md#sandbox-image) for how foreign binaries still run in it.

The local Python package source includes only `pyproject.toml`, `README.md`, and `src/`. Python check inputs are scoped separately, so changes under `docs/` or `frontend/`, and changelog updates, do not invalidate Python builds and checks.

The server image and Python checks use a Python 3.14 override with `stripConfig`, `stripIdlelib`, and `stripTests` enabled. This removes the static interpreter archive and development-only standard-library files without changing the wheel ABI. The customized interpreter builds from source on a cold store; release and same-repository PR CI cache Linux x64 builds in Cachix. The native developer shell keeps the cached `pkgs.python314` interpreter and uv manages its separate `.venv`.

## Prerequisites

- **Nix** with flakes enabled, e.g. [Determinate Nix](https://docs.determinate.systems/). The dev shell brings everything else.
- **Docker** for sandboxes, the skill builder and the relay: Docker Engine on Linux, Docker Desktop on macOS.
- **Apple Silicon**: Determinate's Native Linux Builder, because the [dev stack](#dev-stack) builds Linux sandbox and builder images (see [native Linux images](checks-and-releases.md#native-linux-images-on-apple-silicon)).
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

Run it in the dev shell: the shell hook exports the stack's ports and Docker names (`CARAPACE_DEV_*`). `.env` needs `CARAPACE_BOOTSTRAP_ADMIN_PASSWORD` (the password of the bootstrapped `admin`) and `CARAPACE_BUILDER_TOKEN`, plus model keys for real turns (see `.env.example`); process-compose passes it to every process. The first start builds `sandbox-image-lite` and `builder-image` for Linux (on a Mac through the [native Linux builder](checks-and-releases.md#native-linux-images-on-apple-silicon)), loads them into Docker and tags them with their store path's hash, so worktrees with different sandbox or builder code use different images. Later starts load nothing unless an image changed. The `result-dev-*` links keep the images from being garbage-collected.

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
printf 'CARAPACE_DEV_STACK=1\nCARAPACE_BOOTSTRAP_ADMIN_PASSWORD=%s\nCARAPACE_BUILDER_TOKEN=%s\n' "$(openssl rand -hex 12)" "$(openssl rand -hex 20)" > .env
nix develop                         # or direnv allow
process-compose up --detached
process-compose process start demo  # once the server is up
```

Then open `http://127.0.0.1:7510` and log in as `demo` with password `carapace-demo`. The `demo` process runs [`scripts/seed_demo.py`](screenshots.md) against the stack's `./data`. It never starts on its own, and the seed refuses a data dir that already has sessions. The shell hook doesn't write `.env` for you.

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

## Debugging an instance over its API

The repo's Claude Code skill [`carapace-api`](../.claude/skills/carapace-api/SKILL.md) runs the `carapace` command of the bundled [skill of the same name](skills.md#bundled-skills) from the checkout: [restish](https://rest.sh) with one subcommand per operation of the instance's [OpenAPI schema](auth.md#scripting-with-the-http-api), so you or an agent can list sessions, read their history and pending approvals, or drive a turn while debugging.

It reads the instance from the main checkout's `.env`, also when it runs in a worktree, and only these two keys:

```env
CARAPACE_REMOTE_URL=https://carapace.example.com
CARAPACE_REMOTE_API_KEY=ck_...
```

The server ignores them. `CARAPACE_URL` and `CARAPACE_API_KEY` in the environment take precedence, so the same skill reaches a dev stack, e.g. stack 1 at `http://127.0.0.1:7511` with a key created there. Run it as `.claude/skills/carapace-api/carapace-api <operation>` from the checkout; `--help` lists the operations.
