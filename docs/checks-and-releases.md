# Checks, CI and releases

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

Run them in Compose as described in [testing images locally](development.md#testing-images-locally). These are native ARM Linux builds, not x86 emulation. Only x86_64 Linux images are published. Non-Nix x64 users pull release images as described in the [quickstart](quickstart.md).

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
