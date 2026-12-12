import assert from "node:assert/strict";
import test from "node:test";
import { NextIntlClientProvider } from "next-intl";

import english from "../../messages/en.json";
import { installDom, renderReact } from "../../test/react-test-utils";
import type { GitPushApprovalRequest } from "@/lib/types";
import { GitPushApprovalCard } from "./git-push-approval-card";

async function renderText(overrides: Partial<GitPushApprovalRequest>): Promise<string> {
  const request: GitPushApprovalRequest = {
    type: "git_push_approval_request",
    request_id: "r1",
    ref: "refs/heads/main",
    explanation: "",
    changed_files: ["notes/a.md", "notes/b.md"],
    changed_files_left_out: [],
    ...overrides,
  };
  const restore = installDom();
  try {
    const view = await renderReact(
      <NextIntlClientProvider locale="en" messages={english} timeZone="UTC">
        <GitPushApprovalCard request={request} onRespond={() => {}} />
      </NextIntlClientProvider>,
    );
    const text = view.container.textContent ?? "";
    await view.unmount();
    return text;
  } finally {
    restore();
  }
}

test("a complete file list is counted as it is", async () => {
  const text = await renderText({});
  assert.match(text, /2 changed files/);
  assert.doesNotMatch(text, /more/);
});

test("the count covers files missing from the list, which says where they are", async () => {
  const text = await renderText({
    changed_files_left_out: [
      { directory: "artifacts", count: 236 },
      { directory: "", count: 1 },
      { directory: null, count: 3 },
    ],
  });
  assert.match(text, /242 changed files/);
  assert.match(text, /236 more in artifacts\//);
  assert.match(text, /1 more at the top level/);
  assert.match(text, /3 more in other directories/);
});
