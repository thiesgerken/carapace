# Skill flakes

## Writing your first skill

1. Create `skills/<name>/SKILL.md` in your knowledge repo. Put the [instructions](skills.md#skillmd-and-the-description) there and the description in `flake.nix` next to it.
2. Choose a flake. For **instructions only**, use the [notes example](#skills-with-only-instructions). For **commands**, start with [the command example](#the-flake), declare [what the commands need](#commands-and-what-they-need) and pick the helper for [Python](#python-with-uv), [Node](#node-with-npm) or [plain nixpkgs](#plain-nixpkgs).
3. Lock the skill with `nix flake lock path:./skills/<name>`. Add its directory to Git, list it in [the skills flake](#the-skills-flake) as `path:./<name>` and run `nix flake lock ./skills` from the repo root.
4. [Build the skill](#developing-a-skill) with `nix build path:./skills/<name>` in the sandbox. Test commands that don't need `cgate` locally. In the example, `nix shell path:./skills/weather -c weather-units` lists the units offline.
5. Commit and push the skill, `skills/flake.nix` and both locks. Check the [build](skills.md#building-skills) in **Skills**. For `weather`, [bind the `WEATHER_TOKEN` slot](#credential-slots) and test the command after the builder has built it. To make the skill available to others, see [Publishing a skill](sharing-skills.md#publishing-a-skill).

## How the builder uses the flake

Every skill is a Nix flake: `flake.nix` and `flake.lock` live in the skill directory next to its `SKILL.md`. The flake's package holds one wrapper per command and a reference to the skill directory. The Carapace builder builds it whenever the skill changes; the server reads `SKILL.md` from the build, and a session that activates the skill with `read_skill` gets its commands on `PATH` and the skill directory in its store. The knowledge repo lists its skills in [`skills/flake.nix`](#the-skills-flake); a skill directory that is not listed there is not a skill. A skill that only carries instructions is a [flake of a few lines](#skills-with-only-instructions).

The functions below come from the skills subflake of the Carapace repo, `github:thiesgerken/carapace?dir=nix/skills` ([`nix/skills/flake.nix`](../nix/skills/flake.nix)). It has only `nixpkgs` and the uv2nix stack as inputs, so a skill's `flake.lock` stays small. Three working examples live in [`nix/skills/examples`](../nix/skills/examples): uv, npm and plain nixpkgs. CI builds them against the helpers of the current checkout. The bundled skills with commands (`src/carapace/assets/skills`) are flakes too; CI builds them both against the commit their `flake.lock` pins and against the current helpers.

## The flake

```nix
{
  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.05";
    carapace = {
      url = "github:thiesgerken/carapace?dir=nix/skills";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  outputs =
    { nixpkgs, carapace, ... }:
    {
      packages = carapace.lib.forSkillSystems (
        system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
          skill = carapace.lib.skill pkgs;
          env = skill.uvEnv { root = ./.; };
        in
        {
          default = skill.mkSkill {
            name = "weather";
            description = "Current weather and forecasts. Use when the user asks about the weather.";
            src = ./.;
            credentials.WEATHER_TOKEN = {
              type = "secret";
              description = "A weather API token";
            };
            needs.domains = [ "api.example.com" ];
            commands = {
              weather = {
                exec = "${env}/bin/weather";
                description = "Current weather for a city";
              };
              weather-units = {
                exec = "${env}/bin/weather-units";
                description = "List the supported units, offline";
                needs = {
                  domains = [ ];
                  credentials = [ ];
                };
              };
            };
          };
        }
      );
    };
}
```

- Built standalone (`nix build path:<dir>`), a skill uses its own `flake.lock`. Built through [`skills/flake.nix`](#the-skills-flake), as the builder does, its `nixpkgs` and `carapace` follow the ones that file pins, so every skill of a repo shares them. `inputs.nixpkgs.follows` makes the Carapace helpers use the same `nixpkgs`.
- `carapace` pins a Carapace commit. The wrappers keep working when Carapace moves on. Helpers whose `mkSkill` takes no `src` build packages without `skillDir`, which the server cannot read: such a skill shows as failed until the pin moves.
- `flake.lock` must be committed and complete: the builder never writes locks. Run `nix flake lock` after changing inputs.
- Evaluation runs with import-from-derivation off, which all helpers support.
- `forSkillSystems` covers `x86_64-linux` and `aarch64-linux`, the architectures sandboxes run on.

## The skills flake

`skills/flake.nix` at the top of the knowledge repo is the only list of skills. Every input except `nixpkgs` and `carapace` is a skill, named by its attribute; a skill's `name` in `mkSkill` does not matter. A new knowledge repo gets one that lists every bundled skill; shortened, and with a local skill added, it looks like this:

```nix
{
  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.05";
    carapace = {
      url = "github:thiesgerken/carapace?dir=nix/skills";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    # A skill from elsewhere: bundled with Carapace, taken from its main branch.
    wikipedia = {
      url = "github:thiesgerken/carapace?dir=src/carapace/assets/skills/wikipedia";
      inputs.nixpkgs.follows = "nixpkgs";
      inputs.carapace.follows = "carapace";
    };

    # A local skill: the directory skills/notes.
    notes = {
      url = "path:./notes";
      inputs.nixpkgs.follows = "nixpkgs";
      inputs.carapace.follows = "carapace";
    };
  };

  # Every input but nixpkgs and carapace is a skill; config.json holds the values of their settings.
  outputs =
    { carapace, ... }@inputs:
    carapace.lib.skillsFlake {
      inherit inputs;
      config = ./config.json;
    };
}
```

- A local skill is a `path:./<dir>` input, a skill from elsewhere any flake reference (e.g. `github:someone/skill-weather`); [sharing-skills.md](sharing-skills.md) covers consuming, pinning and publishing one. Every skill follows `nixpkgs` and `carapace`, so the lock holds one of each, and `nix flake update carapace --flake ./skills` moves the helpers of every skill at once.
- The bundled skills come from Carapace's `main` branch, without a tag: every push to `main` is a release. The lock pins the commit they were last updated to; `nix flake update <name> --flake ./skills` brings one to the latest.
- `skillsFlake` exposes each skill's package as `packages.<system>.<name>` and its [manifest](#the-manifest) as `manifests.<system>.<name>`. The builder evaluates and builds every attribute on its own, from `skills/flake.nix`, its lock, `config.json`, the skill's own directory and `skills/<attribute>/` at `HEAD`. A skill's package and manifest read no other skill's flake, so one broken skill leaves the others built and usable.
- The server reads the list from `skills/flake.lock` (the root's inputs), never by evaluating Nix. Without `skills/flake.nix` or its lock the repo has no skills, and the skill list in the web UI says so.
- `overrides` adjusts a skill the repo takes from elsewhere, per attribute: `overrides.<attribute> = skill: skill.override (old: { … });` changes any `mkSkill` argument, such as the description, the instructions or added files. [sharing-skills.md](sharing-skills.md#overriding-a-shared-skill) shows how; an override of an attribute that is not a skill input fails the evaluation.

To add a skill from elsewhere, use "Install skill" on the skill list in the web UI, or remove one with its "Uninstall" ([skills.md](skills.md#installing-and-uninstalling)). By hand, add its input and lock: `nix flake lock ./skills`. A new skill directory must be tracked by Git first (`git add`), because `./skills` is a Git flake. After changing a local skill's inputs or its own `flake.lock`, run `nix flake update <name> --flake ./skills`: the top-level lock copies a local skill's inputs once and does not notice later changes. Editing a local skill's code or `SKILL.md` needs no new lock. Commit `skills/flake.lock` together with the change.

To turn a skill off, set `"enable": false` for it in `skills/config.json`, or remove its input and lock again. When you remove an input, remove the skill's entry from `config.json` too: the other skills keep working without it, but the server reports a leftover entry as a config error on the skill list and in `read_skill` and `list_skills`.

### `skills/config.json`

The values of the skills' [settings](#settings) and the bindings of their [credential slots](#credential-slots), per skill attribute, as JSON with sorted keys. A new knowledge repo gets one that turns off `carapace-api`, `ferret`, `matrix` and `web` until they are configured; without the file every skill takes its defaults.

```json
{
  "weather": { "settings": { "CITY": "Berlin" } },
  "web": { "enable": false }
}
```

`skillsFlake` reads it into the Nix module system, once per skill: a skill's manifest evaluates only its own options, `enable` (default `true`) and `settings.<NAME>` with the declared type, against its own entry, so it never reads another skill's flake. An entry for a skill the flake does not list (say, its input was removed and the entry forgotten) is ignored there, so the other skills keep working; the server reports it on the skill list and in `read_skill` and `list_skills`. A setting the skill does not declare fails only that skill, with the module system's message naming the option, and so does a value of the wrong type, and so does a required setting without a value: `skill weather: no value for its setting CITY; set it in skills/config.json`. A skill that is off needs no values.

A change to `config.json` re-evaluates every skill's manifest but builds nothing: the packages do not depend on it, so every instance of a skill runs the same build.

If a skill drops or renames a setting or credential slot, its old key in `config.json` can still fail the evaluation. Open **Settings** on the skill list or the skill's page. The form names each key the skill no longer declares. **Save** removes those keys, even if the skill is off. For a rename, enter the value or bind the new slot in the same form before saving; nothing is copied from the old key.

The skill pages edit it too ([skills.md](skills.md#building-skills)): a skill's page, and its "Settings" on the skill list, have a form with its declared settings (the default as the placeholder), its current values, its credential slots and an on/off switch. Both mark a skill that lacks a required value ("Needs configuration") or has an unbound slot ("Credential not bound"). Saving commits that skill's entry as the logged-in user, sorted and indented so the diff shows only what changed, and pushes it; the commit skips the sentinel, since the human acts. A save made from a form older than the current `config.json` is refused, not merged. The server checks a value against the declared type (`str`, `int`, `bool`, exactly as the Nix options take them) and a binding against `<backend>/<id>` before committing; anything else Nix rejects shows as the skill's evaluation error in the same form.

A slot is bound with a picker that searches the user's password manager on the server as one types (`GET /api/knowledge/credentials?q=…`, from 2 characters on; a shorter query answers `[]`, so no request returns the whole vault). It returns at most 20 hits, each with name, username, the host of its first URI, folder, entry type and backend where the backend has them, never a value. Only logins and entries without a type (a secrets file's) are offered: a slot's value is the entry's password, and an OAuth slot's refreshed state is written back to it, so a secure note, card, identity or SSH key would fail at its first use. The search is the backend's own: Bitwarden matches name, username and URIs, the secrets file key and name. A bound slot shows its entry as "name (username)" with the vault path underneath, looked up per path (`GET /api/knowledge/credentials/<vault path>`); a path that does not resolve (deleted, hidden, its backend down) shows as it is with a warning and stays bound, and so does one that resolves to an entry of another type than a login, with a warning that names the type. Typed text with a `/` can still be bound as a path as it is, for an entry the search doesn't surface. The two endpoints take a browser session, never an API key, and apply `expose`/`hide` ([credentials.md](credentials.md#exposure-controls)).

## Commands and what they need

`mkSkill { name, description, src, icon ? null, instructions ? <src/SKILL.md>, extraFiles ? { }, commands ? { }, needs ? { }, settings ? { }, credentials ? { } }` builds the package.

- `description` is the skill's line in the agent's catalog: what it does and when to use it. It is also the package's `meta.description`, so `nix search` lists a skills flake's skills with it.
- `icon` shows next to the skill's name in the web UI: in the skill list, on its page and on the `read_skill` card. It is one emoji (`icon = "🧭";`) or a [lucide](https://lucide.dev/icons) icon by name (`icon = "lucide:compass";`). The server checks only the form, exactly one grapheme or `lucide:` followed by lowercase letters, digits and dashes, and fails the build for anything else (Nix itself only checks for a string, since it cannot count graphemes). Whether a lucide name exists only the frontend knows, and it shows nothing for one it lacks. The bundled skills use lucide icons, which ship with the frontend that draws them. A shared skill had better use an emoji: lucide renames and drops icons now and then, and a `lucide:` name that is gone silently disappears. The icon is not in the catalog, so changing it never touches the cached prompt prefix ([persistent-context.md](persistent-context.md)).
- `src` is the skill directory, normally `./.`. The skill directory in the store is a copy of it with `SKILL.md` set to `instructions` and the `extraFiles` added, a derivation of its own that the package references, so the sandbox gets `SKILL.md`, scripts and references together with the commands.
- `instructions` default to the contents of `src/SKILL.md`, which holds only the instructions. Instructions that start with YAML frontmatter fail the evaluation. Rules for the sentinel go there too, in a section `## For the sentinel`: whenever the agent reads the skill, the sentinel gets the whole `read_skill` result, the instructions included ([skills.md](skills.md#reading-a-skill-as-a-security-event)).
- `extraFiles` maps paths relative to the skill directory to files (`{ "albums.md" = ./albums.md; }`). A path that `src` already has, or `SKILL.md`, fails the evaluation: added files never shadow the skill's own.

`mkSkill` is made with `lib.makeOverridable`, so every skill package has `.override`, which calls it again with changed arguments; `old` holds every argument, the defaults included ([sharing-skills.md](sharing-skills.md#overriding-a-shared-skill)).

Each command has:

- `exec`: what the wrapper runs, with the wrapper's arguments appended. It is shell words, not quoted for you: it gets word-split and expanded, which is what lets a store path carry fixed arguments (`"${pkgs.nodejs}/bin/node ${app}/src/main.mjs"`). A path with spaces needs its own quoting.
- `description`: one short line, shown to the agent.
- `needs` (optional): overrides the skill-wide `needs`, per kind. A command that sets `domains = [ ]` asks for no domains, whatever the default says.

`needs` declares what a command will want from outside the sandbox, skill-wide or per command, as an attribute set or as a function of the [settings](#settings) (`settings: { domains = [ "${settings.CITY}.weather.example" ]; }`). Any other key, an invalid variable name or a malformed tunnel fails the evaluation of the manifest:

- `domains`: host names, or `*.` plus a name of at least two labels.
- `credentials`: the skill's [credential slots](#credential-slots) the command gets, as a list of their names; every slot unless the skill-wide `needs` or the command says otherwise. A vault path here (the form `credentials.VAR = "<vault path>"`) fails the evaluation: vault paths belong in `skills/config.json`.
- `oauth`: the skill's OAuth slots the command uses, as a list of their names (every one by default). The command gets each as the vault path of its entry, no secret, and fetches the access token itself with `ccred get --access-token "$SLOT"`, as the MCP bridge does. A vault path here fails the evaluation.
- `tunnels`: `"host:port"` with an exact host name (not an IP address) and a port from 1 to 65535, for clients that do not speak HTTP. Requested with `cgate request --tunnel` and open when the command starts; see [sandbox.md](sandbox.md#tunnels).

A command with needs or a skill with settings gets a wrapper that first asks Carapace for itself by name, then runs the command:

```sh
gate="$(cgate request --store-path "/nix/store/…-skill-weather" --command weather)"
eval "$gate"
exec /nix/store/…-skill-env/bin/weather "$@"
```

The wrapper names no domain or credential: Carapace looks the command up in the [manifest](#the-manifest) of the installed build whose package is that store path, or else of the installed build that has a command of that name (so a package built in the workspace with `nix shell path:./skills/<name>` runs with the settings and needs of the committed version), has its needs reviewed and answers with the settings and credentials, which `cgate` prints as `export` lines (fetching the credentials with `ccred get`). So the package is the same for every instance, and only the manifest carries this instance's values. The sentinel decides once, with the whole `exec` in view. A denial, a failing `ccred` or a command that no built skill of this knowledge repo has (a new skill before its first push) stops the wrapper before the command runs, with the reason on stderr. Declarations are a batching hint and carry no trust; what a command was not declared to need still works and is reviewed when it is requested (see [Declaring needs up front](sandbox.md#declaring-needs-up-front-cgate)). A command without needs in a skill without settings gets a plain `exec` wrapper.

`cgate` and `ccred` come from the sandbox image, not from the skill. Their contract is documented in [sandbox.md](sandbox.md#cli-contract), and it is what keeps wrappers built against an older Carapace working.

### Settings

A skill declares the settings an instance gives it, each with a type (`str`, `int` or `bool`), a description and optionally a default:

```nix
mkSkill {
  name = "weather";
  src = ./.;
  settings = {
    CITY = { type = "str"; description = "The city to report on"; };
    UNITS = { type = "str"; description = "metric or imperial"; default = "metric"; };
  };
  needs = settings: { domains = [ "${settings.CITY}.weather.example" ]; };
  commands.weather = { exec = "${env}/bin/weather --units $UNITS"; description = "Current weather"; };
}
```

The values come from [`skills/config.json`](#skillsconfigjson). A setting without a default is required. Every command of the skill gets each setting as an environment variable of the same name, so names must be shell identifiers; numbers and booleans arrive in their JSON spelling (`443`, `true`). Settings are no secrets: a password or token belongs in a credential slot.

A command whose server's address is a setting takes its domain from it with `skill.urlHost`, the check [MCP servers](#mcp-servers) get for their URLs: it returns the host of an `https://<host name>[:port][/path]` URL and fails the evaluation for anything else (`http://`, userinfo such as `user@host`, an IP address), so a bad value in `config.json` is an error that names it instead of a junk domain:

```nix
mkSkill {
  name = "tracker";
  src = ./.;
  settings.TRACKER_URL = { type = "str"; description = "The tracker's base URL, https://<host>"; };
  credentials.TRACKER_TOKEN = { type = "secret"; description = "A tracker API token"; };
  needs = settings: { domains = [ (skill.urlHost settings.TRACKER_URL) ]; };
  commands.tracker = { exec = "${env}/bin/tracker --server $TRACKER_URL"; description = "Search and update tickets"; };
}
```

### Credential slots

A skill names the secrets it needs, never where they are stored:

```nix
credentials.WEATHER_TOKEN = { type = "secret"; description = "A weather API token"; };
credentials.CALENDAR = { type = "oauth"; description = "The calendar's OAuth entry"; };
```

A `secret` slot holds a value the command gets as is (a token, a key). An `oauth` slot names an [OAuth entry](#oauth): the command gets the entry's vault path and asks Carapace for a short-lived access token; the refresh token never enters the sandbox.

`skills/config.json` binds each slot to a password-manager entry, by the vault path `ccred get` takes:

```json
{ "weather": { "credentials": { "WEATHER_TOKEN": "personal/weather-token" } } }
```

A command that needs the slot gets the entry's value as an environment variable of the slot's name; slot and setting names share that namespace, so they must differ. `cgate` fetches the value with `ccred get` after the up-front review, so the credential is approved like any other the command declares. A slot without a binding fails nothing at evaluation: the skill stays listed and `read_skill` says how to bind it, and only the commands that need the slot are refused, with the same hint (`weather: credential slot WEATHER_TOKEN is not bound; bind it … in skills/config.json: {…}`). A binding that is not of the form `<backend>/<id>` fails the evaluation of that skill.

## The manifest

The builder evaluates each skill's manifest before it builds anything, and the server reads only that, never Nix:

```sh
nix eval --json 'path:skills#manifests.x86_64-linux.weather'
```

```json
{
  "enable": true,
  "name": "weather",
  "description": "Current weather and forecasts. Use when the user asks about the weather.",
  "icon": "lucide:cloud-sun",
  "overridden": false,
  "skillDir": "/nix/store/…-skill-weather-dir",
  "settings": { "CITY": "Berlin", "UNITS": "metric" },
  "credentials": {
    "WEATHER_TOKEN": { "type": "secret", "description": "A weather API token", "binding": "personal/weather-token" },
    "CALENDAR": { "type": "oauth", "description": "The calendar's OAuth entry", "binding": null }
  },
  "commands": {
    "weather": {
      "description": "Current weather for a city",
      "needs": {
        "domains": ["berlin.weather.example"],
        "credentials": { "WEATHER_TOKEN": "personal/weather-token" },
        "oauth": { "CALENDAR": null },
        "tunnels": []
      },
      "mcp": false
    }
  }
}
```

- `settings` are this instance's values, from `skills/config.json` or the declared defaults.
- `credentials` are the declared slots with their bindings from `skills/config.json`, `null` while unbound.
- `needs` is resolved for those values: the skill-wide default with the command's override applied, every kind present, and `credentials` and `oauth` mapping each slot the command needs to its binding (or `null`).
- `description` is the catalog line; `overridden` says whether `skills/flake.nix` adjusts the skill with an override, which the skill pages mark.
- `skillDir` is the store path of the skill directory. The builder builds it alone (`packages.<system>.<name>.skillDir`, which only copies files) and reads `SKILL.md` from it before the commands are built.
- `commands` has one entry per wrapper in `bin/`, under the same name. `mcp` is `true` for a command made by `mcpCommands`; `read_skill` lists its tools.
- A skill that `config.json` turns off has the manifest `{ "enable": false }`. It is not built, and Carapace treats it like a skill that is not listed.
- `skillsFlake` writes the manifest from what `mkSkill` declares in `passthru.carapace` (the settings, the credential slots, the commands) and `passthru.carapaceNeeds` (the needs for given setting values). Both sides come from the same helpers (every skill follows the skills flake's `carapace`), so the shape changes with them; the server reads the manifest of the helpers the repo pins.

## Skills with only instructions

A skill without commands still needs a flake, so that it is built and listed like any other:

```nix
{
  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.05";
    carapace = {
      url = "github:thiesgerken/carapace?dir=nix/skills";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  outputs =
    { nixpkgs, carapace, ... }:
    {
      packages = carapace.lib.forSkillSystems (system: {
        default = (carapace.lib.skill nixpkgs.legacyPackages.${system}).mkSkill {
          name = "notes";
          description = "Where and how the user keeps notes. Use when the user wants to write down or find a note.";
          src = ./.;
        };
      });
    };
}
```

Its package has an empty `bin/` and the reference to the skill directory. The bundled `artifacts`, `mermaid`, `create-skill` and `credentials` skills are built this way.

## MCP servers

An MCP server becomes a command like any other: `<server> --list-tools`, `<server> <tool> --help`, `<server> <tool> --flag value`. `mcpCommands` makes one command per attribute, for `mkSkill`'s `commands`:

```nix
default = skill.mkSkill {
  name = "tracker";
  credentials.NOTES_TOKEN = { type = "secret"; description = "The notes server's token"; };
  credentials.TRACKER_OAUTH = { type = "oauth"; description = "The tracker's OAuth entry"; };
  settings.WIKI_URL = { type = "str"; description = "The wiki's MCP endpoint"; };
  commands = skill.mcpCommands {
    tracker = {
      url = "https://mcp.example.com/mcp";
      oauth = "TRACKER_OAUTH";
      description = "Issues in the example tracker";
    };
    wiki = {
      urlSetting = "WIKI_URL";
      description = "This instance's wiki";
    };
    notes = {
      command = "${notesServer}/bin/notes-mcp --stdio";
      description = "Local notes, over stdio";
      needs.credentials = [ "NOTES_TOKEN" ];
    };
  };
};
```

- `url` (streamable HTTP, fixed), `urlSetting` (streamable HTTP, the value of one of the skill's [settings](#settings), so each instance points it at its own server) or `command` (a shell command that starts the server on stdio), exactly one. The URL must be `https://` with a host name: no `http://`, since tokens go along, and no user info or IP address, which the domain review cannot express. A mistake fails the evaluation, for `urlSetting` that of the manifest, naming the setting.
- For an HTTP server, `bearer` names a credential slot of the skill whose value is sent as `Authorization: Bearer`, and `oauth` names an OAuth slot (see below). At most one; neither applies to stdio, which takes its credentials as environment variables through `needs`.
- `needs` is derived from the server: the URL's host (for `urlSetting` from this instance's value), and the `bearer` or `oauth` slot. The skill-wide `needs` do not apply. A `needs` given here overrides the derived one per kind.

`read_skill` shows the agent each server's tools by running `<server> --list-tools` in the sandbox, reviewed like any call of the command; nothing is cached. The commands run the `mcp` bridge from the sandbox image, one connection per call; a server that keeps state between calls does not work. The bridge turns the tool's input schema into flags (see the [contract](sandbox.md#mcp)). `mcp --url …` also works directly in the sandbox, without a skill: the proxy then reviews the domain when the bridge connects.

### OAuth

An `oauth` slot is bound in `skills/config.json` to a vault entry whose password holds the OAuth state as a compact JSON object (in Bitwarden a login entry: Carapace writes the refreshed state back to its password field, which a secure note does not have):

```json
{"token_url":"https://issuer.example.com/oauth2/token","client_id":"...","client_secret":"...","refresh_token":"...","access_token":"...","expires_at":1750000000,"scope":"..."}
```

`token_url`, `client_id` and `refresh_token` are required; `client_secret` is left out for public clients, and Carapace fills in `access_token` and `expires_at`. Carapace refreshes the token when it is missing or about to expire, writes the result back (a rotated refresh token included), so the vault backend must support writes. The refresh token never enters the sandbox: the bridge asks for an access token with `ccred get --access-token`, and for a fresh one, once per `exec`, after the server answered `401`. Carapace refuses to hand out the entry itself, in any form.

The one-time authorization that produces the first refresh token (typically dynamic client registration, PKCE and a browser login) happens outside Carapace. `scripts/mcp_oauth_blob.py` assembles the object from its result.

## Python with uv

`uvEnv { root = ./.; overrides ? …; python ? pkgs.python3; }` builds a virtualenv from `pyproject.toml` and `uv.lock` with uv2nix, preferring wheels. Commands are the `[project.scripts]` entries in `${env}/bin`.

`uv.lock` does not record the build system of a Git dependency or a package that only ships an sdist. Name it in `overrides`, a pyproject-nix overlay:

```nix
env = skill.uvEnv {
  root = ./.;
  overrides = final: prev: {
    docopt = prev.docopt.overrideAttrs (old: {
      nativeBuildInputs = old.nativeBuildInputs ++ final.resolveBuildSystem { setuptools = [ ]; };
    });
  };
};
```

A build that fails with `No module named 'setuptools'` (or `hatchling`, `flit_core`, …) for one package needs such an entry.

## Node with npm

`npmApp { root = ./.; }` installs the dependencies from `package.json` and `package-lock.json`. It returns the skill directory with `node_modules` linked in, so a command is `"${pkgs.nodejs}/bin/node ${app}/src/main.mjs"`.

`node_modules` is its own derivation, built from the two lock files only. Editing the skill's code does not install the dependencies again.

## Plain nixpkgs

A command that only glues tools together needs no language package manager. nixpkgs pins every tool, and `exec` can point at any store path: a nixpkgs binary directly, or a script from `pkgs.writeShellApplication`, which puts its `runtimeInputs` on `PATH` and runs ShellCheck at build time.

```nix
pages = pkgs.writeShellApplication {
  name = "pdf-pages";
  runtimeInputs = [ pkgs.qpdf pkgs.jq ];
  text = ''qpdf --warning-exit-0 --json --json-key=pages "$1" | jq '.pages | length' '';
};
```

The commands are then `exec = "${pages}/bin/pdf-pages";` and `exec = "${pkgs.jq}/bin/jq";`. See the [`nix` example](../nix/skills/examples/nix).

## Developing a skill

`nix shell path:./skills/<name> -c <command>` builds a skill from the workspace and runs one of its commands. `path:` matters: inside the knowledge repo a plain `./skills/<name>` is a Git flake that only sees tracked files. After changing inputs, `nix flake lock path:./skills/<name>` writes the lock file to commit.

A wrapper that calls `cgate` gets its settings and needs from the committed skill. A new command like `weather` can only do that after the first push and build. Before pushing, test a command without `cgate` like `weather-units`, or run the program its `exec` names directly. The `cgate` request reports the workspace build's store path. The sentinel sees that path, but whether it matches what the builder built for the committed skill is not checked yet.
