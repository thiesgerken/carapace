import assert from "node:assert/strict";
import test from "node:test";
import { PathnameContext } from "next/dist/shared/lib/hooks-client-context.shared-runtime";
import { NextIntlClientProvider } from "next-intl";

import english from "../../messages/en.json";
import { click, installDom, renderReact, runInAct } from "../../test/react-test-utils";
import type { GlobalGit } from "./git-sync";
import { accountNeedsAttention, SidebarFooter } from "./sidebar-footer";

function renderFooter(pathname = "/", isAdmin = false) {
  return renderReact(
    <PathnameContext.Provider value={pathname}>
      <NextIntlClientProvider locale="en" messages={english} timeZone="UTC">
        <SidebarFooter
          server=""
          token="demo"
          currentUser={{ username: "demo", display_name: "Demo User" } as never}
          isAdmin={isAdmin}
          frontendVersion="1.0.0"
          backendVersion="1.0.0"
          githubUrl="https://github.com/thiesgerken/carapace"
          onNavigate={() => {}}
          onDisconnect={() => {}}
        />
      </NextIntlClientProvider>
    </PathnameContext.Provider>,
  );
}

function skillsWith(...states: ("available" | "outdated" | "current")[]) {
  return {
    skills: states.map((state, index) => ({
      name: `skill-${index}`,
      update: { state, available_rev: null, available_at: null, detail: "" },
    })),
  };
}

/** Answers the menu's skill list read with no skills, everything else with *rest*. */
function withSkills(rest: (input: RequestInfo | URL) => Promise<Response>): typeof fetch {
  return (async (input: RequestInfo | URL) =>
    String(input).endsWith("/api/knowledge/skills") ? Response.json(skillsWith()) : rest(input)) as typeof fetch;
}

/** Lets the git status fetches and the re-reads they trigger settle. */
const settle = () => runInAct(() => new Promise((resolve) => setTimeout(resolve, 10)));

type View = Awaited<ReturnType<typeof renderFooter>>;
const attentionDot = (view: View) => view.container.querySelector('button[aria-haspopup="menu"] [title^="Knowledge out of sync"]');
const openMenu = (view: View) => click(view.container.querySelector('button[aria-haspopup="menu"]')!);
const knowledgeLink = (view: View) => view.container.querySelector('a[href="/knowledge"]');
const syncButton = (view: View) => view.container.querySelector<HTMLButtonElement>('button[aria-label^="Sync"]');

function gitWith(overrides: Partial<GlobalGit>): GlobalGit {
  return {
    configured: true,
    counts: { ahead: 0, behind: 0 },
    head: null,
    loading: false,
    busy: null,
    outcome: null,
    refresh: () => {},
    pull: () => {},
    push: () => {},
    sync: () => {},
    ...overrides,
  };
}

test("the account menu needs attention for a knowledge repo out of sync, a failed sync, or skill updates", () => {
  assert.equal(accountNeedsAttention(gitWith({}), 0), false);
  assert.equal(accountNeedsAttention(gitWith({}), null), false);
  assert.equal(accountNeedsAttention(gitWith({ counts: { ahead: 0, behind: 1 } }), 0), true);
  assert.equal(accountNeedsAttention(gitWith({ counts: { ahead: 1, behind: 0 } }), 0), true);
  // Without a remote the counts mean nothing.
  assert.equal(accountNeedsAttention(gitWith({ configured: false, counts: { ahead: 1, behind: 1 } }), 0), false);
  assert.equal(accountNeedsAttention(gitWith({ outcome: { ok: false, errorLabel: "Pull failed", detail: "" } }), 0), true);
  assert.equal(accountNeedsAttention(gitWith({ outcome: { ok: true, errorLabel: "Pull failed", detail: "" } }), 0), false);
  assert.equal(accountNeedsAttention(gitWith({}), 2), true);
});

