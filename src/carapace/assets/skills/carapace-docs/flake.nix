{
  description = "Guide to the carapace documentation";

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
          name = "carapace-docs";
          icon = "lucide:book-open";
          description = "Answer questions about using, configuring or running carapace. Use the topic index to find the relevant guide in the official documentation.";
          src = ./.;
        };
      });
    };
}
