# restish builds its commands from the instance's OpenAPI schema on every run, so they always match the server.
: "${CARAPACE_URL:?CARAPACE_URL is not set (a setting of the carapace-api skill)}"
: "${CARAPACE_API_KEY:?CARAPACE_API_KEY is not set (a credential slot of the carapace-api skill)}"
url="${CARAPACE_URL%/}"

# The key must reach no other host. Only this wrapper configures restish: a caller's RSH_CONFIG could point the
# `carapace` API elsewhere, and of restish's own flags only these shape the output and the request, while the others
# (--rsh-server, --rsh-config, --rsh-header, --rsh-profile, --rsh-auth, the TLS ones) redirect the key or replace it.
for name in "${!RSH_@}"; do unset "$name"; done
long_flags='^--(rsh-(content-type|ignore-status-code|max-body-size|query|timeout|columns|filter|filter-lang|headers|output-format|print|silent|sort-by|status|collect|max-items|max-pages|no-paginate|no-cache|retry|retry-max-wait|verbose)|help|help-all)(=|$)'
short_flags='^-[cqtfoSvh]+$'
for arg in "$@"; do
  case "$arg" in
    --rsh-* | --help*) [[ $arg =~ $long_flags ]] || refused="$arg" ;;
    --*) ;; # the operation's own options, and --
    -?*) [[ $arg =~ $short_flags ]] || refused="$arg" ;;
  esac
  if [ -n "${refused:-}" ]; then
    echo "carapace: refusing $refused: only output and request flags of restish are allowed (carapace --help-all)" >&2
    exit 1
  fi
done

restish_dir="$(mktemp -d)"
trap 'rm -rf "$restish_dir"' EXIT
# The key stays in the environment: restish reads it through `env:`, so it is neither on disk nor in an argument.
jq -n --arg url "$url" '{apis: {carapace: {
  base_url: $url,
  spec_files: ["\($url)/api/openapi.json"],
  profiles: {default: {auth: {type: "bearer", params: {token: "env:CARAPACE_API_KEY"}}}}
}}}' >"$restish_dir/restish.json"
# restish refuses a config that others can read.
chmod 600 "$restish_dir/restish.json"
export RSH_CONFIG_DIR="$restish_dir" RSH_CACHE_DIR="$restish_dir/cache"

# Answering approvals and escalations, its own included, and administering the instance are the user's alone.
# Also the first call, which loads the schema: restish ignores the output flags of a call that does (2.3.0).
if ! me="$(restish carapace me </dev/null)"; then
  echo "carapace: GET $url/api/auth/me failed: $me" >&2
  exit 1
fi
scopes="$(jq '.scopes' <<<"$me")"
if ! jq -e 'type == "array"' >/dev/null <<<"$scopes"; then
  echo "carapace: $url does not report the API key's scopes (GET /api/auth/me); it needs a newer Carapace" >&2
  exit 1
fi
forbidden="$(jq -r '[.[] | select(. == "sessions:approve" or startswith("admin:"))] | join(", ")' <<<"$scopes")"
if [ -n "$forbidden" ]; then
  echo "carapace: refusing to run with an API key that has $forbidden; give the skill a key without them (SETUP.md)" >&2
  exit 1
fi

restish carapace "$@"
