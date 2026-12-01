#!/usr/bin/env bash
set -eo pipefail
project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
source "$project_dir/scripts/activate-env.sh"
exec python -X utf8 -m pmg_agent.gateway.litellm "$@"
