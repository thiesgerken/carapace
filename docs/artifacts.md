# Artifacts

Artifacts are HTML pages stored in the user's knowledge repository at
`artifacts/<slug>/index.html`. The slug is the directory name; a directory without
`index.html` is not an artifact. Each page must be self-contained: everything is
inline (data: URIs, inline SVG/CSS/JS, or the allowed CDNs).
Changes use the normal sentinel-reviewed Git push workflow.

## Agent workflow

The agent writes `/workspace/artifacts/<slug>/index.html`, commits and pushes it,
then calls `show_artifact(slug)` to reference it in chat. Every push updates the
live knowledge view, every chat reference, and any existing shared link.
`show_artifact` only accepts slugs that exist in the server's knowledge working tree,
so the agent has to push first. Like every tool it runs without review: the push was already reviewed, and
showing sends nothing out. `send_file` refuses paths under `artifacts/` and points the
agent to `show_artifact`.
See the bundled [artifacts skill](../src/carapace/assets/skills/artifacts/SKILL.md)
for the authoring contract and checks. The sandbox ships no browser, so inspect
the rendered page's narrow layout, light/dark appearance, and keyboard controls
yourself.

## Browsing and chat references

The knowledge browser marks artifact directories with the artifact icon (lucide
`AppWindow`, the same one the chat, the session inspector and the viewer use) and uses
`index.html`'s `<title>` as their label beside the slug. Only the artifact's
`index.html` renders in a sandboxed iframe, with controls to inspect its source or
open it in a new tab. Other HTML files browse normally. The normal knowledge
download remains available.

A `show_artifact` call is an artifact reference: a plain tool call and result in
the session's events that name the slug, with no copy of the page. The chat never
shows a snapshot of an artifact. Every reference loads the artifact's current title
from the knowledge browse route and, when expanded, renders `GET /api/artifacts/<slug>`
with the live `ArtifactToolbar`. The live route sends `Cache-Control: no-cache`, so a
reload revalidates instead of showing a cached revision. Opaque-origin subresource
requests do not carry the app's `SameSite=Lax` session cookie, so the page must be
self-contained.

The first reference and later updates (“Artifact updated”) start collapsed outside tool-activity groups. Even the first reference here shows the monthly trend added later:

<a href="assets/screenshots/live-dashboard.png" aria-label="Live dashboard and session artifacts (full size)">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/screenshots/live-dashboard-dark.png">
  <img src="assets/screenshots/live-dashboard.png" alt="The original Q3 sales reference expanded with the latest monthly trend. Content lists the current dashboard and the struck-through sales-draft beside it." width="1000">
</picture>
</a>

When a new reference arrives, all references to that slug in the open chat reload their titles and previews. Changes pushed without a new reference show on the next page load. A renamed or deleted artifact shows its slug and “no longer exists” instead of a preview or link.

`send_file` copies a sandbox file into the session as a sent file, which keeps the
content it had when sent. Sent HTML files render their inline snapshot without a
live-view link. Older sessions that sent an artifact's `index.html` this way keep it
as such an ordinary sent file.

Opening an artifact directory or its `index.html` shows the live artifact directly.
Inline views offer full screen. The sidebar-free `/artifacts?slug=<slug>` viewer adds knowledge and back navigation instead. The query parameter keeps the page compatible with static export. The toolbar falls back to the slug if there is no title. The artifact listing shows a shared badge from owner-scoped metadata, without exposing tokens.

The live toolbar links to the session that created the artifact and, when different,
the session that last updated it. These references come from the oldest and newest
commits touching `artifacts/<slug>/index.html` with a `carapace-session: <id>` trailer,
not from a database field. Commits without that trailer do not change the references.
Titles resolve only for sessions owned by the viewer; missing, deleted, foreign, or
untitled sessions show their recorded ID without a link. Uncommitted artifacts have
no session references. History is read once per artifact view, not for listing rows.

## Session artifacts

The **Content** tab of the chat's inspector has an **Artifacts** section below **Memory** that lists the
session artifacts: the artifacts whose `index.html` this session changed through its own
commits. Referencing an artifact with `show_artifact` doesn't make it a session artifact.
**New** means this session created the artifact. The time shown is when this session last changed it.
Each live entry links to `/artifacts?slug=<slug>`. Deletion keeps the entry but removes its link: the session still changed it. A rename counts as deleting the old slug and creating the new one. The section is hidden while the list is empty.

`GET /api/sessions/<session_id>/artifacts` computes the list on every call from one
`git log --no-renames --name-status` over `artifacts/`, narrowed with `--grep` and then
matched exactly on the `carapace-session: <id>` trailer. Nothing is cached or recorded at
push time. The section loads it when it opens and again after every finished turn.

## Rendering policy

