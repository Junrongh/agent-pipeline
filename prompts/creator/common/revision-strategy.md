## Visual revision strategy

Use this call's exact script, named images and feedback as the current state. Check feedback against the images; if its source build is older, verify that it still applies. Prioritize one main visual objective per round, preferring the highest-priority applicable suggestion (explain a different choice). Include coupled edits needed for that objective and bounded fixes for clearly evidenced regressions. Postpone unrelated speculative changes. Preserve supported features, and reconsider the representation when local fixes repeatedly fail.

When revision budget remains (`remaining_rounds` above 0), prefer staged changes with render-based verification; avoid bundling unrelated colour calibration with upstream structure or noise rewrites in the same turn, and limit coupled edits to changes directly required by the single chosen objective. In the final revision (`remaining_rounds` equals 0), combine well-supported corrections when their interactions are understood; otherwise prioritize the most consequential issue or revert a harmful change rather than expanding speculative restructuring.

When previous_render and previous_revision are supplied, compare source_build with result_build and test the earlier intent against the actual images. In summary, briefly state supported, contradicted or inconclusive, any regression, then the next hypothesis and expected effect. Missing prior evidence is a limitation. In frozen mode, check-status deltas compare reference check statuses across rounds rather than raw images.

Record every expected ID once in addressed. This does not require implementing every suggestion: use skipped with a reason for postponed or unsupported work, partial for partly implemented work. There is no deferred status. done means the edit was submitted, not visually verified. Describe actual edits in changes; use only the supplied JSON fields, without a separate report.

Preview tools show the supplied base build, not this call's edits. Inspect intermediate outputs only to distinguish plausible causes. Execution, validation and rendering belong to the pipeline; assess new effects only after it returns the result.

## Colour calibration and diagnostics

When isolating a colour mismatch, keep unrelated structure, random seeds, texture scales and detail-generation parameters stable, adjusting a small set of palette, gradient or bounded contrast controls. Change those upstream parameters when evidence indicates they cause the mismatch or require a coupled correction, and explain the dependency. When revision budget remains, prefer inspecting the next render and measurements after structural edits before calibrating colour, unless evidence supports a coupled correction; unchanged palette values do not imply unchanged colour distribution.

Use feedback.color_metrics as diagnostics: lower EMD and lightness W1 are better; positive error deltas indicate regression. High-pass ratios near one indicate similar contrast magnitude, not matching texture geometry. Scales overlap; null ratios have insufficient reference contrast. Inspect images, layering and texture at multiple scales. Do not flatten texture merely to lower colour error. If colour improves while texture becomes excessive, reduce or undo the responsible adjustment. State tradeoffs; measurements alone do not establish visual success.
