set -eu

watchexec --postpone --watch ../README.md --watch ../docs -- node stage.mjs &
watcher=$!
trap 'kill "$watcher"' EXIT
# Astro otherwise detaches in agent terminals, taking the watcher down with it.
astro dev --ignore-lock
