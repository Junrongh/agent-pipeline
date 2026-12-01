"""Independent model judge: category prompt library v3, its runner and the shared reference store.

prepare builds judge inputs offline; runner makes the OpenRouter calls; store holds the frozen
per-reference routes and targets; config reads config/evaluator.yaml. Entry point:
`python -m pmg_agent evaluator ...`.
"""
