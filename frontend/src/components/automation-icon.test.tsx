import assert from "node:assert/strict";
import test from "node:test";
import { renderToStaticMarkup } from "react-dom/server";

import { AutomationIcon } from "./automation-icon";

test("an automation without an icon keeps the generic one; with one it is drawn in Noto Emoji at the given size", () => {
  assert.match(renderToStaticMarkup(<AutomationIcon icon={null} size={12} />), /^<svg[^>]*class="[^"]*workflow/);
  const html = renderToStaticMarkup(<AutomationIcon icon="🏳️‍🌈" size={12} />);
  assert.match(html, /width:12px;height:12px;font-size:12px;font-family:&#x27;Noto Emoji&#x27;/);
  assert.ok(html.includes("🏳‍🌈"), "the rainbow flag without VS16, ZWJ kept");
});
