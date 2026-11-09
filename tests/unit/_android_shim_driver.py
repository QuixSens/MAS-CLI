"""Subprocess driver for test_android_pydantic_shim: loads anime-sh's config with whichever
pydantic is first on sys.path and prints one JSON object.

  python _android_shim_driver.py <real|shim> <config.toml|-> [set KEY VALUE]

Environment: ANIME_SH_HOME etc. are set by the caller.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
mode, cfg_arg = sys.argv[1], sys.argv[2]
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / "envs" / "anime-sh"))
if mode == "shim":
    sys.path.insert(0, str(ROOT / "android" / "python-shims"))

out: dict = {}
try:
    import pydantic
    out["pydantic_file"] = str(Path(pydantic.__file__).resolve().relative_to(ROOT)).replace("\\", "/")
    from anime_sh.config import loader
    from anime_sh.domain.errors import ConfigError
except Exception as e:  # noqa: BLE001
    print(json.dumps({"import_error": f"{type(e).__name__}: {e}"}))
    raise SystemExit(0)

path = None if cfg_arg == "-" else Path(cfg_arg)
try:
    if len(sys.argv) > 3 and sys.argv[3] == "set":
        typed = loader.set_config_value(sys.argv[4], sys.argv[5], path)
        out["ok"] = True
        out["typed"] = repr(typed)
        out["file"] = path.read_text(encoding="utf-8")
    else:
        cfg = loader.load_config(path)
        out["ok"] = True
        out["dump"] = json.dumps(cfg.model_dump(), sort_keys=True)
        out["types"] = {k: type(v).__name__ for k, v in cfg.model_dump()["providers"].items()}
        out["fields"] = sorted(type(cfg).model_fields)
        out["ann"] = repr(type(cfg).model_fields["providers"].annotation.__name__)
except ConfigError as e:
    out["ok"] = False
    cause = e.__cause__
    errs = cause.errors() if hasattr(cause, "errors") else []
    out["locs"] = sorted([[str(x) for x in er["loc"]], er["type"]] for er in errs)
    out["cause"] = type(cause).__name__
    out["message"] = str(e).splitlines()[0]
print(json.dumps(out))
