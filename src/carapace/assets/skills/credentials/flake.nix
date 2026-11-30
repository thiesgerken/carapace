{
  description = "Instructions for working with credentials";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.05";
    carapace = {
      url = "github:thiesgerken/carapace?dir=nix/skills";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  outputs =
    { nixpkgs, carapace, ... }:
    {
      packages = carapace.lib.forSkillSystems (system: {
        default = (carapace.lib.skill nixpkgs.legacyPackages.${system}).mkSkill {
          name = "credentials";
          icon = "lucide:key-round";
          description = "Documents the credential system — how to list, fetch, and use secrets from the vault.";
          src = ./.;
        };
      });
    };
}
