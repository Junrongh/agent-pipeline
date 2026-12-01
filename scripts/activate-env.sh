#!/usr/bin/env bash
# Source this file from Git Bash before running project Python commands.
pmg_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
pmg_conda_sh="${PMG_CONDA_SH:-/d/programs/miniconda3/etc/profile.d/conda.sh}"
if [[ ! -f "$pmg_conda_sh" ]]; then
  printf 'Conda initialization script not found: %s\nSet PMG_CONDA_SH to your conda.sh path.\n' "$pmg_conda_sh" >&2
  return 1 2>/dev/null || exit 1
fi
source "$pmg_conda_sh"
conda activate "${PMG_CONDA_ENV:-pmg-agent-create}" || { return 1 2>/dev/null || exit 1; }
# Windows Conda can export a nonexistent ssl/cacert.pem; use certifi's installed bundle.
if [[ -n "${SSL_CERT_FILE:-}" && ! -f "$SSL_CERT_FILE" ]]; then
  export SSL_CERT_FILE="$(python -c 'import certifi; print(certifi.where())')"
fi
export PYTHONUTF8=1
export PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH="$(cygpath -m "$pmg_root/src")${PYTHONPATH:+;$PYTHONPATH}"
