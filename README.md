<p align="center">
  <a href="https://github.com/thiesgerken/carapace/actions/workflows/release.yml"><img alt="CI" src="https://img.shields.io/github/actions/workflow/status/thiesgerken/carapace/release.yml"></a>
  <a href="https://github.com/thiesgerken/carapace/releases"><img alt="Release" src="https://img.shields.io/github/v/release/thiesgerken/carapace?display_name=tag"></a>
  <a href="https://www.python.org/"><img alt="Python 3.12+" src="https://img.shields.io/badge/python-3.12%2B-3776AB?logo=python&logoColor=white"></a>
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-0F766E"></a>
  <a href="charts/carapace/README.md"><img alt="Helm chart" src="https://img.shields.io/badge/helm-chart-0F766E?logo=helm&logoColor=white"></a>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-dark.svg">
    <img src="docs/assets/logo-light.svg" alt="carapace" width="420">
  </picture>
</p>
<p align="center"><strong>A secure personal AI agent for DevOps engineers.</strong></p>

<p align="center">Git-backed knowledge. Kubernetes Sandboxes. Nix-based Skills.</p>

<p align="center">
  <a href="https://thiesgerken.github.io/carapace/">Documentation</a>
  ·
  <a href="docs/quickstart.md">🚀 Quickstart</a>
  ·
  <a href="docs/security.md">🛡️ Security Model</a>
  ·
  <a href="docs/kubernetes.md">☸️ Kubernetes</a>
  ·
  <a href="charts/carapace/README.md">⚓ Helm Chart</a>
</p>

carapace is a self-hosted AI agent with a web UI for operators who want an assistant they can actually reason about. The agent works freely inside a containerized sandbox. By default, a dedicated sentinel LLM evaluates what crosses the boundary (a domain, a credential, a push to its knowledge repo) against your natural-language security policy. Every action is recorded in an audit trail. Its durable context is not hidden inside an app-specific database: personality, policy, skills, and archived sessions live in Git-backed knowledge repos you can inspect, diff, and sync.

## Highlights

