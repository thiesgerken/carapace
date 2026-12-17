{
  description = "Manage the user's Carapace sessions, automations and settings over its REST API";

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
      packages = carapace.lib.forSkillSystems (
        system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
          skill = carapace.lib.skill pkgs;
        in
        {
          default = skill.mkSkill {
            # Operator setup: SETUP.md.
            name = "carapace-api";
            icon = "lucide:shell";
            description = "Manage the user's Carapace itself over its REST API: list, read and search other sessions and their history, start a session or send one a message, rename, archive or budget sessions, and list, create, change or run automations and change the user's settings. Use when the user asks about or wants to change their other chats, automations or Carapace settings.";
            src = ./.;
            # Set in skills/config.json (SETUP.md).
            settings.CARAPACE_URL = {
              type = "str";
              description = "The instance's public base URL, https://<host>";
            };
            # Bind it to an API key of the user's, in skills/config.json (SETUP.md).
            credentials.CARAPACE_API_KEY = {
              type = "secret";
              description = "An API key of the user's with the scopes SETUP.md lists, never sessions:approve or admin";
            };
            needs = settings: { domains = [ (skill.urlHost settings.CARAPACE_URL) ]; };
            commands.carapace = {
              exec = "${pkgs.callPackage ./cli.nix { }}/bin/carapace";
              description = "Call the Carapace API: one subcommand per operation, `carapace --help` lists them";
            };
          };
        }
      );
    };
}
