# The skill's `carapace` command: restish, set up for the instance at CARAPACE_URL. Also run outside a sandbox by the repo's
# Claude Code skill (.claude/skills/carapace-api), through the root flake's `carapace-cli` package.
{
  callPackage,
  jq,
  writeShellApplication,
}:
writeShellApplication {
  name = "carapace";
  runtimeInputs = [
    (callPackage ./restish.nix { })
    jq
  ];
  text = builtins.readFile ./carapace.sh;
}
