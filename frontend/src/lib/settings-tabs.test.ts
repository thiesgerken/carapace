import assert from "node:assert/strict";
import test from "node:test";

import { ADMIN_TABS } from "./admin-tabs";
import { isSettingsTab, SETTINGS_TABS } from "./settings-tabs";

// The tab lists are the static routes: a tab missing here is a 404 (dynamicParams = false).
test("settings keeps the personal tabs; jobs and the admin tabs have their own pages", () => {
  assert.deepEqual(SETTINGS_TABS, ["preferences", "account", "prompts", "api-keys"]);
  assert.deepEqual(ADMIN_TABS, ["models", "users", "sandboxes"]);
  for (const moved of ["jobs", "platform-models", "platform-users", "platform-sandboxes"]) {
    assert.equal(isSettingsTab(moved), false);
  }
});
