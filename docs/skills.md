# Skill system

- **Use a [bundled skill](#bundled-skills).** Ask the agent to use it, for example to look up an article on Wikipedia. A new knowledge repo already lists the bundled skills. Some start off and may need [settings or credentials](skill-flakes.md#skillsconfigjson) for all their commands to work.
- **Install a skill.** In **Skills**, choose one from [Discover](#how-you-discover-skills-in-catalogs) or paste its URL into [Install skill](#installing-and-uninstalling). Check the name, instructions, commands and access it asks for before you install it. See [an example with a shared skill](sharing-skills.md#consuming-a-skill).
- **Write a skill.** [Start with instructions or add commands](skill-flakes.md#writing-your-first-skill). You can also [ask the agent to write it](#self-improvement).

## How skills work

carapace skills are modeled on the open [AgentSkills](https://agentskills.io/) format: a `SKILL.md` with the instructions, a name and a description for the catalog, and whatever files the instructions refer to. What AgentSkills keeps in YAML frontmatter, the name and description, is declared in the skill's flake instead, so a repo that takes a skill from elsewhere can adjust it with plain Nix ([sharing-skills.md](sharing-skills.md#overriding-a-shared-skill)).

Every skill is a Nix flake that the Carapace builder builds; [skill-flakes.md](skill-flakes.md) describes how to write one. The server reads its `SKILL.md` from the build. Its commands join the agent's `PATH` after [activation in that session](#reading-a-skill-read_skill) and ask for what they need when they start.

## Skill structure

`skills/flake.nix` lists the skills of a knowledge repo: every input except `nixpkgs` and `carapace` is a skill, named by its attribute ([skill-flakes.md](skill-flakes.md#the-skills-flake)). A skill directory that is not listed there is not a skill, and a repo without `skills/flake.nix` has no skills at all. A local skill is a directory with a `SKILL.md` file (Markdown instructions, no frontmatter), its own `flake.nix` and `flake.lock`, and whatever else it needs (`scripts/`, `references/`, sources the flake builds from).

```text
skills/
  flake.nix              # lists the skills
  flake.lock             # what the builder builds; commit it with flake.nix
  catalogs.json          # optional: other skills flakes to discover skills in (Discovering skills)
  my-skill/
    SKILL.md             # instructions only
    flake.nix            # name, description, commands (skill-flakes.md)
    flake.lock
    references/          # optional detailed documentation
```

## SKILL.md and the description

`SKILL.md` holds the instructions, plain Markdown. The skill's `name` and `description` are `mkSkill` arguments ([skill-flakes.md](skill-flakes.md#the-flake)); the description is the skill's line in the agent's catalog.

```markdown
# Web Search

Run `web-search "<search terms>"`. It prints JSON with title, URL and
snippet for each result. Summarize the top results for the user.
```

```nix
skill.mkSkill {
  name = "web-search";
  description = "Search the web using SearXNG. Use when the user asks to look something up, find information, or research a topic.";
  src = ./.;
  # commands …
}
```

The skill directory in the store, which `read_skill` and the sandbox see, gets the final `SKILL.md`: `mkSkill`'s `instructions`, by default the contents of `src/SKILL.md`. Instructions that start with YAML frontmatter fail evaluation. A skill is active when `skills/flake.nix` lists it and `skills/config.json` does not set `"enable": false` for it.

## Listing skills (`list_skills`)

`list_skills` returns every skill `skills/flake.nix` lists at the pushed `HEAD` with its description, origin and build state: `built`, `building`, `failed` (with the last line of the build log), `unavailable` (the builder cannot be reached), `off` (`"enable": false` in `skills/config.json`) or `excluded` (built, but its commands are not on `PATH` because another activated skill has a command of the same name). A built skill the session activated says `built, activated`. An activated skill whose current build is not done or failed while the profile holds its last succeeded build says so. It never waits for a build.

## Reading a skill (`read_skill`)

The agent calls `read_skill(skill_name)` before it uses a skill. Reading activates the skill for the session: only activated skills have their commands in the sandbox's [skill profile](sandbox.md#skill-commands-on-path), so a fresh sandbox downloads nothing until a skill is read, and then only that skill's closure. The activated skills are kept in the session state (`activated_skills`), the same in attended, unattended and automation sessions, and a resumed or recreated sandbox gets exactly their commands back. Every successful `read_skill` also stores when its user last used the skill (the `skill_usage` table, one row per user and skill): runtime data, so neither in the user's settings nor in the knowledge repo, where it would make commits. [Hot sandboxes](sandbox.md#hot-sandboxes) prefetch the skills used in the last 30 days. Activation grants nothing: the agent could read the file anyway, and its commands ask for what they need when they start, through [`cgate`](sandbox.md#declaring-needs-up-front-cgate) and `ccred`, reviewed per `exec`. A command of a skill that is not activated is not on `PATH`; an `exec` that fails with "command not found" gets a note to call `read_skill` first.

`read_skill` returns:

- the full `SKILL.md`, from the build, never cut to `agent.tool_output_max_chars` (its end often names the commands and files to use; the rest of the result is cut as usual),
- the skill's commands with their descriptions and what each one asks for when it starts (domains, credentials, OAuth tokens), read from the build's [manifest](skill-flakes.md#the-manifest), so resolved for this instance's settings,
- whether the commands are on `PATH`; if not, why: the build failed (with the end of its log), the builder is unavailable, two activated skills expose the same command name, or the profile sync failed,
- where the skill's other files (scripts, references) are in the sandbox: the skill directory's store path, read-only, with the list of files,
- for each MCP server among them, its tools: `read_skill` runs `<server> --list-tools` in the sandbox, every time (nothing is cached). That is an `exec` like any other: the command asks for the server's domain and credentials with `cgate`, and the sentinel decides. Like every `exec`, it first ends processes earlier commands left behind, and `read_skill` says so when it did. A denied listing or an unreachable server is reported with the reason, and the rest of the result still comes back (the `skill` span `list tools`).

For a new skill with commands, a successful first read looks like this:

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
    participant S as Session
    participant B as Server
    S->>B: Push a new skill
    Note over S,B: New key: start build
    B-->>S: Push accepted without<br/>waiting for the build
    Note over S,B: Catalog stays frozen
    S->>B: read_skill
    opt Build still running
        Note over S,B: build wait
    end
    Note over S,B: Activate for this session
    B->>S: profile sync
    S-->>B: Commands on PATH
```

Both `skill` spans nest under the `read_skill` call, and the chat hears them start and end as [`span` messages](websocket-session.md#span). The [catalog](#how-the-agent-discovers-skills-progressive-disclosure) is a separate snapshot.

The agent reads nothing else. Its tool result carries the skill's icon apart from that text (`skill_icon` of the `tool_result` message and the saved event), only for the chat card, which shows it in place of the tool's own icon.

`read_skill` finds only skills that `skills/flake.nix` lists at the pushed `HEAD`; for any other name it says how to list one. In a session an automation created, it also refuses a skill that is not among the automation's [skills](automations.md#access), and `list_skills` leaves those out. A skill whose build ended before `SKILL.md` could be read (an evaluation error, a leftover frontmatter among them) returns the reason instead.

Like every tool, the `read_skill` call itself is not reviewed, but it is in the action log together with its result, so the sentinel knows which skill the requests that follow belong to and what the skill's `SKILL.md` says ([Reading a skill as a security event](#reading-a-skill-as-a-security-event)).

## How the agent discovers skills (progressive disclosure)

The agent's system prompt lists every skill `skills/flake.nix` lists, each under its attribute name with the `description` from its [manifest](skill-flakes.md#the-manifest) (~100 tokens per skill). The agent sees what's available without the full instructions consuming context. The server reads the list from `skills/flake.lock`, not by evaluating Nix, and the descriptions from the builds: the builder evaluates the manifest, builds the skill directory alone (it only copies files) and reads `SKILL.md` from it before the commands build. Local skills and skills from other flakes take the same path.

The server gets `SKILL.md` with the build result. While a changed skill builds, or after its rebuild failed before its manifest evaluated, the catalog keeps the description of its last succeeded build; only a skill that was never built says it is being built (or that the builder cannot be reached). Each session takes its catalog once, on its first turn, and keeps it like the memory block until `/compact` ([persistent-context.md](persistent-context.md#known-breaks)); `/skills` shows that same catalog. A skill pushed mid-session is not in the catalog until then, but `read_skill` finds it by name right away. After a server restart, taking a catalog waits briefly for the builder to say which results it already has.

The full `SKILL.md` is loaded only when the agent decides a skill is relevant, with `read_skill`.

A session an automation created lists only the automation's [skills](automations.md#access), when it limits them. That list is no sandbox: it narrows what the agent sees and which credentials count as declared, while a wrapper without credentials or settings never asks the server, and the sandbox can still reach any store path. Credentials are limited separately, as a hard limit.

### Broken skills

A skill whose manifest does not evaluate (a mistake in its flake, a missing setting, a leftover frontmatter in `SKILL.md`) is still listed, with a description that says it is broken, so the agent can fix it; `read_skill` returns the evaluation error. A build that fails after the manifest evaluated keeps the description and `SKILL.md`.

## Building skills

Every skill `skills/flake.nix` lists is built by the [builder](builder.md), each attribute on its own, so a broken skill does not stop the others.

- **When.** Every result belongs to a build key: a hash of the skill's attribute name, the Git ids of `skills/flake.nix`, `skills/flake.lock` and `skills/config.json`, and the Git trees of the directories the skill reads: a local skill's own, and `skills/<attribute>/` when it exists, where an [override](sharing-skills.md#overriding-a-shared-skill) keeps its files (a skill from another flake is pinned by the lock). A skill is built once per key. After a sandbox push is accepted, or a commit from the skill pages (an update, an install or uninstall, or a settings save), the server builds the skills at the new head whose key has no result yet: editing one local skill rebuilds only that skill, a change to `skills/flake.nix` or its lock rebuilds every skill, and a change to `skills/config.json` re-evaluates every skill's manifest (the packages stay the same). Content that arrived another way (a pull from upstream, bootstrap seeding) is built when something first asks for it. A failed build never rejects a push.
- **What the server knows.** Per build key: building, built (store paths, the settings and commands from the manifest, and the skill directory's `SKILL.md` and file list), off (`"enable": false` in `skills/config.json`: the skill counts as not listed, `read_skill` says it is off), failed (the end of the build log, or why the builder refused the skill or it could not be archived), or unavailable (no builder configured, or the builder unreachable, answering 5xx or rejecting the server's token; every request asks again). A failed build stays failed until it is retried. A skill without a valid manifest counts as failed, and so does one whose manifest names no skill directory. A failed build keeps the description and `SKILL.md` it read, if it got that far. A manifest without a description comes from helpers older than `mkSkill`'s `description` and counts as failed, with the command that updates them. Results are shared between users with the same key, and the builder keeps them across server restarts.
- **What it reads.** `skills/` at `HEAD`, from Git objects rather than the working tree, so the keys and the archive the builder gets (`skills/flake.nix`, its lock, `config.json`, the skill's own directory and `skills/<attribute>/`) describe the same content. A skill whose flake or override reads any other directory of `skills/` fails to build.
- **Where users see it.** Skills have their own pages in the web UI, addressed by name, not by directory. The account menu's "Skills" entry opens the skill list (`/skills`, [Updates](#updates)): the skills grouped by the repository they come from (the local ones first as "Local", then the repositories by name, each heading with its skill count and how many have an update), and one row per skill with its icon ([`mkSkill`'s `icon`](skill-flakes.md#commands-and-what-they-need), nothing without one), its description and its state as icons (build, update, missing setting or credential binding). A repository is its host and path or, without a known page, its flake reference, either way without ref, rev and subdirectory, so all built-in skills share one group (`source` in `GET /api/knowledge/skills`). A row opens to what its heading doesn't say of the origin (the subdirectory and a branch or tag), its locked rev and update verdict, the settings form, and a "Details" link to the skill's page, `/skills?name=<name>` (a query parameter, since the frontend is a static export); several rows can be open at once. Like a turn, loading the list starts the builds of new keys and waits a few seconds for the builder to say which it already has, so the first list after a restart already has the descriptions and icons. That page is the same for local, shared and overridden skills: the skill's icon and description with badges (off, overridden, needs configuration, credential not bound), the build (state, the short build key, the built commands with the domains they declare, and for a failed or unavailable build the end of the log), the settings form ([skill-flakes.md](skill-flakes.md#skillsconfigjson)), the origin and locked rev with the update verdict, and the `SKILL.md` the build read. A skill with a directory in the repo (a local skill's own, or `skills/<name>/` with an override's files) links to it as "Files". The page reads `GET /api/knowledge/skills/<name>`, which answers 404 for a name `skills/flake.nix` does not list. Opening it starts the build of a key that has none yet, and the page follows a running build. A failed build has a Retry button (`POST /api/knowledge/skills/<name>/build/retry`), which builds the same key again; anything but a failed build answers 409. The Knowledge browser only shows files: `skills/` links to the skill list, and a skill's directory (its own, or the override directory) to the skill's page. Without a usable `skills/flake.nix` (missing, or its lock missing or unreadable) the skill list says so, with the command that fixes it, and so does the Knowledge browser on the repo root and on `skills/`.
- **The catalog.** It never waits for a build, and it shows build state only for a skill that was never built, because it is part of the cached prompt prefix ([persistent-context.md](persistent-context.md#known-breaks)). The session profile keeps a re-keyed skill's previous commands if the session activated it ([sandbox.md](sandbox.md#skill-commands-on-path)).

## Updates

Skills can come from other repositories too: [sharing-skills.md](sharing-skills.md) covers consuming and publishing them, pinning or following, and Renovate for lock updates.

Every listed skill has an origin (`./<dir>` for a local skill, its flake reference otherwise) and, for a skill from elsewhere, the rev and date `skills/flake.lock` pins. Where the lock says enough, the origin links to its source: for a `github:` or `gitlab:` input the tree of the locked commit (with its subdirectory), for a `git+https` input the repository's root, since that URL may be any forge. A local skill, `git+ssh`, tarballs and indirect references show the reference as written. The link shows `host/owner/repo`, then the subdirectory and a branch or tag the reference names; the full reference is in the tooltip and copies with one click. An update check tells whether something newer is there, with one mechanism for both kinds:

- The builder runs `nix flake update <skill> --output-lock-file <tmp>` on a copy of `skills/` at `HEAD`, once per skill, and the server compares that skill's part of the resulting lock with the repo's (its node and the inputs nested under it).
- For a skill from elsewhere whose rev moved, the builder also fetches both revs and compares the skill's directory (`?dir=`) in them: the store paths of the two directories, copied under one name, are hashes of their contents. A new commit elsewhere in the repository moves the rev of every skill in it (each Carapace commit does for the bundled skills) and leaves the skill current, with no update to apply: its lock keeps the old rev until the skill itself changes. For a skill whose flake reads files outside its own directory in the same repository, the check misses changes to those files.
- **Update available:** a skill from elsewhere whose directory changed upstream, or one of whose own inputs moved, with the rev and date an update would lock. `nix flake update <name> --flake ./skills` takes it.
- **Outdated:** a local skill whose own inputs or `flake.lock` changed without `nix flake update <name> --flake ./skills`. The top-level lock copies a local skill's inputs once, so it goes stale silently otherwise.
- An input pinned to a rev or a tag never moves, so it never reports an update.
- `nixpkgs` and `carapace` are not checked: they are not skills.

The check runs whenever the `skills/` tree at `HEAD` differs from the one the last check covered (a push, a pull or a new lock; session and memory commits leave it alone), once a day, and on demand: the skill list (`/skills`) shows every skill with the last check's verdict (and, opened, its origin and locked rev), and has a "Check for updates" button (`POST /api/knowledge/skills/updates/check`, then `GET /api/knowledge/skills`). The account menu's "Skills" entry shows how many skills have an update available; an outdated local skill does not count, since it has no Update button. While any is available, the closed menu shows a dot on the account button, as it does for a knowledge repo out of sync with its remote. Results live in the server's memory; a restart checks again. The agent sees the same in `read_skill` and `list_skills`, never in the skill catalog: the catalog is part of the cached prompt prefix, and a daily check must not change it.

An available update has an "Update" button, on the skill list and on the skill's page. The skill list also has "Update all": in a group's heading for that group's skills, and next to "Check for updates" for every skill with an update, without a confirmation (an update is a commit, and reverting it undoes it). All of them call `POST /api/knowledge/skills/updates/apply` with `{"names": [...]}`, so a batch is one commit and one rebuild. The server commits the lock from that check, but only the named skills' parts of it, grafted one after the other: `nix flake update` also re-locks other inputs on the way, and those stay as they were. One update runs at a time per knowledge repo: while one commits and pushes, another request gets a 409 at once instead of waiting (the builds run afterwards, outside that lock), and the list disables every Update button while its own request is out. While an update check runs, an update is refused the same way and the buttons wait: the check read `skills/` before the commit, and storing its result would offer the update again. The commit is authored by the logged-in user and skips the sentinel, since the human acts. It is then pushed to the remote and built, as after a sandbox push. The check knows what the commit did: the updated skills are current from then on, and the check covers the commit's `skills/` tree, so the push starts no new check and the other available updates can still be applied. Until a skill's new build is done, its row and its page show "Building…" instead of a verdict, and follow the build. If `skills/` changed since the check, or `skills/flake.lock` changes while committing, nothing is committed and the button reports why.

## Installing and uninstalling

The skill list (`/skills`) has an "Install skill" button: a flake reference (or a forge URL, below) and the attribute name, then a review of what the skill brings, then Install. Like an [update](#updates), it is a dry run on the builder followed by a commit as the logged-in user:

- **Preview.** `POST /api/knowledge/skills/install/preview` with `{"ref": "<flake reference>", "name": "<attribute>"}`. The builder edits a copy of `skills/` at `HEAD` with [flake-edit](https://github.com/a-kenji/flake-edit): it adds the input with `inputs.nixpkgs.follows` and `inputs.carapace.follows` (Nix only warns about a follows for an input the skill lacks) and locks it, then evaluates the new skill's `passthru.carapace` and builds its skill directory to read `SKILL.md` ([builder.md](builder.md#install-and-uninstall-dry-runs)). The answer carries an id and what the review shows: the description and icon, the commands with the domains and credential slots each needs for the settings' defaults (or the settings without a default they depend on), the credential slots, the settings and `SKILL.md`. A fetch, lock or evaluation that fails answers 422 with the end of the log, which the dialog shows as it is.
- **The name.** The attribute is the skill's name everywhere ([skill-flakes.md](skill-flakes.md#the-skills-flake)). The dialog suggests the last segment of `?dir=`, else the repository's name, and the user can change it. A name `skills/flake.nix` already has, `nixpkgs` and `carapace` included, is refused (409); nothing is renamed for you.
- **Commit.** `POST /api/knowledge/skills/previews/<id>/commit` commits what the dry run wrote; the browser never sends `flake.nix` or a lock. The server keeps the latest preview of each knowledge repo in memory: a newer one replaces it, the commit uses it up, and a restart forgets it, so the user previews again. If `skills/` changed since the preview, nothing is committed (409). As for an update, the commit is the user's and skips the sentinel, is pushed and built, and runs one at a time with updates (409 while another runs).
- **Off until configured.** A skill with a setting that has no default fails to evaluate until the setting has a value, which would show as a broken skill. Such a skill is installed with `"enable": false` in `skills/config.json`, and the list opens its settings form. Unbound credential slots don't turn it off: the skill says "Credential not bound" until they are bound.
- **Uninstall,** on the list and the skill's page, for a skill from elsewhere. `POST /api/knowledge/skills/<name>/uninstall/preview` runs `flake-edit remove` and locks on the builder. A skill with an [override](sharing-skills.md#overriding-a-shared-skill) answers 409 before that, and the UI says so instead of asking to confirm: flake-edit edits inputs, not the Nix code of `overrides`, and an `overrides.<name>` left without its input fails every skill. Remove the override in `skills/flake.nix` first. The dry run also evaluates the flake far enough to catch such an override for a skill whose build doesn't say yet. The confirmation lists what goes, and the commit removes the input, the skill's entry in `skills/config.json` and `skills/<name>/` with an override's files. A local skill answers 409: its directory is the skill, and deleting it is a change to make in the repo.
- **A browser session only.** Previews and commits refuse API keys: one with `knowledge:write` that a skill hands the agent in a sandbox would otherwise let the agent list a skill without the sentinel seeing it.

The field also takes the URL of a repository or folder on a forge, converted in the browser (the API takes flake references only), and shows the flake reference it sends. A repository's URL is the flake at its root; a path after it is the folder, either in the forge's view form or appended directly for the default branch (`github.com/o/r/skills/weather`), and a trailing `flake.nix` is its folder. GitHub `github.com/o/r[/tree|blob/<ref>]/<path>` becomes `github:o/r[/<ref>]?dir=<path>`, GitLab `…/-/tree|blob/<ref>/<path>` becomes `gitlab:` (with `?host=` for a self-hosted GitLab; a project in a subgroup needs this form, since otherwise the path counts as the folder), and any other host becomes `git+https://<host>/o/r?dir=<path>`, with `ref=<branch>`, `ref=refs/tags/<tag>` or `rev=<commit>` from Gitea's and Forgejo's `…/src/branch|tag|commit/<name>/<path>`. `main` and `master` are left out, so the skill follows the default branch, as for [origin links](#updates); a ref is taken to be one path segment. Anything else, a tarball URL included, is sent as typed.

## How you discover skills in catalogs

The skill list has a **Discover** tab next to the installed skills: the skills of catalogs, to install with one click. A catalog is a flake reference to a skills flake, a flake whose outputs come from `carapace.lib.skillsFlake` ([skill-flakes.md](skill-flakes.md#the-skills-flake)), so every knowledge repo's `skills/` is one. There is no catalog format and no extra flake output.

- **Which catalogs.** Carapace's own, `github:thiesgerken/carapace?dir=src/carapace/assets/skills` on `main`, always: it is not in any file and cannot be removed. Then those `skills/catalogs.json` lists, a JSON array of flake references (`["github:alice/knowledge?dir=skills"]`). A file that is not such an array is reported on the tab, and only Carapace's catalog shows. The tab adds and removes catalogs with one commit each as the logged-in user (`POST /api/knowledge/skills/catalogs` with `{"ref": "..."}`, and `DELETE /api/knowledge/skills/catalogs?ref=...`), from a browser session only, as for installs. Its field takes forge URLs like the install dialog ([Installing and uninstalling](#installing-and-uninstalling)): a repository's URL names the flake at its root, and a path after it the folder that holds it, with the forge's branch form or without (`https://github.com/alice/knowledge/skills` becomes `github:alice/knowledge?dir=skills`). A reference to a local path is refused, and one whose folder has no `flake.nix` says what a catalog is.
- **What a catalog lists.** The builder resolves the catalog's reference with `nix flake metadata` in a throwaway store and reads its `flake.lock`: every root input except `nixpkgs` and `carapace` is a skill, as for your own `skills/`. Each skill's description and icon come from its package's `passthru.carapace` (`packages.<system>.<name>`), which needs none of your configuration and exists in every helper version ([builder.md](builder.md#catalogs)). A catalog that cannot be fetched, locked or read shows the reason in its heading. A skill whose package does not evaluate keeps its row with a warning, and Install stays available: the preview says whether it installs.
- **What Install installs.** A skill in the catalog's own repository (a `path:./weather` input) installs from the catalog's reference with the skill's directory, so it follows the catalog's branch or tag: catalog `github:alice/knowledge/dev?dir=skills` gives `github:alice/knowledge/dev?dir=skills/weather`. A skill the catalog takes from elsewhere installs from the reference the catalog's lock has for it, and its row says "from" that repository. The catalog's overrides of a skill don't come along; they belong to the catalog's own repo. Install opens the install dialog with the reference and the name filled in, so the review and the commit are the same as for a pasted reference.
- **Installed.** A row whose repository (host, owner and repository, ignoring case) and directory match a skill `skills/flake.nix` lists says "Installed", with that skill's name in the tooltip, whatever branch, tag or rev either names. Skills that two catalogs list show in both.
- **Freshness.** The server keeps what it read of each catalog in memory, with the catalog's locked URL: reading a catalog again resolves it, and evaluates its skills only when it moved or one of them failed last time (a failed fetch may have been passing). Catalogs are read once a day, with the tab's Refresh button (`POST /api/knowledge/skills/catalogs/refresh`, then poll `GET /api/knowledge/skills/catalogs`), when a catalog is added, and after a restart when the tab is first opened.

To share your skills, nothing else is needed: anyone who can read your knowledge repo adds `github:<you>/<repo>?dir=skills` (or the URL of its `skills` folder) as a catalog ([sharing-skills.md](sharing-skills.md#publishing-a-skill)).

## Reading a skill as a security event

A `read_skill` call is not reviewed and lands in the action log like any other tool call, so the sentinel knows which skill the agent has in mind when the next boundary request arrives. Reading grants nothing.

A successful read also puts its whole result into the action log: exactly what the agent got, the `SKILL.md` first, then where the skill comes from, its commands and files. So the sentinel knows the skill as the agent does, without reading it itself, and a rule in the `SKILL.md` for the sentinel applies from the next evaluation on. Put such rules in a section of their own, by convention `## For the sentinel` (the bundled `matrix` skill has one: escalate every `matrix-tx` call). They reach the sentinel only once the agent has read the skill, which it does before it uses the skill's commands. A compaction of the sentinel's conversation does not lose them: the next evaluation gets the latest read of each skill again ([security.md](security.md#action-log)).

The sentinel can also read skill files directly (via its `list_skill_files` and `read_skill_file` tools, served by the builder from the skill directory of the build at `HEAD`, or of the skill's last succeeded build while the current one runs) to understand what a skill's command will actually do, and which other skills a skill builds on. A skill that relies on another one for access (e.g. repo access through a gitea skill) should say so in its `SKILL.md`, ideally already in the `description`.

## Self-improvement

The agent can create new skills by writing files to `/workspace/skills/` in the sandbox (`SKILL.md`, a flake, and the sources of its commands), listing the skill in `skills/flake.nix`, and then committing and pushing them via Git.

The workflow for the agent to create a skill via chat:

1. User asks for a new skill (or the agent proposes one)
2. Agent plans the skill (`SKILL.md`, a flake, and for commands their sources)
3. Agent writes the files in the sandbox at `/workspace/skills/<skill-name>/`, adds the skill's input to `skills/flake.nix` and runs `nix flake lock ./skills`
4. Agent builds the skill in the sandbox and tests commands that don't need `cgate` (`nix shell path:./skills/<name> -c <command>`)
5. Agent commits and pushes via Git (the skill, `skills/flake.nix` and its lock); the sentinel evaluates the push via the pre-receive hook
6. On approval, the skill is persisted in the workspace repository and the builder builds it. `read_skill` activates it in the calling session, and new sessions list it in their catalog.
7. Agent tests [commands that need `cgate`](skill-flakes.md#developing-a-skill) once the build is ready and the required settings and credential bindings are in place.

A built-in `create-skill` skill is seeded into every new knowledge repo to guide the agent through this process; like any skill, the agent can use it once `skills/flake.nix` lists it ([Bundled skills](#bundled-skills)).

## Bundled skills

Every new knowledge repo lists them in its seeded `skills/flake.nix`, as inputs on Carapace's `main` branch: nothing is copied ([skill-flakes.md](skill-flakes.md#the-skills-flake)). The seeded `skills/config.json` turns off `carapace-api`, `ferret`, `matrix` and `web`, which need an endpoint, a key or a login first ([settings and credential slots](skill-flakes.md#skillsconfigjson)):

| Skill          | Purpose                                                                        |
| -------------- | ------------------------------------------------------------------------------ |
| `artifacts`    | Build self-contained HTML reports, dashboards, and local tools; [workflow](artifacts.md). |
| `carapace-api` | Manage the user's own sessions, automations and settings over the [REST API](auth.md#scripting-with-the-http-api) with an API key of the user's: its `carapace` command is [restish](https://rest.sh), with one subcommand per operation of the instance's OpenAPI schema. Refuses a key that may approve or administer; the sentinel escalates messages to other sessions and changes to automations and settings. Off by default; [setup](../src/carapace/assets/skills/carapace-api/SETUP.md). |
| `carapace-docs` | Answer questions about carapace using a short overview and a topic index of the [documentation](https://thiesgerken.github.io/carapace/). |
| `create-skill` | Write and refine skills.                                                       |
| `credentials`  | List, fetch, and use secrets from the vault.                                   |
| `ferret`       | Personal indexed-source discovery over MCP. Off by default; [setup](../src/carapace/assets/skills/ferret/SETUP.md). |
| `matrix`       | Read and send chat messages and emoji reactions as the user's Matrix account, bridged networks (WhatsApp, Signal, …) included. Two commands, `matrix-rx` reads and `matrix-tx` sends, so the sentinel tells them apart. No end-to-end encryption: encrypted rooms are listed but cannot be read or written. Off by default; needs Matrix Authentication Service, [setup](../src/carapace/assets/skills/matrix/SETUP.md). |
| `mermaid`      | Write Mermaid diagrams; the web UI renders ` ```mermaid ` fences as pictures.   |
| `web`          | Web search and page fetch. Off by default; bind its `BRAVE_API_KEY` slot to a Brave Search API key in `skills/config.json` and remove its `"enable": false`. |
| `wikipedia`    | Wikipedia search and article fetch.                                            |

All of them are [skill flakes](skill-flakes.md); `artifacts`, `carapace-docs`, `create-skill`, `credentials` and `mermaid` carry only instructions. In a knowledge repo they follow the Carapace helpers that `skills/flake.lock` pins. Examples of the helpers live in [`nix/skills/examples`](../nix/skills/examples).

To turn on `carapace-api`, `ferret`, `matrix` or `web`, give it its settings and credential bindings in `skills/config.json` and remove its `"enable": false`, push, and start a new session. To change its description, instructions or files, [override](sharing-skills.md#overriding-a-shared-skill) it in `skills/flake.nix`. For anything beyond that, copy its directory from the Carapace repo into `skills/` and point its input at `path:./<name>`; it is then a local skill like any other. Bootstrap writes `skills/flake.nix`, its lock and `config.json` only into a new repo, and never overwrites them, not even with `reset-assets`.
