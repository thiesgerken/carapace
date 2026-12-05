{
  description = "Read and send Matrix messages as the user's own account, bridged networks included";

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
          skill = carapace.lib.skill nixpkgs.legacyPackages.${system};
          env = skill.uvEnv { root = ./.; };
        in
        {
          default = skill.mkSkill {
            # Operator setup: SETUP.md.
            name = "matrix";
            icon = "lucide:messages-square";
            description = "Read and send chat messages as the user on Matrix, including the chats its bridges bring in (WhatsApp, Signal and others). Use when the user asks what someone wrote, what is new in their chats, or to send someone a message or react to one. For searching older chat history, prefer Ferret if it is available.";
            src = ./.;
            # Set in skills/config.json (SETUP.md).
            settings.MATRIX_URL = {
              type = "str";
              description = "The homeserver's client API base URL, https://<host>";
            };
            # Bind it to the OAuth entry of the user's session, in skills/config.json (SETUP.md).
            credentials.MATRIX_OAUTH = {
              type = "oauth";
              description = "The OAuth entry of a session of the user's own Matrix account";
            };
            needs = settings: { domains = [ (skill.urlHost settings.MATRIX_URL) ]; };
            # Two commands, so that reading and sending differ by the command alone.
            commands = {
              matrix-rx = {
                exec = "${env}/bin/matrix-rx";
                description = "List rooms and read messages; never sends or marks anything read";
              };
              matrix-tx = {
                exec = "${env}/bin/matrix-tx";
                description = "Send a text message or a reaction as the user";
              };
            };
          };
        }
      );
    };
}
