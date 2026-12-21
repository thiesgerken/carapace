# ponytail: nixpkgs 26.05 has restish 0.21.2, which never finishes loading Carapace's OpenAPI schema. Bumped by hand,
# without Renovate. The skill builds with the nixpkgs of the user's skills flake, so drop this for the stock package
# (2.x since 26.11) only once no skills flake is on 26.05 anymore.
{ restish, fetchFromGitHub }:
restish.overrideAttrs (
  finalAttrs: _: {
    version = "2.3.0";
    src = fetchFromGitHub {
      owner = "rest-sh";
      repo = "restish";
      tag = "v${finalAttrs.version}";
      hash = "sha256-tI4o+zkKNnFrqWFEHsNt2+03Luth9KHH+x7P+WwaGNI=";
    };
    vendorHash = "sha256-Y0GwgrkD09WAlmyI6Oe3Kw6L62E7QRTCIThZGXbbn74=";
    ldflags = [
      "-s"
      "-X=github.com/rest-sh/restish/v2/internal/cli.Version=${finalAttrs.version}"
    ];
    # Some of its tests need the network.
    doCheck = false;
  }
)