test("the account menu holds the navigation, marks the current route and closes on navigation", async () => {
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  // No knowledge remote: the Knowledge entry has no sync button.
  globalThis.fetch = withSkills(async () => new Response(JSON.stringify({ configured: false })));
  try {
    const navigated: string[] = [];
    const view = await renderReact(
      <PathnameContext.Provider value="/memory/facts">
        <NextIntlClientProvider locale="en" messages={english} timeZone="UTC">
          <SidebarFooter
            server=""
            token="demo"
            currentUser={{ username: "demo", display_name: "Demo User" } as never}
            isAdmin={false}
            frontendVersion="1.0.0"
            backendVersion="1.0.0"
            githubUrl="https://github.com/thiesgerken/carapace"
            onNavigate={() => navigated.push("nav")}
            onDisconnect={() => {}}
          />
        </NextIntlClientProvider>
      </PathnameContext.Provider>,
    );
    const items = () => Array.from(view.container.querySelectorAll('[role="menuitem"]'));
    assert.equal(view.container.querySelector("nav"), null);
    assert.deepEqual(items(), []);

    await click(view.container.querySelector('button[aria-haspopup="menu"]')!);
    assert.deepEqual(items().map((item) => item.textContent), ["Knowledge", "Skills", "Memory", "Automations", "Settings", "thiesgerken/carapacev1.0.0", "Log out"]);
    assert.deepEqual(items().map((item) => item.getAttribute("aria-current")), [null, null, "page", null, null, null, null]);

    await click(items()[0]);
    assert.deepEqual(navigated, ["nav"]);
    assert.deepEqual(items(), []);
    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

test("only admins get the Admin entry, marked on the admin pages", async () => {
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  globalThis.fetch = withSkills(async () => new Response(JSON.stringify({ configured: false })));
  try {
    const adminEntry = (view: View) => view.container.querySelector('a[href="/admin"]');
    const member = await renderFooter("/admin/sandboxes");
    await openMenu(member);
    assert.equal(adminEntry(member), null);
    await member.unmount();

    const admin = await renderFooter("/admin/sandboxes", true);
    await openMenu(admin);
    assert.equal(adminEntry(admin)?.textContent, "Admin");
    assert.equal(adminEntry(admin)?.getAttribute("aria-current"), "page");
    await admin.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

test("a knowledge repo in sync with its remote shows no dot and no counts, only the sync button", async () => {
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  globalThis.fetch = withSkills(async () =>
    new Response(JSON.stringify({ remote_configured: true, ahead: 0, behind: 0, head: null, head_subject: null })));
  try {
    const view = await renderFooter();
    await settle();
    assert.equal(attentionDot(view), null);
    await openMenu(view);
    assert.equal(knowledgeLink(view)?.textContent, "Knowledge");
    assert.ok(syncButton(view));
    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

test("the Knowledge entry shows behind/ahead and syncs by pulling, then pushing, with the menu left open", async () => {
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  const calls: string[] = [];
  let counts = { ahead: 1, behind: 2 };
  globalThis.fetch = withSkills(async (input: RequestInfo | URL) => {
    const path = String(input);
    if (path.endsWith("/api/git/status")) {
      return new Response(JSON.stringify({ remote_configured: true, ...counts, head: null, head_subject: null }));
    }
    calls.push(path);
    if (path.endsWith("/api/git/push")) counts = { ahead: 0, behind: 0 };
    return new Response(JSON.stringify({ ok: true, message: "", denied: false }));
  });
  try {
    const view = await renderFooter();
    await settle();
    assert.ok(attentionDot(view));
    await openMenu(view);
    assert.equal(knowledgeLink(view)?.textContent, "Knowledge21");
    assert.equal(
      knowledgeLink(view)?.querySelector("[title]")?.getAttribute("title"),
      "Not in sync with the knowledge remote: 2 to pull, 1 to push",
    );
    // The button is the link's sibling, never inside it.
    assert.equal(knowledgeLink(view)?.querySelector("button"), null);

    await click(syncButton(view)!);
    await settle();
    assert.deepEqual(calls, ["/api/git/pull", "/api/git/push"]);
    assert.equal(knowledgeLink(view)?.textContent, "KnowledgeUp to date");
    assert.equal(attentionDot(view), null);

    // Reopened, the entry is plain again.
    await openMenu(view);
    await openMenu(view);
    assert.equal(knowledgeLink(view)?.textContent, "Knowledge");
    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

test("a sync skips the push when the pull fails, and the Knowledge entry shows the error", async () => {
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  const calls: string[] = [];
  globalThis.fetch = withSkills(async (input: RequestInfo | URL) => {
    const path = String(input);
    if (path.endsWith("/api/git/status")) {
      return new Response(JSON.stringify({ remote_configured: true, ahead: 1, behind: 1, head: null, head_subject: null }));
    }
    calls.push(path);
    return new Response(JSON.stringify({ ok: false, message: "Merge conflict in knowledge repo", denied: false }));
  });
  try {
    const view = await renderFooter();
    await settle();
    await openMenu(view);
    await click(syncButton(view)!);
    await settle();
    assert.deepEqual(calls, ["/api/git/pull"]);
    assert.equal(knowledgeLink(view)?.textContent, "KnowledgePull failed");
    assert.equal(knowledgeLink(view)?.querySelector("[title]")?.getAttribute("title"), "Merge conflict in knowledge repo");
    assert.ok(attentionDot(view));
    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

test("a sync holds the button busy across pull and push, and re-reads status only after the push", async () => {
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  const calls: string[] = [];
  const pending = new Map<string, (body: object) => void>();
  // Every request after the first status read waits until the test answers it.
  const respond = async (path: string, body: object) => {
    await runInAct(() => pending.get(path)!(body));
    pending.delete(path);
  };
  globalThis.fetch = withSkills(async (input: RequestInfo | URL) => {
    const path = String(input);
    calls.push(path);
    if (calls.length === 1) {
      return new Response(JSON.stringify({ remote_configured: true, ahead: 1, behind: 2, head: null, head_subject: null }));
    }
    return new Promise<Response>((resolve) => {
      pending.set(path, (body) => resolve(new Response(JSON.stringify(body))));
    });
  });
  try {
    const view = await renderFooter();
    await settle();
    await openMenu(view);
    const button = () => syncButton(view)!;

    await click(button());
    assert.equal(button().disabled, true);
    await respond("/api/git/pull", { ok: true, message: "Merged", denied: false });
    assert.equal(button().disabled, true);
    assert.deepEqual(calls.slice(1), ["/api/git/pull", "/api/git/push"]);

    await respond("/api/git/push", { ok: false, message: "rejected: non-fast-forward", denied: false });
    assert.deepEqual(calls.slice(1), ["/api/git/pull", "/api/git/push", "/api/git/status"]);
    // The re-read lands after the push failed and must not clear its error.
    await respond("/api/git/status", { remote_configured: true, ahead: 2, behind: 0, head: null, head_subject: null });
    assert.equal(knowledgeLink(view)?.textContent, "KnowledgePush failed");
    assert.equal(knowledgeLink(view)?.querySelector("[title]")?.getAttribute("title"), "rejected: non-fast-forward");
    assert.equal(button().disabled, false);
    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});

test("the Skills entry counts the skills with an update available, and is the one marked on the skills pages", async () => {
  const restore = installDom();
  const originalFetch = globalThis.fetch;
  let skillReads = 0;
  let skills = skillsWith("available", "outdated", "available", "current");
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    if (String(input).endsWith("/api/knowledge/skills")) {
      skillReads += 1;
      return Response.json(skills);
    }
    return Response.json({ configured: false });
  }) as typeof fetch;
  try {
    const view = await renderFooter("/skills");
    await settle();
    assert.ok(attentionDot(view));
    const trigger = view.container.querySelector('button[aria-haspopup="menu"]')!;
    const item = (label: string) =>
      Array.from(view.container.querySelectorAll('[role="menuitem"]')).find((element) => element.textContent?.startsWith(label));

    await click(trigger);
    await settle();
    // Outdated local skills have no Update button, so they do not count.
    assert.equal(item("Skills")?.textContent, "Skills2");
    assert.equal(item("Skills")?.querySelector("[title]")?.getAttribute("title"), "2 skill updates available");
    assert.equal(item("Skills")?.getAttribute("aria-current"), "page");
    assert.equal(item("Knowledge")?.getAttribute("aria-current"), null);

    // Every opening reads the list again: an update may have been applied since.
    skills = skillsWith("current");
    await click(trigger);
    await click(trigger);
    await settle();
    assert.equal(skillReads, 3);
    assert.equal(item("Skills")?.textContent, "Skills");
    assert.equal(attentionDot(view), null);
    await view.unmount();
  } finally {
    globalThis.fetch = originalFetch;
    restore();
  }
});
