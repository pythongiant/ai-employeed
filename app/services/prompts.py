"""
Prompt loader.

All LLM prompts live in `./prompts/*.md` (override the directory with
`PROMPTS_DIR` in `.env`). They are loaded once at import time, substituted
with caller-provided variables using `string.Template` (so `$var` /
`${var}`, not curly braces — prose is full of `{}` in JSON examples), and
cached.

Keeping prompts on disk means a non-engineer can iterate on phrasing in a
markdown editor without touching Python, and the diffable history of the
prompt sits next to the diffable history of the code.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from string import Template

from ..config import get_settings


class PromptNotFoundError(FileNotFoundError):
    pass


@lru_cache(maxsize=None)
def _read_template(name: str) -> str:
    settings = get_settings()
    path = Path(settings.prompts_dir) / f"{name}.md"
    if not path.exists():
        raise PromptNotFoundError(
            f"Prompt template not found: {path} "
            f"(set PROMPTS_DIR or place {name}.md under {settings.prompts_dir})"
        )
    return path.read_text(encoding="utf-8")


def load_prompt(name: str, **variables: str) -> str:
    """
    Load `prompts/<name>.md` and substitute `$var` / `${var}` placeholders.

    Missing variables in the template are left as the literal `$name` —
    that surfaces typos at runtime instead of silently inserting empty
    strings.
    """
    template = _read_template(name)
    if not variables:
        return template
    return Template(template).safe_substitute(**variables)


def clear_cache() -> None:
    """Drop the in-memory prompt cache. Useful for tests that swap prompts."""
    _read_template.cache_clear()