`GET /api/artifacts/<slug>` serves only `artifacts/<slug>/index.html`.
Authentication and knowledge read access are required. Invalid slug segments,
escaping symlinks, and `.git` paths return 404. Sent HTML files use
`GET /api/sessions/<session_id>/files/<file_id>?artifact=1`, with the normal session
ownership check.

Both rendering paths set the real MIME type, `X-Content-Type-Options: nosniff`, and
the same `Content-Security-Policy`:

```text
sandbox allow-scripts; default-src 'none';
script-src 'unsafe-inline' https://cdnjs.cloudflare.com https://cdn.jsdelivr.net/npm/;
style-src 'unsafe-inline' https://fonts.googleapis.com;
font-src https://fonts.gstatic.com; img-src data: blob:;
connect-src 'none'; form-action 'none'; frame-ancestors 'self'
```

The iframe also has `sandbox="allow-scripts"`. The response header applies the
sandbox even when the page is opened directly. Without `allow-same-origin`, scripts
cannot read application cookies or the parent document. Fetch/XHR/WebSocket,
external images, and form submissions are blocked. Theme selection uses the artifact's own
`prefers-color-scheme` rules; the app does not pass its theme into the frame.

Embedded in the web UI, an artifact cannot navigate its frame to another site. The
web UI's own policy ([security.md](security.md#web-ui-content-security-policy))
has `frame-src 'self'`, which browsers also apply when the framed page navigates
itself. They block a script, a meta refresh and a clicked link alike, before a
request goes out. External links inside an embedded artifact therefore do not work.

Opened directly or through its public link, an artifact has no such parent: its
script can navigate the tab to an external URL, including automatically when the
page is viewed. Sandboxed documents may navigate themselves, and the artifact's own
CSP does not govern that. A URL carrying private data embedded in the artifact can
therefore leak that data without a click, outside the sandbox egress proxy.

When a push touches `artifacts/`, the sentinel's push evaluation includes a notice
to treat external navigation carrying embedded private data as exfiltration.
Deletions count as touched paths too. This review is best effort against
obfuscated code; it does not prevent document navigation.

## Sharing

Every view of a knowledge artifact (the full-screen viewer, the knowledge browser
and `show_artifact` in the chat) has a **Share publicly** switch in its toolbar.
Enabling it asks for confirmation that anyone with the link can see the page,
including future agent changes. While sharing is on, the view shows the public link and a copy action.
Sharing is controlled by the authenticated user, not by files in the knowledge
repository.

Sharing state lives in the database, keyed by owner and slug. A row is created on
the first enable action. Enabling an already-shared artifact preserves its token
and sharing timestamp. Disabling clears the token immediately; enabling after
that issues a new token, and old links stay invalid. Share tokens are never stored
in the repo or provided to the agent.

Management endpoints require a browser cookie session. API keys are rejected,
even with `knowledge:write`, because the agent can hold a scoped API key and must
not be able to publish artifacts or read share tokens.

- `GET /api/artifacts/<slug>/share` returns the current URL and sharing timestamp,
  or null values while sharing is off.
- `PUT /api/artifacts/<slug>/share` enables sharing and returns its URL.
- `DELETE /api/artifacts/<slug>/share` disables sharing, even if the artifact was
  deleted or renamed.

The API returns the public path relative to the backend origin. The UI resolves
it against that origin to display and copy an absolute URL.

`GET /api/public/a/<token>` requires no login and serves only the resolved owner's
`artifacts/<slug>/index.html`. It reuses the authenticated renderer's confinement
checks and unchanged CSP headers, with `Referrer-Policy: no-referrer` and
`Cache-Control: no-store`. Unknown or revoked tokens, missing artifacts, and
escaping paths all return the same 404 response. There are no asset paths.

The route is under `/api` so existing production routing sends it to the backend.
The Helm HTTPRoute sends `/api` to the server and other paths to static frontend
nginx; a top-level `/a/...` URL would reach the static server instead.

Shared links serve the current knowledge working tree, like chat references.
Renaming or deleting the directory makes its link return 404; the link does not
follow renames. A push touching a currently shared artifact adds a notice to the
sentinel context that the artifact is publicly reachable without authentication
and the change is a publication. Only the shared artifacts actually touched are
named, including deletions and renames (a push that touches more than 1000 artifacts
counts as touching all of them). The sentinel receives slugs, not tokens.
YOLO mode bypasses this review like other push evaluation.

## Size limit

The Git pre-receive hook totals the uncompressed blob sizes under each
`artifacts/<slug>/` directory in the incoming tree, including nested assets. Each
directory may contain at most **10 MiB (10,485,760 bytes)**. Larger directories are
rejected before their push is sent to the sentinel, with an error naming the
artifact. Different artifact directories have separate limits.
