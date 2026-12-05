import assert from "node:assert/strict";
import test from "node:test";

import { defaultSkillName, toFlakeRef } from "./flake-refs";

test("toFlakeRef turns GitHub repository and tree URLs into github: references", () => {
  assert.equal(toFlakeRef("https://github.com/alice/knowledge"), "github:alice/knowledge");
  assert.equal(toFlakeRef("github.com/alice/knowledge.git"), "github:alice/knowledge");
  assert.equal(toFlakeRef("https://github.com/alice/knowledge/tree/dev/skills/weather"), "github:alice/knowledge/dev?dir=skills/weather");
  assert.equal(toFlakeRef("https://github.com/alice/knowledge/tree/main/skills/weather/"), "github:alice/knowledge?dir=skills/weather");
  assert.equal(toFlakeRef("https://github.com/alice/knowledge/tree/master"), "github:alice/knowledge");
});

test("toFlakeRef turns GitLab tree URLs into gitlab: references, keeping a self-hosted host", () => {
  assert.equal(toFlakeRef("https://gitlab.com/alice/knowledge/-/tree/main/skills/weather"), "gitlab:alice/knowledge?dir=skills/weather");
  assert.equal(toFlakeRef("https://gitlab.com/group/sub/knowledge/-/tree/v2"), "gitlab:group%2Fsub/knowledge/v2");
  assert.equal(
    toFlakeRef("https://git.example.org/alice/knowledge/-/tree/dev/skills/weather"),
    "gitlab:alice/knowledge/dev?host=git.example.org&dir=skills/weather",
  );
  assert.equal(toFlakeRef("https://gitlab.com/alice/knowledge"), "gitlab:alice/knowledge");
});

test("toFlakeRef turns Gitea and Forgejo branch URLs into git+https references", () => {
  assert.equal(
    toFlakeRef("https://gitea.example.org/alice/knowledge/src/branch/dev/skills/weather"),
    "git+https://gitea.example.org/alice/knowledge?ref=dev&dir=skills/weather",
  );
  assert.equal(
    toFlakeRef("https://gitea.example.org:3000/alice/knowledge/src/branch/main/skills/weather"),
    "git+https://gitea.example.org:3000/alice/knowledge?dir=skills/weather",
  );
});

test("toFlakeRef passes anything it does not recognize through as a flake reference", () => {
  assert.equal(toFlakeRef("  github:alice/knowledge?dir=skills/weather  "), "github:alice/knowledge?dir=skills/weather");
  assert.equal(toFlakeRef("git+https://gitea.example.org/alice/knowledge"), "git+https://gitea.example.org/alice/knowledge");
  assert.equal(toFlakeRef("https://example.org/skill.tar.gz"), "https://example.org/skill.tar.gz");
  assert.equal(toFlakeRef(""), "");
});

test("defaultSkillName takes the last segment of dir, else the repository's name", () => {
  assert.equal(defaultSkillName("github:alice/knowledge/dev?dir=skills/weather"), "weather");
  assert.equal(defaultSkillName("gitlab:group%2Fsub/photo-tools"), "photo-tools");
  assert.equal(defaultSkillName("git+https://gitea.example.org/alice/notes.git?ref=dev"), "notes");
  assert.equal(defaultSkillName("sourcehut:~alice/my.skill"), "my-skill");
  assert.equal(defaultSkillName("github:alice/1password"), null);
  assert.equal(defaultSkillName(""), null);
});

test("toFlakeRef reads a path after the repository as the folder of the flake, on the default branch", () => {
  assert.equal(toFlakeRef("https://github.com/alice/knowledge/skills"), "github:alice/knowledge?dir=skills");
  assert.equal(toFlakeRef("https://gitea.example.org/alice/skills"), "git+https://gitea.example.org/alice/skills");
  assert.equal(toFlakeRef("gitea.example.org/alice/skills/weather/"), "git+https://gitea.example.org/alice/skills?dir=weather");
  assert.equal(toFlakeRef("https://gitea.example.org/alice/knowledge.git/skills/weather"), "git+https://gitea.example.org/alice/knowledge?dir=skills/weather");
  assert.equal(toFlakeRef("https://gitlab.com/alice/knowledge/skills"), "gitlab:alice/knowledge?dir=skills");
  assert.equal(toFlakeRef("https://example.org/releases/v1/skill.tar.gz"), "https://example.org/releases/v1/skill.tar.gz");
  assert.equal(toFlakeRef("https://example.org/releases/v1/Skill.TAR.GZ/"), "https://example.org/releases/v1/Skill.TAR.GZ/");
});

test("toFlakeRef reads the forges' file, tag and commit views, and a trailing flake.nix as its folder", () => {
  assert.equal(toFlakeRef("https://github.com/alice/knowledge/blob/dev/skills/weather/flake.nix"), "github:alice/knowledge/dev?dir=skills/weather");
  assert.equal(toFlakeRef("https://github.com/alice/knowledge/skills/flake.nix"), "github:alice/knowledge?dir=skills");
  assert.equal(toFlakeRef("https://gitea.example.org/alice/skills/flake.nix"), "git+https://gitea.example.org/alice/skills");
  assert.equal(toFlakeRef("https://gitea.example.org/alice/skills/src/tag/v2/weather"), "git+https://gitea.example.org/alice/skills?ref=refs/tags/v2&dir=weather");
  assert.equal(
    toFlakeRef(`https://gitea.example.org/alice/skills/src/commit/${"4".repeat(40)}/weather`),
    `git+https://gitea.example.org/alice/skills?rev=${"4".repeat(40)}&dir=weather`,
  );
  assert.equal(
    toFlakeRef("https://git.example.org/alice/knowledge/-/blob/dev/skills/weather/flake.nix"),
    "gitlab:alice/knowledge/dev?host=git.example.org&dir=skills/weather",
  );
});