- 🛡️ Sentinel-gated boundary. By default, a dedicated security agent reviews what a command wants from outside the sandbox. It keeps session context, not a static allowlist spreadsheet.
- ❄️ Nix-based skills you can share. Every skill is a flake input of the knowledge repo's `skills/flake.nix`, and one `skills/flake.lock` pins the whole set. A skill from another knowledge repo or any public flake is one input line away, or one pasted repository URL on the skill pages, and every knowledge repo's skills can be browsed there as a catalog, pinned to a tag or rev or following a branch, and the skill pages show when upstream moved and apply the update with one click. Settings and credential slots, bound per instance in `skills/config.json`, keep skills free of instance specifics. carapace's own builder builds the commands, and sandboxes only substitute the finished store paths from its cache: nothing is installed at run time and dependencies don't drift, so skills break less often. The images are built with Nix too. See [docs/skill-flakes.md](docs/skill-flakes.md) and [docs/sharing-skills.md](docs/sharing-skills.md).
- ☸️ Kubernetes-ready sandboxes. Docker and Kubernetes runtimes are both supported, with StatefulSet-backed sandbox sessions, per-session PVCs, idle-to-zero scaling, and an optional warm pool of prestarted base sandboxes for faster Kubernetes claims.
- 🗃️ Git-native per-user knowledge repos. `SOUL.md`, `USER.md`, `SECURITY.md`, skills, and archived sessions live in files you can inspect, diff, sync, and push upstream.
- 🚫 No-direct-internet sandboxes. Sandbox workloads do not get ambient internet access; outbound traffic is forced through the proxy path.
- 🔑 Exec-scoped credentials. Secrets stay in your vault, with native Bitwarden support, and are fetched on demand by the command that needs them, approved for that one exec. Neither the agent nor the backend have a giant `.env` with all of your secrets.
- 👥 Multi-user. Bootstrap an admin user, then manage users and roles under Admin, and per-user models, Git, and credential backends from Settings. Invite your family!
- 📊 Diagrams in chat. ` ```mermaid ` blocks render as diagrams in the web UI (source toggle, copy, SVG download), and a bundled `mermaid` skill teaches the agent when and how to draw them.
- 🧠 Long-term memory you can inspect. Archived sessions are distilled into per-session extractions and weekly and monthly digests of what was on your mind and what was learned about you, each with full provenance (model, prompt version, input, cost). LLM work runs as tasks in a budgeted queue that you control, and the results are mirrored as Markdown into your knowledge repo.
- ⏰ Built-in automations and scheduling. Saved automations can run on demand or by cron, either in fresh unattended sessions or in reused attended sessions.
- 🌐 Bring your own LLM — tested with Gemini, LMStudio and llama.cpp. The agent loop is handled by [Pydantic AI](https://github.com/pydantic/pydantic-ai), which supports lots of LLM backends.

## Bundled skills

Every new knowledge repo comes with a few skills. Three of them stay off until you give them what they need in `skills/config.json`. Details are in [docs/skills.md](docs/skills.md#bundled-skills).

| Skill | What you can do with it | Needs |
| --- | --- | --- |
| `artifacts` | Get reports, dashboards and small tools as self-contained HTML files to open and keep. | |
| `carapace-docs` | Ask how to use, configure or run carapace and get links to the relevant guides. | |
| `create-skill` | Have the agent write and refine new skills for you. | |
| `credentials` | Let the agent use secrets from your vault, each one released for a single command. | |
| `ferret` | Search what you indexed in [Ferret](https://github.com/thiesgerken/ferret) (mail, notes, documents) instead of the public web. | Off until set up: a Ferret endpoint and API key ([setup](src/carapace/assets/skills/ferret/SETUP.md)) |
| `matrix` | Read and send messages and reactions as yourself on Matrix, including WhatsApp and Signal chats through bridges on your homeserver. | Off until set up: a homeserver session through Matrix Authentication Service ([setup](src/carapace/assets/skills/matrix/SETUP.md)) |
| `mermaid` | Get diagrams in chat, drawn as Mermaid. | |
| `web` | Search the web with Brave Search and read pages. | Off until set up: a Brave Search API key |
| `wikipedia` | Look up and read Wikipedia articles. | |

## Motivation

Who doesn't want a personal assistant? OpenClaw showed that this is achievable with LLMs right now. I just didn't like the whole setup — Letting my agent chat with other people is not really important for me. I want something that I can trust and that is not overloaded with features I don't need. I'm pretty sure that there will come another project that has all that stuff, but until then, I'm just going to code and use my own "personal agent harness".

## Screenshots

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshots/sandbox_info-dark.png">
    <img src="docs/assets/screenshots/sandbox_info.png" width="1000">
  </picture>
</p>

<p align="center"><em>The web UI surfaces sandbox state, knowledge-repo status, and sentinel-reviewed actions in one place.</em></p>

<br>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshots/pancake_web-dark.png">
    <img src="docs/assets/screenshots/pancake_web.png" width="1000">
  </picture>
</p>

<p align="center"><em>A web search skill is bundled: bind its Brave Search API key and turn it on in <code>skills/config.json</code>. Tool calls and any outbound access is monitored by another agent. Credentials are provided on-demand only.</em></p>

<br>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshots/pancake_skill-dark.png">
    <img src="docs/assets/screenshots/pancake_skill.png" width="1000">
  </picture>
</p>

<p align="center"><em>The agent can improve itself and submit changes to its config via git. Git pushes are proxied + guarded as well.</em></p>

<br>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshots/pancake_git-dark.png">
    <img src="docs/assets/screenshots/pancake_git.png" width="1000">
  </picture>
</p>

<p align="center"><em>The agent has a local copy of the repository in its sandbox. Conversation histories are automatically committed.</em></p>

<br>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshots/pancake_tree-dark.png">
    <img src="docs/assets/screenshots/pancake_tree.png" width="1000">
  </picture>
</p>

<p align="center"><em>One user's knowledge repo in the web UI: persona, security policy and skills, next to archived sessions and artifacts, all versioned in git.</em></p>

<br>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshots/skill_updates-dark.png">
    <img src="docs/assets/screenshots/skill_updates.png" width="1000">
  </picture>
</p>

<p align="center"><em>Skills are Nix flakes listed in the knowledge repo. The skill list shows where each one comes from and which version is locked, checks for updates and applies one with a click.</em></p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshots/post_readonly-dark.png">
    <img src="docs/assets/screenshots/post_readonly.png" width="1000">
  </picture>
</p>

<p align="center"><em>Example of a request that was blocked by the sentinel due to security policy.</em></p>

## Remarks

- Mandatory AI-Disclaimer: Of course I use AI for coding. Everything else just doesn't make sense. The frontend is almost purely vibe-coded, and the backend is review-coded. I try to not touch any files in the backend myself, but I do look at changes to critical code. The architectural and security ideas and decisions are my own. I do have over 20 years of experience in coding without AI.
- Some batteries included: a few [skills](#bundled-skills) ship with it. The point is still to use the agent to build out your own skills and workflows.
- I made this for me! And because making stuff is fun. And sharing stuff is fun. I don't mind if `{{some cool project}}` is better or solves the same problem.
- carapace is pre-1.0. Expect breaking changes before `1.0.0`.
- The web UI is the only client. Scripts talk to the HTTP API ([docs/auth.md](docs/auth.md#scripting-with-the-http-api)).

## Knowledge Repo, Not Hidden State

carapace treats long-term agent state as a repository, not as an opaque internal store.

- The agent's policy lives in `SECURITY.md`.
- Its personality and user model live in `SOUL.md` and `USER.md`.
- Skills are listed in `skills/flake.nix`: your own as directories in AgentSkills format, each a Nix flake (a few lines for one with only instructions), others as inputs from their repos. Their settings and credential bindings live in `skills/config.json`.
- Durable context is markdown and other plain files on disk.
- Session histories can be archived into the owning user's knowledge repo and pushed upstream.
- Long-term memory is mirrored into `memory/` as Markdown, with provenance in every file.

That makes the system inspectable in a way most agent projects are not. You can review what changed, diff it, sync it, and audit how the agent's knowledge evolves over time.

## Security Model

The following describes the default mode. **YOLO mode** skips sentinel review, but [automation limits](docs/automations.md#access) on credentials and knowledge pushes still apply.

- Sentinel agent evaluates every boundary request (proxy domain, credential, up-front `cgate request`, knowledge-repo push) against a natural-language policy, not a rigid matrix of rules. Tool calls are not reviewed, but every one is in the action log the sentinel judges with.
- Strict veto semantics apply: if the sentinel or the user says no, the request does not proceed.
- Sandboxed execution provides a hard boundary for file and process activity.
- Outbound traffic goes through a proxy, with domain plausibility checks and visible approval events.
- Domains, credentials, and tunnels are scoped to individual exec calls, so privileges do not accumulate across a long-running session.
- Credential access is reviewed per exec and auditable; a skill command can declare its credentials up front for one review.
- Git pushes from the knowledge workflow are security-reviewed like other sensitive actions.

See [docs/security.md](docs/security.md), [docs/credentials.md](docs/credentials.md), and [docs/sandbox.md](docs/sandbox.md) for the full model.

## Getting Started

Compose publishes both ports on all host interfaces by default. For local-only access, bind both to loopback in `docker-compose.yml` (`127.0.0.1:3001:80` for the proxy and `127.0.0.1:8321:8321` for the direct API). On Linux, follow the [Quickstart](docs/quickstart.md#1-create-your-env) to prepare `./data` and set `DOCKER_GID` when filling in `.env`.

```bash
cp .env.example .env
# fill in ANTHROPIC_API_KEY, CARAPACE_TOKEN and CARAPACE_BUILDER_TOKEN
# CARAPACE_TOKEN is only the initial password for the bootstrap admin user

