# carapace documentation

Use the overview for general questions. For specific steps or settings, fetch the relevant guide below and link to it in your answer. The site tracks `main`, so check the user's version before applying version-sensitive advice.

## Overview

**carapace** is a self-hosted AI agent with a web UI. It can run commands and work with files in a session sandbox, either in conversation with the user or as part of an automation.

**Security.** A separate model, the sentinel, reviews requests that cross the sandbox boundary, such as contacting a domain, fetching a credential or pushing changes. It uses the user's `SECURITY.md` and the session's action log to decide whether to allow, deny or ask the user.

**Knowledge repo.** Each user has a Git repository containing their instructions, security policy, skills and archived sessions. The sandbox checks it out at `/workspace`; commit and push changes you want other sessions to see.

**Skills.** A skill packages instructions and optional commands as a Nix flake. The agent sees a brief catalog entry first and calls `read_skill` to load the instructions and activate the commands for the session.

## Topic index

- **Setup:** [Quickstart](https://thiesgerken.github.io/carapace/docs/quickstart/), [authentication](https://thiesgerken.github.io/carapace/docs/auth/), [credentials](https://thiesgerken.github.io/carapace/docs/credentials/), [ChatGPT subscriptions](https://thiesgerken.github.io/carapace/docs/chatgpt-subscription/).
- **Working with the agent:** [Before you chat](https://thiesgerken.github.io/carapace/docs/before-you-chat/), [session controls](https://thiesgerken.github.io/carapace/docs/session-controls/), [budgets and cost](https://thiesgerken.github.io/carapace/docs/budgets-and-cost/), [artifacts](https://thiesgerken.github.io/carapace/docs/artifacts/), [automations](https://thiesgerken.github.io/carapace/docs/automations/), [notifications](https://thiesgerken.github.io/carapace/docs/notifications/), [debug view](https://thiesgerken.github.io/carapace/docs/debug-view/).
- **What persists:** [Workspace files and context](https://thiesgerken.github.io/carapace/docs/persistent-context/), [memory](https://thiesgerken.github.io/carapace/docs/memory/), [compaction](https://thiesgerken.github.io/carapace/docs/compaction/), [Git sync](https://thiesgerken.github.io/carapace/docs/git/).
- **Skills:** [Using and installing](https://thiesgerken.github.io/carapace/docs/skills/), [writing flakes](https://thiesgerken.github.io/carapace/docs/skill-flakes/), [sharing](https://thiesgerken.github.io/carapace/docs/sharing-skills/).
- **Operations:** [Architecture](https://thiesgerken.github.io/carapace/docs/architecture/), [session model and lifecycle](https://thiesgerken.github.io/carapace/docs/sessions/), [security and approvals](https://thiesgerken.github.io/carapace/docs/security/), [sandbox and proxy](https://thiesgerken.github.io/carapace/docs/sandbox/), [skill builder](https://thiesgerken.github.io/carapace/docs/builder/), [Kubernetes](https://thiesgerken.github.io/carapace/docs/kubernetes/), [backup and restore](https://thiesgerken.github.io/carapace/docs/backup-and-restore/).
- **Development:** [Dev setup](https://thiesgerken.github.io/carapace/docs/development/), [screenshots](https://thiesgerken.github.io/carapace/docs/screenshots/), [checks, CI and releases](https://thiesgerken.github.io/carapace/docs/checks-and-releases/), [Python module map](https://thiesgerken.github.io/carapace/docs/python-module-map/), [WebSocket protocol](https://thiesgerken.github.io/carapace/docs/websocket-session/), [GitHub repository](https://github.com/thiesgerken/carapace).
