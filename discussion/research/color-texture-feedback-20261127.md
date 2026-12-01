# Colour feedback experiment (2026-11-27)

The local two-case rerun with this strategy reduced delivery EMD from 2.880 to
0.954 for `sdpbr-paper_005` and 10.248 to 7.867 for `kjl-cardboard_side`. DISTS and
LPIPS improved, but texture/structure measures had regressions and both visual
evaluations still failed. These were different initial generations, not a paired
same-initial-graph ablation. Detailed artifacts remain under
`output/reports/color-texture-feedback-20261127/` and are not runtime dependencies.
