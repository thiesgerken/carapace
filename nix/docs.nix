{ pkgs, nodejs }:
let
  inherit (pkgs) lib;
  # The link checker needs repository names, not the contents of every linked file.
  paths = map (path: lib.removePrefix "${toString ../.}/" (toString path)) (
    lib.filesystem.listFilesRecursive ../.
  );
in
pkgs.stdenvNoCC.mkDerivation {
  name = "carapace-docs";
  src = lib.fileset.toSource {
    root = ../.;
    fileset = lib.fileset.unions [
      ../site
      ../README.md
      ../docs
    ];
  };
  sourceRoot = "source/site";
  nativeBuildInputs = [
    nodejs
    pkgs.importNpmLock.npmConfigHook
  ];
  npmDeps = pkgs.importNpmLock { npmRoot = ../site; };
  REPO_FILES = pkgs.writeText "carapace-repo-files.json" (builtins.toJSON paths);
  ASTRO_TELEMETRY_DISABLED = "1";
  CI = "true";
  buildPhase = ''
    runHook preBuild
    export HOME="$TMPDIR"
    npm run build
    runHook postBuild
  '';
  installPhase = ''
    cp -R dist "$out"
  '';
}
