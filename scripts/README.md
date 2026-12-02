# Experiment reports

`audit_dynamic_batch.py` reads a batch `plan.json` and writes `progress-audit.json`.
It checks source/export consistency, technical delivery, review availability,
trial budgets, commits and active batch processes. Running calls/builds and
queued cases are not counted as completed technical failures.

The plan supplies `worktree`, `version`, `export`, `commit`, `cases` (with `stem`)
and optionally `agent`, `model`, `max_trial_renders`, and `source_root`.
`source_root` overrides the inferred version/agent/model directory. Each
manifest determines which attempt is audited.

```powershell
python scripts/audit_dynamic_batch.py --report output/reports/experiment
```

`compare_deliveries.py` generates an offline HTML page and matching `.data.json`.
It verifies reference hashes before comparing deliveries, links each round and
its feedback, and caches image metrics by image and metric implementation hashes.
Model visual acceptance and numerical image metrics remain separate evidence.

```powershell
python scripts/compare_deliveries.py --current-root output/compare/new/agent-create-sol --baseline-root output/compare/baseline/agent-create-sol --previous-root output/compare/control/agent-create-sol --previous-label "Control" --current-label "New guidance" --report output/reports/experiment --output output/compare/new/index.html --title "Delivery comparison"
```

Use `--note` repeatedly for experiment-specific caveats, or provide a `notes`
array in the plan. Use `--no-include-previous` to omit loading the historical
comparison, and `--metrics full` to request optional perceptual metrics.
Full metrics require the dependencies and model weights used by
`material_image_metrics.py`.

Generated images, model logs, private configuration and reports stay under the
ignored local output directories; commit reusable scripts and source changes.