docker compose --profile build pull
docker compose up -d
```

This starts the proxy at `http://localhost:3001`, serving the frontend and routing `/api` to the backend internally.

Published images target Linux x64. On Apple Silicon, build native ARM Linux images ([instructions](docs/development.md#native-linux-images-on-apple-silicon)) and run them in Compose as described in [testing images locally](docs/development.md#testing-images-locally), instead of x86 emulation. Nix is the single build/check definition for all images, the sandbox included. The maintained Compose and Helm configurations run the application images non-root with read-only roots.

The web UI uses the same username/password login and stores the session in an HttpOnly cookie. Admin users manage local users and platform model defaults under **Admin**; every user manages their own account defaults, Git remote, and credential backends in **Settings**.

You can use whichever LLM backend fits your setup: hosted APIs, self-hosted `vllm`, `llama.cpp`, LM Studio, or anything else that exposes a compatible endpoint.

For the full Docker Compose setup, multi-user auth model, UI-managed configuration, credential backends, and knowledge-repo configuration, see [docs/quickstart.md](docs/quickstart.md) and [docs/auth.md](docs/auth.md). For Kubernetes deployment, see [docs/kubernetes.md](docs/kubernetes.md) and [charts/carapace/README.md](charts/carapace/README.md).

## Architecture

The server runs the agent loop, session lifecycle, and security system. The web UI is a thin client. A separate skill builder builds the skill flakes and is the only binary cache the sandboxes substitute from. Owner-scoped knowledge repos are a first-class part of the design: session output can be promoted into Git-backed knowledge, and outbound Git operations are security-reviewed instead of treated as an afterthought.

See [docs/architecture.md](docs/architecture.md) for the diagrams and fuller architecture breakdown.

## Core Docs

| Topic                                                          | What it covers                                                             |
| -------------------------------------------------------------- | -------------------------------------------------------------------------- |
| [docs/quickstart.md](docs/quickstart.md)                       | Docker Compose setup, users, UI settings, and credentials                  |
| [docs/security.md](docs/security.md)                           | Sentinel policy model, boundary requests, audit trail, and approvals       |
| [docs/skills.md](docs/skills.md)                               | AgentSkills support, `read_skill`, builds, and bundled skills              |
| [docs/skill-flakes.md](docs/skill-flakes.md)                   | Writing a skill flake: commands, their needs, MCP servers, uv and npm      |
| [docs/sharing-skills.md](docs/sharing-skills.md)               | Consuming and publishing skills across repos, pinning, and Renovate        |
| [docs/builder.md](docs/builder.md)                             | The skill builder: API, binary cache, GC, and deployment                   |
| [docs/credentials.md](docs/credentials.md)                     | Vault-backed credentials, `ccred`, and the approval flow                   |
| [docs/automations.md](docs/automations.md)                                   | Saved automations, cron scheduling, persistent-session automations, and automation API          |
| [docs/notifications.md](docs/notifications.md)                 | Web Push delivery, presence tracking, suppression, and notification APIs   |
| [docs/persistent-context.md](docs/persistent-context.md)       | Persistent context, workspace files, and archived session snapshots        |
| [docs/memory.md](docs/memory.md)                               | Long-term memory: extractions, digests, tasks, budget, mirror, Memory UI   |
| [docs/sandbox.md](docs/sandbox.md)                             | Docker/Kubernetes sandboxes, skill commands on PATH, proxy, `cgate`, tunnels |
| [docs/sessions.md](docs/sessions.md)                           | Session lifecycle, session controls, and approvals                         |
| [docs/compaction.md](docs/compaction.md)                       | Session compaction: `/compact`, fold/tool strategies                       |
| [docs/debug-view.md](docs/debug-view.md)                       | Live per-session view of every agent role's latest LLM context             |
| [docs/chatgpt-subscription.md](docs/chatgpt-subscription.md)   | Per-user ChatGPT subscription (`openai-codex`) models and login flow       |
| [docs/kubernetes.md](docs/kubernetes.md)                       | Kubernetes runtime, StatefulSet sandboxes, and Helm deployment             |

## Kubernetes Deployment

carapace supports Kubernetes as a sandbox runtime. Sandboxes run as StatefulSets with per-session PVCs. On idle timeout the StatefulSet scales to zero while preserving persistent state, and on resume the sandbox is recreated with its committed knowledge, and the skill commands come back onto `PATH`. If `CARAPACE_SANDBOX_WARM_POOL_SIZE` is greater than `0`, the server also maintains a generic base-image warm pool and can claim one of those sandboxes for a new session instead of paying the full cold-start path.

Use the included Helm chart in [charts/carapace](charts/carapace) and see [charts/carapace/README.md](charts/carapace/README.md) for installation details.

## Development

You need Nix with flakes (e.g. Determinate Nix) and Docker (Docker Desktop on macOS); on Apple Silicon also the Native Linux Builder, since the dev stack builds Linux images. See [prerequisites](docs/development.md#prerequisites).

```bash
nix develop
uv sync --dev
uv run pytest
npm --prefix frontend ci
npm --prefix frontend run lint
```

To run carapace from the checkout, start the dev stack in the dev shell. It runs the server and frontend from source and only the sandboxes, the skill builder and a small relay in Docker. Every checkout or worktree gets its own ports (`CARAPACE_DEV_STACK` in `.env`), and stacks run side by side next to a Compose deployment:

```bash
process-compose up          # frontend on http://127.0.0.1:7500 for stack 0
```

The dev shell supplies Python 3.14, uv, Node.js 24 (with npm), Helm, Skopeo, process-compose, Redis, and socat. See [docs/development.md](docs/development.md) for the dev stack, demo data, sandboxed checks, image builds, and dependency refreshes.

### Brand assets

The organic turtle in `docs/assets/icon.svg` is the canonical mark. The wordmark is
Fraunces SemiBold (weight 600, optical size 9, softness 0, wonk 1), with -0.043 em
tracking. Logo and wordmark SVGs contain outlined letters, so the app and README
need no font download. In both light and dark lockups, the turtle's feet align with
the wordmark baseline, leaving the `p` descender below. Personalized agent names
and icons remain independent of the product branding.

To regenerate the SVG assets, download the upright variable
[Fraunces font](https://github.com/google/fonts/tree/main/ofl/fraunces)
(SIL Open Font License), then run:

```bash
uv run frontend/scripts/generate_brand.py '/path/to/Fraunces[SOFT,WONK,opsz,wght].ttf'
npm --prefix frontend run generate:favicon
npm --prefix frontend run generate:pwa-icons
```

The raster commands require ImageMagick. Generated app icons live in
`frontend/public/`; keeping them out of Next.js file-convention metadata lets
per-user agent icons control the browser tab.

## Contributing

Issues and pull requests are welcome. Before opening a PR, run the relevant Nix checks and runtime smoke. The repo uses `prek` hooks; CI verifies Linux x64 images without registry write access, then a trusted workflow publishes the verified archives and chart.

## License

MIT. See [LICENSE](LICENSE).
