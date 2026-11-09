"""Minimal stand-in for pydantic-settings v2 (see ../pydantic/__init__.py).

BaseSettings = BaseModel + environment variables: `env_prefix`, `env_nested_delimiter`,
case-insensitive names (the default), complex fields (models / lists / dicts) given as JSON, and
`settings_customise_sources` ordering (first source wins, sources are deep-merged). `.env` files,
secrets dirs and CLI parsing are not implemented (anime-sh uses none of them).
"""

from __future__ import annotations

import json
import os
from typing import Any, get_args, get_origin

from pydantic import BaseModel, ValidationError  # noqa: F401  (re-exported for callers)

__all__ = ["BaseSettings", "SettingsConfigDict", "SettingsError"]

SettingsConfigDict = dict


class SettingsError(ValueError):
    pass


def _is_complex(tp: Any) -> bool:
    origin = get_origin(tp)
    if origin in (list, dict, set, tuple, frozenset):
        return True
    if origin is not None:                                  # Optional[...] / unions
        return any(_is_complex(a) for a in get_args(tp) if a is not type(None))
    return isinstance(tp, type) and (issubclass(tp, (BaseModel, list, dict, set, tuple, frozenset)))


def _model_of(tp: Any):
    if isinstance(tp, type) and issubclass(tp, BaseModel):
        return tp
    return None


def _deep_update(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_update(out[k], v)
        else:
            out[k] = v
    return out


class _InitSource:
    def __init__(self, data: dict):
        self.data = data

    def __call__(self) -> dict:
        return dict(self.data)


class _EnvSource:
    def __init__(self, settings_cls):
        self.cls = settings_cls

    def __call__(self) -> dict:
        cfg = self.cls._cfg
        prefix = cfg.get("env_prefix", "")
        delim = cfg.get("env_nested_delimiter")
        case_sensitive = bool(cfg.get("case_sensitive", False))
        if not case_sensitive:
            prefix = prefix.lower()
        result: dict[str, Any] = {}
        # sorted: deterministic precedence between differently-cased duplicates
        for raw_key in sorted(os.environ):
            key = raw_key if case_sensitive else raw_key.lower()
            if not key.startswith(prefix):
                continue
            rest = key[len(prefix):]
            parts = rest.split(delim) if delim else [rest]
            value: Any = os.environ[raw_key]
            model = self.cls
            path: list[str] = []
            ok = True
            for i, part in enumerate(parts):
                fields = model.model_fields
                if part not in fields:
                    ok = False
                    break
                path.append(part)
                ann = fields[part].annotation
                sub = _model_of(ann)
                if i < len(parts) - 1:
                    if sub is None:
                        ok = False          # "a__b" for a field that is not a model: pydantic ignores it
                        break
                    model = sub
                elif _is_complex(ann):
                    try:
                        value = json.loads(value)
                    except ValueError as e:
                        raise SettingsError(f'error parsing value for field "{part}" from source '
                                            f'"EnvSettingsSource"') from e
            if not ok:
                continue
            node = result
            for part in path[:-1]:
                node = node.setdefault(part, {})
            if isinstance(node.get(path[-1]), dict) and isinstance(value, dict):
                node[path[-1]] = _deep_update(node[path[-1]], value)
            else:
                node[path[-1]] = value
        return result


class BaseSettings(BaseModel):
    model_config: dict = {"extra": "forbid", "env_prefix": "", "case_sensitive": False}

    def __init__(self, **init_kwargs: Any) -> None:
        cls = type(self)
        cls._resolve()
        init_source = _InitSource(init_kwargs)
        env_source = _EnvSource(cls)
        sources = cls.settings_customise_sources(cls, init_source, env_source, _InitSource({}), _InitSource({}))
        merged: dict[str, Any] = {}
        for src in reversed(sources):                      # first source has the highest priority
            merged = _deep_update(merged, src())
        super().__init__(**merged)

    @classmethod
    def settings_customise_sources(cls, settings_cls, init_settings, env_settings, dotenv_settings,
                                   file_secret_settings):
        return (init_settings, env_settings, dotenv_settings, file_secret_settings)
