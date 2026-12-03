# Besides the changelog, which no check reads, the release commit only bumps the version files
# (presswerk.default in flake.nix). Checks read them with a placeholder version instead, so their hashes stay
# put across the release commit and its verification substitutes what CI already checked on the same code.
{ pkgs }:
let
  inherit (pkgs) lib;
  version = (lib.importTOML ../pyproject.toml).project.version;
  placeholder = "0.0.0";
  # The text around each version, so a dependency that happens to share the version stays untouched.
  versionContexts = {
    "pyproject.toml" = [ (v: "name = \"carapace\"\nversion = \"${v}\"") ];
    "uv.lock" = [ (v: "name = \"carapace\"\nversion = \"${v}\"") ];
    "charts/carapace/Chart.yaml" = [
      (v: "\nversion: ${v}\n")
      (v: "\nappVersion: \"${v}\"\n")
    ];
    "frontend/package.json" = [ (v: "\"name\": \"frontend\",\n  \"version\": \"${v}\"") ];
    "frontend/package-lock.json" = [
      (v: "\"name\": \"frontend\",\n  \"version\": \"${v}\"")
      (v: "\"name\": \"frontend\",\n      \"version\": \"${v}\"")
    ];
  };
  # Throws when a context is gone, since the checks would silently lose their cache hits otherwise.
  # Comparing beats lib.hasInfix, a regex that overflows the evaluator's stack on package-lock.json.
  withPlaceholder =
    file: contexts:
    lib.foldl' (
      text: context:
      let
        replaced = lib.replaceStrings [ (context version) ] [ (context placeholder) ] text;
        missing = "nix/version-stable.nix: ${file} has no ${builtins.toJSON (context version)} anymore";
      in
      lib.throwIf (replaced == text) missing replaced
    ) (builtins.readFile (../. + "/${file}")) contexts;
  stableTexts = lib.mapAttrs withPlaceholder versionContexts;
  relativeName = path: lib.removePrefix "./" (lib.path.removePrefix ../. path);
  readFile = path: stableTexts.${relativeName path};
in
{
  inherit placeholder readFile;
  # `lib.fileset.toSource`, with the placeholder version in the version files.
  toSource =
    { root, fileset }:
    let
      versionFiles = lib.fileset.intersection fileset (
        lib.fileset.unions (map (file: ../. + "/${file}") (lib.attrNames versionContexts))
      );
    in
    pkgs.runCommand "source"
      {
        src = lib.fileset.toSource {
          inherit root;
          fileset = lib.fileset.difference fileset versionFiles;
        };
      }
      ''
        cp -R "$src" "$out"
        chmod -R u+w "$out"
        ${lib.concatMapStrings (path: ''
          cp ${pkgs.writeText (baseNameOf path) (readFile path)} "$out/${lib.path.removePrefix root path}"
        '') (lib.fileset.toList versionFiles)}
      '';
}
