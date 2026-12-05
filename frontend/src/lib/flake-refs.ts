// Forge URLs as flake references, for the fields that take a skill's source. The API takes flake references only:
// a pasted browser URL is converted here, and the field shows the result as the user types.

/** A branch reference names the default branch the way origin links treat it (skills.origin_link): no ref at all. */
const DEFAULT_BRANCHES = new Set(["main", "master"]);

/** A flake attribute that names a skill (`SkillName` on the server). */
const SKILL_NAME = /^[A-Za-z_][A-Za-z0-9_'-]*$/;

function withQuery(base: string, query: Record<string, string | null>): string {
  // `/` stays readable in `dir`, as Nix writes it.
  const parts = Object.entries(query).flatMap(([key, value]) => (value ? [`${key}=${encodeURIComponent(value).replaceAll("%2F", "/")}`] : []));
  return parts.length ? `${base}?${parts.join("&")}` : base;
}

function branch(ref: string | undefined): string | null {
  return ref && !DEFAULT_BRANCHES.has(ref) ? ref : null;
}

/** The URL of a browser-style input, `https://` optional; null for anything that is no web URL (a flake reference). */
function webUrl(input: string): URL | null {
  const withScheme = /^https?:\/\//.test(input) ? input : /^[^\s/:]+\.[^\s/:]+\//.test(input) ? `https://${input}` : null;
  if (!withScheme) return null;
  try {
    return new URL(withScheme);
  } catch {
    return null;
  }
}

/** A tarball or zip a flake reference may point at directly; such a URL is no repository. */
const ARCHIVE = /\.(zip|tgz|tar(\.\w+)?)$/;

/**
 * The flake reference a forge URL points at; anything unrecognized as it is, since it may already be one.
 *
 * A repository URL names the flake at its root; a path after it names the flake in that folder, with the forge's
 * branch form or without: `host/owner/repo/skills` is the folder `skills` on the default branch. GitHub becomes
 * `github:o/r[/<ref>][?dir=<path>]` (`…/tree/<ref>/<path>`), GitLab `gitlab:` (`…/-/tree/<ref>/<path>`, with `host=`
 * when self-hosted; a bare gitlab.com URL is all project, since groups nest), and any other host
 * `git+https://host/owner/repo[?ref=<ref>&dir=<path>]`, Gitea's and Forgejo's `…/src/branch/<ref>/<path>` included.
 * `main` and `master` are dropped, so the input follows the default branch. A ref is assumed to be one path segment.
 */
export function toFlakeRef(input: string): string {
  const trimmed = input.trim();
  const url = webUrl(trimmed);
  if (!url || ARCHIVE.test(url.pathname)) return trimmed;
  const segments = url.pathname.split("/").filter(Boolean).map(decodeURIComponent);
  const dir = (rest: string[]) => (rest.length ? rest.join("/") : null);
  const host = url.host.toLowerCase();

  const gitlabTree = segments.indexOf("-");
  if (gitlabTree >= 2 && segments[gitlabTree + 1] === "tree") {
    const project = segments.slice(0, gitlabTree);
    return gitlabRef(host, project, segments[gitlabTree + 2], dir(segments.slice(gitlabTree + 3)));
  }
  const [owner, repo, ...rest] = segments;
  if (!owner || !repo) return trimmed;
  if (host === "gitlab.com") return gitlabRef(host, segments, undefined, null);
  const name = repo.replace(/\.git$/, "");
  if (host === "github.com") {
    const [ref, path] = rest[0] === "tree" ? [branch(rest[1]), rest.slice(2)] : [null, rest];
    return withQuery(`github:${owner}/${name}${ref ? `/${ref}` : ""}`, { dir: dir(path) });
  }
  const [ref, path] = rest[0] === "src" && rest[1] === "branch" ? [branch(rest[2]), rest.slice(3)] : [null, rest];
  return withQuery(`git+${url.protocol}//${url.host}/${owner}/${name}`, { ref, dir: dir(path) });
}

function gitlabRef(host: string, project: string[], ref: string | undefined, dir: string | null): string {
  // A subgroup is written owner%2Fsubgroup in a gitlab: reference.
  const owner = project.slice(0, -1).join("%2F");
  const repo = project[project.length - 1].replace(/\.git$/, "");
  const kept = branch(ref);
  return withQuery(`gitlab:${owner}/${repo}${kept ? `/${kept}` : ""}`, { host: host === "gitlab.com" ? null : host, dir });
}

/**
 * The attribute name to suggest for a flake reference: the last segment of its `dir`, else the repository's name,
 * made a valid attribute. Null when there is nothing usable.
 */
export function defaultSkillName(ref: string): string | null {
  const [base, query = ""] = ref.trim().split("?", 2);
  const dir = new URLSearchParams(query).get("dir");
  const candidate = dir ? dir.split("/").filter(Boolean).pop() : repoName(base);
  if (!candidate) return null;
  const name = candidate.replace(/[^A-Za-z0-9_'-]/g, "-");
  return SKILL_NAME.test(name) ? name : null;
}

function repoName(base: string): string | undefined {
  const forge = /^(github|gitlab|sourcehut):([^/]+)\/([^/]+)/.exec(base);
  if (forge) return forge[3];
  // git+https://host/owner/repo.git and the like: the last path segment.
  const path = base.replace(/^[a-z+]+:(\/\/[^/]*)?/, "");
  return path.split("/").filter(Boolean).pop()?.replace(/\.git$/, "");
}
