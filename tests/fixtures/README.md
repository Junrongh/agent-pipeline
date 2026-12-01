# Porcelain regression fixtures

These fixtures come from the archived `porcelain-20261202-with` run and are
independent of the ignored `output/` directory when tests execute.

- `porcelain-observability-regression.json` retains the reference checks,
  recorded assessments and source feedback hashes needed to replay delivery
  selection. The regression prevents the collapsed pattern in build 004 from
  winning simply because differences became uncertain. The deterministic
  selection of build 002 over build 003 is not a human-calibrated visual ranking.
- `porcelain-warp-build.py` preserves the original build 004 script byte for
  byte. Its source path and SHA-256 are in `porcelain-warp-build.source.json`.
  The integration test edits a temporary copy, renders different Warp strengths
  through the real SAT toolchain and checks image hashes and the trial budget.

Neither test invokes a model. The ranking replay runs offline; the Warp test
requires the local PySBS and Designer toolchain and is skipped when unavailable.
