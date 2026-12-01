#!/usr/bin/env bash
set -eo pipefail
project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
# Print at once (on stderr, keeping stdout for previews): the Terminal panel tool cancels
# a command that shows no output soon after starting, and Conda activation takes seconds.
echo "start-agent: activating environment..." >&2
source "$project_dir/scripts/activate-env.sh"
exec python -X utf8 -m pmg_agent "$@"
