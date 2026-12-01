# Colour and multiscale texture feedback

After each reviewed build, the pipeline measures the opaque reference and rendered
sRGB images at their original, matching dimensions. The host writes
`builds/<build>/color-metrics.json`, includes it in the round archive, and supplies
it to the next creator call as `feedback.color_metrics`. Measurements remain
available when the visual judge is unavailable. Legacy rounds without measurements
are explicitly marked unavailable; a missing previous round is not silently
replaced with an older one for change calculations.

The payload contains:

- `values`: Lab palette EMD and lightness Wasserstein-1; lower is better.
- `mean_lab`: reference and candidate mean Lab values.
- `versus_previous`: changes against the immediately preceding compatible round.
- `best_previous`: each colour metric's lowest prior value and its source round.
- `texture`: full-image lightness standard deviations and Gaussian high-pass
  contrast at sigma 1, 4 and 16 pixels, including candidate/reference ratios and
  changes from the previous compatible texture measurement.
- Image hashes, metric versions, and the current round/build for provenance.

High-pass contrast is the standard deviation of `L - Gaussian(L, sigma)`, using
reflect boundary handling. Scales overlap and are not independent frequency bands.
Ratios near one indicate similar contrast magnitude, not matching geometry. Ratios
are null when reference contrast is at most 1e-6. These diagnostics have no
calibrated pass/fail threshold. The current pipeline renders 512×512 images;
fixed pixel scales should not be interpreted as resolution-independent measures.

The shared revision strategy asks creators to identify the main problem, validate
structural changes before calibrating colour, and hold structure/seeds/detail
parameters fixed during colour calibration. Creators must inspect the next actual
render and check texture at multiple scales instead of accepting a lower colour
error alone. The feedback does not change the judge, stop rules or delivery ranking.

Install runtime dependencies from `requirements.txt`. Unit tests cover identical
images, metric deltas, contrast gain and flat references. The judged integration
test uses real SAT builds with deterministic model replies to verify that the
archived feedback reaches the next creator call even when its judge is unavailable.
