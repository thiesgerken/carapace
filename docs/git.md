# Git integration

carapace manages one Git-backed knowledge repo per user. Each repo contains that user's `SECURITY.md`, workspace files, skills, archived session snapshots, and other durable files the agent works with. With the default layout, the repo for user `alice` lives at `$CARAPACE_DATA_DIR/knowledges/alice/`. Sandboxes clone the repo that matches the session owner into `/workspace`.

Each user can optionally connect an upstream remote so their knowledge repo is synchronized with an external Git server such as GitHub, Gitea, or GitLab. Remote settings are isolated per owner: one user's remote, branch, token, and author template do not affect any other user's repo.

## Configuration

Each user's remote settings are a `git` object in their user config (shown as YAML):

```yaml
git:
  remote: https://gitea.example.com/team/alice-knowledge.git
  branch: main
  token: ghp_xxxxxxxxxxxx
```

The owning user edits them under Settings -> Account, which saves through `PATCH /api/user/settings` (body `{"git": {...}}`). An admin can set them for any user with `PATCH /api/admin/users/{username}` (body `{"config": {"git": {...}}}`). The token field is write-only: responses report `token_set`, but never return the token value.

| Field    | Default                    | Description                                                                                                                                                                             |
| -------- | -------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `remote` | `""` (none)                | URL of the upstream remote for this user's repo. Leave empty for local-only mode.                                                                                                       |
| `branch` | `"main"`                   | Remote branch to fetch from and push to. **Must already exist on the remote.** The local repo still uses `main` internally.                                                             |
| `author` | `"carapace <carapace@%h>"` | Commit author template for this user's repo. `%s` is replaced with the session ID, `%h` with the name of the host that commits: the server, or the session's sandbox for agent commits. |
| `token`  | `null`                     | Authentication token for the remote (see below).                                                                                                                                        |

### Authentication

The `token` field accepts a literal token string:

```yaml
token: ghp_xxxxxxxxxxxx
```

It does not support `env` or `file` indirection. Git remote credentials belong to the configured user and must not let user-owned config read arbitrary server environment variables or files.

The token is embedded as `x-access-token:<token>` in the remote URL for HTTPS authentication. If no token is configured, the remote is added without credentials, which is suitable for public repos or SSH URLs.

