"""Load a tracked YAML configuration with optional machine-local paths or endpoints."""
from pathlib import Path
import yaml


def load_settings(path, family):
    path = Path(path)
    config = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    override = path.parent / "local.yaml"
    if not override.is_file():
        return config
    sections = yaml.safe_load(override.read_text(encoding="utf-8-sig")) or {}
    values = sections.get(family, {})
    if family == "designer":
        if set(values) - {"designer_dir", "sat_dir", "sat_docs_zip", "step_timeout_seconds"}:
            raise ValueError("invalid designer override in config/local.yaml")
        return {**config, **values}
    for name, fields in values.items():
        if name not in ("openai", "anthropic", "google", "deepseek") or set(fields) - {"cli", "base_url"}:
            raise ValueError("local llm overrides may set only CLI paths and provider endpoints")
        config[name].update(fields)
    return config
