import assert from "node:assert/strict";
import test from "node:test";

import { automation } from "../../test/automation-fixtures";
import { automationProblem, cronText, definitionOf, hasUnsavedDraft } from "./automations";

test("the definition sent to the server leaves out the run summary", () => {
  const definition = definitionOf(automation());
  assert.equal("summary" in definition, false);
  assert.equal(definition.name, "Daily digest");
});

test("only name, trigger, prompt and the persistent session count as an unsaved draft", () => {
  const saved = definitionOf(automation());
  assert.equal(hasUnsavedDraft({ ...saved, enabled: false, memory_enabled: true }, saved), false);
  assert.equal(hasUnsavedDraft({ ...saved, name: " Daily digest " }, saved), false, "whitespace around the name is no change");
  assert.equal(hasUnsavedDraft({ ...saved, prompt: "Other." }, saved), true);
  assert.equal(hasUnsavedDraft({ ...saved, triggers: [] }, saved), true);
  assert.equal(hasUnsavedDraft({ ...saved, persistent_session_id: "" }, saved), true);
});

test("a draft the server would refuse names the reason", () => {
  const valid = definitionOf(automation());
  assert.equal(automationProblem(valid), null);
  assert.deepEqual(automationProblem({ ...valid, prompt: " " }), { key: "promptRequired" });
  assert.deepEqual(automationProblem({ ...valid, ask_mode: true, yolo_mode: true }), { key: "askAndYoloMutuallyExclusive" });
  assert.deepEqual(automationProblem({ ...valid, persistent_session_id: "chat-1" }), { key: "persistentSessionMustBeAttended" });
  assert.deepEqual(automationProblem({ ...valid, unattended: false, persistent_session_id: "" }), { key: "persistentSessionIdRequired" });
  assert.deepEqual(automationProblem({ ...valid, triggers: [{ type: "cron", expression: "", timezone: null }] }), { key: "cronEmpty" });
  assert.deepEqual(automationProblem({ ...valid, triggers: [{ type: "cron", expression: "every day", timezone: null }] }), {
    key: "cronInvalid",
    values: { expression: "every day" },
  });
});

test("the trigger in words follows the locale's clock, as the app's own times do", () => {
  assert.equal(cronText("0 7 * * *", "en"), "At 7:00 AM");
  assert.equal(cronText("30 18 * * 1-5", "en"), "At 6:30 PM, Monday through Friday");
  assert.equal(cronText("0 7 * * *", "de"), "Um 07:00");
  // Only an hour's own padding goes: a range keeps both ends, minutes and seconds keep theirs.
  assert.equal(cronText("0 9-17 * * *", "en"), "Every hour, between 9:00 AM and 5:00 PM");
  assert.equal(cronText("30 5 10 * * *", "en"), "At 10:05:30 AM");
});