The [skill builder](builder.md#fetch-credentials) fetches the user's skill inputs with the same token, for the remote's host only, so skills can come from private repositories on that forge ([sharing skills](sharing-skills.md#private-repositories)). That needs an HTTPS remote.

## Remote branch

A remote only preserves what reached it. For sessions and server files, see [Backup and restore](backup-and-restore.md#what-survives).

The `branch` setting refers exclusively to the remote branch for that user's repo. It controls which remote branch carapace fetches from and pushes to. It does not change the local branch name, which remains `main` internally. This means a user can point carapace at any existing remote branch such as `main`, `dev`, or `production` without changing how sandboxes or the agent interact with the repo locally.

The configured branch must already exist on the upstream remote before carapace connects to it. carapace does not create remote branches. It performs `git fetch origin <branch>` and then fast-forwards local state to `origin/<branch>`.

## What happens on startup

For every enabled user, startup runs the same sequence against that user's repo:

1. Initialize or open the local repo at `$CARAPACE_DATA_DIR/knowledges/<normalized-user>/`.
2. If `config.git.remote` is set, add or update the `origin` remote for that repo.
3. Pull the configured remote branch before any bootstrap seeding.
4. Seed default files such as `SECURITY.md`, `SOUL.md`, `USER.md`, and bundled skills only if they are still missing.
5. If bootstrap created new files, commit them and push them to that user's remote.

Users without a remote still get a local Git-backed repo. They skip the remote add, pull, and upstream push steps.

If the pull fails (unreachable remote, bad credentials, or a pull that would need a non-fast-forward merge), carapace logs the error and keeps serving that user's local repo as it is, skipping steps 4 and 5. It never guesses how to reconcile local and remote state, and one user's broken remote does not keep the server from starting. Seeding is skipped because a seed commit on a repo that never adopted the remote branch would fork its history. Once the remote is fixed, sync with **Pull** in the knowledge remote panel (`POST /api/git/pull`); a restart also seeds anything still missing.

## Adding or changing a remote on an existing instance

If you add or change a user's `git` settings while the server is running (Settings -> Account through `PATCH /api/user/settings`, or an admin through `PATCH /api/admin/users/{username}`):

1. Saving applies them right away to that user's repo only: carapace registers the new remote (or removes it), pulls the configured branch, and reapplies the Git identity in that user's running sandboxes. If this fails, the save is rejected and the previous settings stay in place. A save through the admin API also seeds missing bootstrap files and pushes them.
2. Running sandboxes are not hot-migrated. They keep the clone they already have.
3. New sessions for that user clone the refreshed repo.
4. To sync an existing sandbox with the server repo, use [**Pull** in Workspace sync](#syncing-from-the-ui-and-api). Only use `/reload` for a fresh clone: **you lose unpushed workspace changes**, even local commits.

## Sandbox Git workflow

Every session gets its own sandbox container with a clone of the owning user's repo at `/workspace`. The clone uses the server's built-in Git HTTP backend. Sandboxes never talk to the upstream remote directly.

```text
Sandbox /workspace  <->  carapace /git/<owner>  <->  owner's upstream remote
```

1. Clone on creation. When a sandbox starts, `git clone $GIT_REPO_URL /workspace` pulls the latest state for the session owner from the server. The server keeps each repo in a single pack with a reachability bitmap (repacked at startup and, when its refs moved, every 15 minutes), so a clone sends stored deltas instead of computing them anew.
2. Agent commits and pushes. The agent can run `git add`, `git commit`, and `git push` inside the sandbox. Pushes go to the server's Git HTTP backend.
3. Owner validation. The Git HTTP backend validates that the session token may only access the repo for that session's owner and rejects cross-user paths.
4. Security gate. Every push from a sandbox triggers a pre-receive hook that sends the commits, the touched paths with their line counts, and the diff to the sentinel agent for evaluation, together with both sides of every `flake.lock` it changes. Each part is capped, and the sentinel is told what is missing (see [size limits](#size-limits)). The server renders those as one line per changed flake input for the sentinel (see [security.md](security.md#git-push-evaluation)). The diff of a new branch starts where it forked off the default branch, so it holds only what the branch adds; a branch without shared history is sent whole. A new branch or tag on a commit the default branch already contains is reviewed with an empty diff, even if that commit holds content that was added and removed again within one push and so never showed in a review. A session an automation created is refused before the sentinel unless the automation may push ([automations.md](automations.md#access)). The hook has to send the contents itself: the incoming objects are only visible inside the hook until the push is accepted.
   Commits the server makes in the repo directly are not pushes and skip it: session archives, the memory mirror, and what a user does in the UI, such as [applying a skill update](skills.md#updates). They do not come from the agent.
5. Upstream propagation. If the push is accepted and that user has an upstream remote configured, the server pushes only that user's repo upstream.

The pre-receive hook uses the server's Python interpreter and standard library, plus Git. It does not require a shell, `jq`, or `curl`. Startup rewrites the hook with the current interpreter path so image updates cannot leave a stale shebang. Sentinel connections have a 10-second connect timeout and no read timeout, since user approval can take arbitrarily long (see [long reviews](#long-reviews)). An unreachable sentinel or a hook invocation with no refs rejects the push.

The standalone source lives in `src/carapace/git/pre_receive.py` and must not import the carapace package. It connects directly to the loopback sentinel API without proxy lookup or redirects and requires an HTTP 200 response before inspecting the verdict.

A sandbox can push branches and tags only. The hook refuses every other ref before the sentinel sees it, because some namespaces change what Git shows the server: a ref under `refs/replace/` swaps a commit's content while its hash stays the same. The server also sets `core.useReplaceRefs=false` in each knowledge repo, so every Git command it runs there ignores replace refs.

Branches and tags named `HEAD`, `origin/...` or `refs/...` are refused as well, and so is a tag named like the default branch: Git would resolve the short name to them instead of its own ref, on the server and in every clone. Names are compared without case, because refs are files: on a file system that ignores case, a branch `MAIN` is the same file as `main`. The server itself reads and syncs branches by their full names (`refs/remotes/origin/main`).

### Size limits

Git and the hook run in the server's container, so a push is limited in what it can take there:

- The request body is streamed from the sandbox into `git http-backend`, never held in memory.
- Git refuses a pack over **50 MiB** (`receive.maxInputSize`). The agent reads the limit in git's output: `fatal: pack exceeds maximum allowed size (50.00 MiB)`. A push of many commits can be split: `git push origin <commit>:main` sends the history up to that commit. Every accepted pack is kept as it is (`receive.unpackLimit=1`), because only then does git name the limit, until the periodic repack folds it in.
- During a push, files over 10 MiB count as binary, so git does not load them whole to diff them. `core.bigFileThreshold` is set for the push only: the periodic repack still delta-compresses such files.
- The pack limit counts compressed bytes, and a pack of a few KiB can unpack to gigabytes. So git's processes fail during a push on a single allocation above **64 MiB** (`GIT_ALLOC_LIMIT`) and unpack in one thread with a small cache, and each git process of the hook gets at most **256 MiB** of memory (`RLIMIT_DATA`, on Linux only). Two ordinary pushes hit these limits as well: an edit of a text file over 64 MiB that is in the repo already (git then misleadingly calls the object corrupt), and a text file below 10 MiB with more than about a million very short lines, because git's line table for the diff gets too large.
- The hook reads git's output as a stream and sends at most this much of it:

| Part | Limit | Beyond it |
| --- | --- | --- |
| Diff | 8192 characters | The sentinel is told that the rest is missing. The listed paths still show how many lines changed, except for files that count as binary. |
| Commits | 8192 characters of `git log --oneline`, newest first | The number of missing commits. |
| Touched paths | 16 KiB of names, shared evenly between the top-level directories, so that many changes in one do not hide those in another | The number of missing paths per top-level directory (20 directories are told apart), for the sentinel and in the user's approval request. |
| Touched artifacts | 1000 | They are collected over all paths, also the ones not listed. With more than 1000, every [publicly shared artifact](artifacts.md#sharing) counts as touched. |
| `flake.lock` files | 50 files, 2 MiB together | The paths of the locks that were not rendered, up to 4 KiB, then their number. |

A push with a path longer than 4 KiB is refused. The pack limit is set at startup, also for existing repos.

### Long reviews

A review can wait for the user for as long as the agent's `git push` runs. Two limits are paused meanwhile:

- **Time.** The upload and Git's own work get 120 seconds, which start anew after each review. A client that stalls during the upload is cut off with HTTP 504. Once the time is up, Git gets 5 more seconds to finish, then it is stopped with its hook and the objects it has unpacked are removed. The push gives up its turn only after that, so nothing lands after a 504.
- **Turns.** Each repo gives one push at a time a turn to unpack, so that pushes do not pile up processes and memory.

At most 8 pushes per repo can be in progress, those under review included, because each keeps a few processes and its unpacked objects around. A further one is refused, and the agent is told to push again once another has ended.

```mermaid
---
config:
  sequence:
    width: 82
    actorMargin: 16
    diagramMarginX: 4
    messageMargin: 24
    height: 45
    mirrorActors: false
    messageFontSize: 14
    noteFontSize: 14
---
sequenceDiagram
    participant A as Push A
    participant R as Repo
    A->>R: Upload and unpack
    Note over A,R: Release push slot<br/>for review
    Note over A,R: Another writer can<br/>advance the branch
    Note over A,R: Last ref approved<br/>Take landing lock
    A->>R: Recheck refs
    alt A ref moved
        R-->>A: Refused
    else Unchanged
        A->>R: Land push
    end
    Note over A,R: Git ends: unlock<br/>Check Git's report
```

If a ref moved, fetch, merge and push again. Approval alone doesn't update the branch.

The landing lock is shared with the server's commits (session archives, the memory mirror, seeding, what a user does in the UI), the merge of an upstream pull and the periodic repack. The server writes its files only under that lock as well. Otherwise Git could update the working tree for a push while a server commit moves the branch, and leave the repo with the push's content staged and the server's files removed, which refuses every later push. A slow client keeping its request open after Git exits does not hold the lock. A pull from the upstream fetches before it takes the lock.

| While the user is asked | What happens to the push |
| --- | --- |
| The user denies | Refused. The agent reads the reason in git's output. |
| The exec that pushed ends, or the turn ends or is stopped | The request closes unanswered, and the push is refused. |
| The session is deleted or archived | The same. |
| Only the client leaves (the agent interrupts `git push`, the UI's push button gives up after 10 minutes) | The request stays open. If the user approves, the push lands. Otherwise it ends with the exec, the turn or the session, or when a new push to the same branch replaces its request. |
| The server stops | Refused: the hook loses its connection. At the next start, the open request is closed. |

After approval, the server starts builds for changed skills and updates the upstream unless Git reports only refusals (for example, because a branch moved). Without a status report, the server can start that work even if nothing landed. The client need not request a report, and a timeout can leave the server without one.

A push can also land without that follow-up if the server stops after approval and just before Git finishes. A client that leaves during the upload does not get that far: Git discards the incomplete push.

### Git identity

Commits made inside a sandbox use an identity filled from the owning user's `author` template, with `%h` set to the sandbox's hostname (the short container id on Docker, the pod name on Kubernetes) and `%s` to the session ID. With the default template that is:

```text
carapace <carapace@<sandbox-hostname>>
```

A `commit-msg` hook in `/workspace` also appends a `carapace-session: <session-id>` trailer to every commit, so the repo history shows which session produced which commit.

The identity goes with every exec as `GIT_AUTHOR_NAME`, `GIT_AUTHOR_EMAIL`, `GIT_COMMITTER_NAME` and `GIT_COMMITTER_EMAIL`, so it applies to every repo the agent clones and survives a replaced pod ([sandbox.md](sandbox.md#runtime-state)). These variables outrank git config, so a `git config user.name` in a repo does not change the author; a changed `author` template applies from the next exec on.

## Syncing from the UI and API

The web UI has two Git sync panels with refresh, pull, and push buttons: **Workspace sync** in the chat view and **Knowledge remote** on the knowledge page. The account menu's Knowledge entry shows the knowledge remote's ahead/behind counts while out of sync and has a sync button (pull, then push).

For both panels' endpoints, [API keys](auth.md#api-keys) need `sessions:read` for status and `sessions:write` for pull and push, not the `knowledge` scope.

| Endpoint                                      | Method | Description                                                                               |
| --------------------------------------------- | ------ | ----------------------------------------------------------------------------------------- |
| `/api/sessions/{session_id}/sandbox/git`      | `GET`  | Ahead/behind status of the sandbox `/workspace` clone against the owner's server repo.    |
| `/api/sessions/{session_id}/sandbox/git/pull` | `POST` | Fast-forward pull from the server repo into the sandbox clone.                            |
| `/api/sessions/{session_id}/sandbox/git/push` | `POST` | Push the sandbox clone to the server repo. Goes through the sentinel like any agent push. |
| `/api/git/status`                             | `GET`  | Ahead/behind status of the user's server repo against their upstream remote.              |
| `/api/git/pull`                               | `POST` | Fetch and fast-forward merge from the user's upstream remote into their server repo.      |
| `/api/git/push`                               | `POST` | Push the user's server repo to their upstream remote. Fails if no remote is configured.   |

**`/reload` discards unpushed workspace changes**, including local commits. The shorthand (`POST /api/sessions/{id}/sandbox/wipe`) destroys the session's sandbox and re-creates it on the next command. The new sandbox reclones the same owner's repo and picks up any changes pulled or pushed. To update the existing clone instead, **Pull** in **Workspace sync** runs `git pull --ff-only`.

## Local-only mode

If a user has no `config.git.remote` set, that user still gets a local Git-backed repo for sandbox clones and security-gated pushes.

- Pulling from or pushing to the upstream remote (`/api/git/pull`, `/api/git/push`) reports that no external remote is configured.
- Another user's remote does not change this user's behavior.
- Users with a remote and users without one can coexist on the same server without conflict.
