# Sharing skills

A skill is a flake in a directory, so any repository can hold one and any knowledge repo can list it: a skill from a family member's knowledge repo, from a public collection, or one you publish yourself. This guide covers consuming a skill from elsewhere, overriding it for your repo, choosing between pinning and following, publishing a skill so others can use it, and letting Renovate keep the locks current. The formats it relies on are in [skill-flakes.md](skill-flakes.md); how Carapace builds, lists and updates skills is in [skills.md](skills.md).

## Consuming a skill

Say Alice keeps a `weather` skill in her knowledge repo `github.com/alice/knowledge`, under `skills/weather`. If you add her repo as a catalog (the **Discover** tab, [skills.md](skills.md#how-you-discover-skills-in-catalogs)), her skills are listed there with an Install button each. Otherwise the quickest way is "Install skill" on the skill list in the web UI: paste `https://github.com/alice/knowledge/tree/main/skills/weather` (or `github:alice/knowledge?dir=skills/weather`), review what it declares and its `SKILL.md`, and install. That writes the input below, locks it and commits both, as you ([skills.md](skills.md#installing-and-uninstalling)). By hand, list it in your `skills/flake.nix` like the bundled skills:

```nix
inputs = {
  # …nixpkgs, carapace and your other skills…
  weather = {
    url = "github:alice/knowledge?dir=skills/weather";
    inputs.nixpkgs.follows = "nixpkgs";
    inputs.carapace.follows = "carapace";
  };
};
```

- **The attribute is the name.** `weather` is what the catalog, `read_skill` and `skills/config.json` call it, whatever its `mkSkill` name says. Pick another attribute if it collides with one of yours.
- **Always write both `follows`.** The skill then builds with your `nixpkgs` and your Carapace helpers, the ones every other skill uses, and `nix flake update carapace --flake ./skills` moves them for all. Its other inputs (a Python or npm toolchain, say) come from its own `flake.lock`.
- **Any flake reference works:** `github:`, `gitlab:`, `git+https://…`, `sourcehut:`, with `?dir=` for a skill in a subdirectory. A private repository works on the host of your knowledge remote ([private repositories](#private-repositories)).

Then lock and push, and configure the skill if it declares settings or credential slots:

```sh
nix flake lock ./skills
```

```json
{
  "weather": {
    "settings": { "CITY": "Hamburg" },
    "credentials": { "WEATHER_TOKEN": "personal/weather-token" }
  }
}
```

`read_skill weather` shows what the skill declares, unbound slots included (with the line to add), and a required setting without a value fails the build with its name (see [settings](skill-flakes.md#settings) and [credential slots](skill-flakes.md#credential-slots)). Commit `skills/flake.nix`, `skills/flake.lock` and `skills/config.json` together. Pushed from a sandbox, the sentinel reviews the change, with one line per changed `flake.lock` input ([security.md](security.md#git-push-evaluation)); the builder builds the skill after the push, and new sessions list it.

The skill's commands ask for what they need when they run, reviewed like any other request. Reading its `SKILL.md` and its flake before listing it is still worth it: a skill's instructions reach the agent, and its commands run in your sandboxes.

To adjust a consumed skill for your repo, [override it](#overriding-a-shared-skill). Only for deeper changes copy its directory into your `skills/`, point its input at `path:./<dir>`, and lock again: it is then a local skill, and no longer updates from upstream.

## Overriding a shared skill

A shared skill carries instructions that fit everyone who uses it, but each repo knows things the skill can't: account-specific IDs, folder names, who "the user" is. `skillsFlake` takes `overrides`, one function per skill attribute that gets the skill's package and returns the one to use. Every package has the standard `.override` (as in nixpkgs), which calls `mkSkill` again with changed arguments; `old` holds all of them, the defaults included:

```nix
outputs =
  { carapace, ... }@inputs:
  carapace.lib.skillsFlake {
    inherit inputs;
    config = ./config.json;
    overrides.photos = skill: skill.override (old: {
      description = old.description + " Also covers the family's shared albums.";
      instructions = old.instructions + "\n" + builtins.readFile ./photos/household.md;
      extraFiles."albums.md" = ./photos/albums.md;
    });
  };
```

- **Append or replace, as you write it:** `old.instructions + …` appends, a new value replaces. There is no separator or heading convention; the example's `"\n"` keeps the appended text in a paragraph of its own.
- **Any `mkSkill` argument:** `description`, `instructions`, `extraFiles`, setting defaults, `needs`. `extraFiles` adds files next to the skill's own (`albums.md` above, which the added instructions can point to); a path the skill already has fails the evaluation, so an override adds files and never shadows them.
- **Keep the texts in `skills/<attribute>/`** (`skills/photos/` above). The builder gets that directory with the skill, and its build key covers it, so editing a text rebuilds just that skill; it needs no `flake.nix`, since only inputs are skills. They are pinned by your repo's own commit, so nothing more is locked. A file elsewhere in `skills/` is not part of the skill's build, which then fails: Nix names the path as missing in the builder's copy, and the builder adds where such files belong.
- **An override of an attribute that is not a skill input** fails the evaluation, so a typo or a removed input does not go unnoticed.
- **The result is what everyone sees:** the agent's catalog and `read_skill` show the overridden description and instructions, and the sandbox gets the same skill directory. The skill list and the skill's page in the web UI mark the skill as overridden.

Settings are the other way to adjust a shared skill, but they reach its commands as environment variables, not the agent's prompt. What the agent should know belongs in an override.

## Private repositories

The builder fetches your skill inputs with the token of your [knowledge remote](git.md#authentication) (Settings → Account), for that remote's host only. A skill in a private repository on the same forge as your knowledge repo therefore needs no further setup, as long as that token can read it:

- **Write the input for your knowledge remote's host, over HTTPS:** `git+https://git.example.org/alice/knowledge?dir=skills/weather` works on any forge, `github:alice/knowledge?dir=skills/weather` when the host is `github.com`. For `gitlab:` and `sourcehut:` references the builder does not use the token; write those as `git+https://`. Inputs from other hosts are fetched without credentials, so they must be public.
- **Sharing goes through the forge:** Alice gives Bob read access to her repository (as a collaborator, or through a team or organization), and Bob's token can read it from then on. Carapace has no setting for it.
- **A forge in your LAN,** a self-hosted Gitea for example, is blocked by the builder's egress policy on Kubernetes. List its address in `builder.egress.allowedCidrs` ([egress](builder.md#egress-on-kubernetes)).
- **Lock where you can read the repository.** Sandboxes have no token, so `nix flake lock` fails there for a private input. On your machine git's own credentials cover `git+https` inputs, and `github:` inputs need `access-tokens = github.com=<token>` in your `nix.conf`. Carapace's update check, its "Update" button, "Install skill" and reading catalogs run on the builder, with your token.

How the builder hands the token to Nix, and that it never lands in a result, is in [builder.md](builder.md#fetch-credentials).

**Known limit: one store for all users.** Nix does not fetch what its store already has, and the builder keeps one store and one set of build results for everyone. A private input that one user's build fetched can serve another user's build without a fetch, and so without that user's token, if their lock names the same input with the same `narHash`. With the `narHash` a sandbox can also work out the source's store path and download it from the builder's cache. The `narHash` is in the committed lock of every repository that uses the input, so the bar is read access to such a lock, not access to the input: whoever can read your knowledge repo can use the private inputs it locks. A public repository that locks a private input publishes that access. A commit id alone is not enough: the builder refuses lock entries without a `narHash`. This is fine for a family instance, but it is no boundary between users who must not see each other's repositories.

**A failed build sticks.** Build results are stored per key, and the key does not say whose token fetched. If a user without access to the repository builds a key first, that failure is what everyone with the same key sees until someone retries the build on the skill's page.

## Pinning or following

The input URL decides what an update can move to:

| URL | Locks | Updates |
| --- | --- | --- |
| `github:alice/knowledge?dir=skills/weather` | the default branch's head | to its new head, once `skills/weather` changes |
| `github:alice/knowledge/dev?dir=skills/weather` | the `dev` branch's head | to its new head, once `skills/weather` changes |
| `github:alice/knowledge/weather-v2?dir=skills/weather` | the tag `weather-v2` | only if the tag is moved and `skills/weather` changes with it |
| `github:alice/knowledge/<40-hex rev>?dir=skills/weather` | that commit | never |

`skills/flake.lock` holds the exact commit either way, so a build never changes on its own. Following a branch only means that an update has somewhere to go: `nix flake update weather --flake ./skills`, Carapace's update check with its "Update" button ([skills.md](skills.md#updates)), or Renovate (below). A pinned input does not move (a tag only if its publisher moves it), so it reports no update; to move it, change the tag or rev in the URL and lock again.

Follow a branch for skills you trust to stay compatible, such as the bundled ones on Carapace's `main`. Pin to a tag when the publisher tags releases and you want to read the changes before taking them.

## Publishing a skill

Your knowledge repo's `skills/` is already a catalog: others add `github:<you>/<repo>?dir=skills` (or `https://github.com/<you>/<repo>/skills`) on their Discover tab and see every skill it lists, the ones you take from elsewhere included ([skills.md](skills.md#how-you-discover-skills-in-catalogs)). Put the skill in its own directory, in your knowledge repo or a repository of its own: `SKILL.md`, `flake.nix`, the committed `flake.lock`, and the code and its lock files if it has commands. [skill-flakes.md](skill-flakes.md) has the formats. A skill with only instructions is a flake of a few lines ([skills with only instructions](skill-flakes.md#skills-with-only-instructions)); one with commands uses `mkSkill` with `uvEnv`, `npmApp` or plain nixpkgs.

Keep everything instance-specific out of it, so it works in any knowledge repo:

- **Inputs named `nixpkgs` and `carapace`**, so consumers can make them follow theirs. Name other inputs as you like.
- **Settings for what differs per instance:** a server URL, a city, a default (`settings.<NAME>`). An MCP server whose address differs per instance takes it from a setting (`mcpCommands { urlSetting = "…"; }`).
- **Credential slots for secrets** (`credentials.<NAME> = { type = "secret" | "oauth"; … }`), never vault paths: a flake that names one fails to evaluate. Each consumer binds the slots to their own password-manager entries.
- **Descriptions on every setting and slot**, since that is what consumers read when they configure the skill, and a `SKILL.md` that says what it needs ("needs a weather API token in its `WEATHER_TOKEN` slot").
- **Instructions for everyone:** what only one repo knows (IDs, folder names, who the user is) goes into that repo's [override](#overriding-a-shared-skill), not into the shared `SKILL.md`.

Before publishing, build and run it the way a consumer will:

```sh
nix flake lock path:./skills/weather          # its own lock, committed with it
nix build path:./skills/weather#packages.x86_64-linux.default   # or aarch64-linux
```

Its own `flake.lock` pins the inputs that consumers do not override. If consumers should be able to pin, tag the commits you release (`weather-v2`, or `v2` in a repository of its own) and say so.

## Renovate on a knowledge repo

[Renovate](https://docs.renovatebot.com/) can propose lock updates as pull requests on the forge that holds your knowledge repo (the [upstream remote](git.md)), instead of Carapace's update check or a manual `nix flake update`. Its Nix manager is opt-in (in beta as of Renovate 45), and needs a Renovate that can run Nix. Whether a hosted Renovate app runs it depends on that app; a self-hosted Renovate with Nix available does. A `renovate.json` at the root of the knowledge repo:

```json
{
  "$schema": "https://docs.renovatebot.com/renovate-schema.json",
  "extends": ["config:recommended"],
  "nix": {
    "enabled": true,
    "managerFilePatterns": ["/^skills/flake\\.nix$/"]
  },
  "lockFileMaintenance": { "enabled": true }
}
```

- **Only `skills/flake.nix`:** the manager's default pattern matches every `flake.nix`, local skills' own included. Renovate would then update their locks too, which leaves the top-level lock [outdated](skills.md#updates); the pattern above keeps it to the skills flake. A local skill's own inputs are updated with `nix flake update --flake ./skills/<dir>` and then `nix flake update <name> --flake ./skills`.
- **What the PRs look like:** updates of single inputs in `skills/flake.lock`, and with `lockFileMaintenance` a scheduled PR that refreshes the whole lock (on Renovate's lock file maintenance schedule, never grouped with other updates). Only `skills/flake.lock` changes, so a PR is a list of moved inputs. Pinned inputs stay where they are, as above.
- **Who reviews what:** the sentinel reviews what a sandbox pushes, through the server. A Renovate PR is merged on the forge, by you, and never passes the sentinel: your review of the PR is the review, so read which inputs moved and to where, as you would read the sentinel's lines for a lock change.
- **Getting the merge into Carapace:** the server takes remote changes when it starts, when the user's Git remote settings change, or with "Pull" (or "Sync") for the knowledge remote in the web UI (`POST /api/git/pull`). The skills whose keys changed are built when something first asks for them (a new session, `read_skill`, the skill's page), and new sessions list them. A running session keeps its catalog until `/compact`.

Renovate and Carapace's own update check can run side by side: both look at the same lock, and whichever lands first leaves the other nothing to do.
