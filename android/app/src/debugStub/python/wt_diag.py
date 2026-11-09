"""DEBUG BUILDS ONLY (WP-A). Used by App.kt when watchweb.android_host is not in the APK yet,
to prove Python starts on the TV. Never part of src\ or release builds."""
import platform
import sys
import time


def start(files_dir, native_lib_dir, version):
    import json
    import os
    return json.dumps({
        "diag": True,
        "python": sys.version,
        "machine": platform.machine(),
        "files_dir": files_dir,
        "native_lib_dir": native_lib_dir,
        "bridge_exists": os.path.exists(os.path.join(native_lib_dir, "libmoviebox_bridge.so")),
        "time": time.time(),
    })


def selftest():
    """Debug builds: pydantic shim path + HTTPS from Python (certifi bundle)."""
    import json
    out = {}
    try:
        import pydantic
        out["pydantic"] = pydantic.__file__
    except Exception as e:  # noqa: BLE001
        out["pydantic"] = repr(e)
    try:
        import certifi
        out["certifi_where"] = certifi.where()
        import httpx
        r = httpx.get("https://example.com/", timeout=20)
        out["https"] = r.status_code
    except Exception as e:  # noqa: BLE001
        out["https"] = repr(e)
    return json.dumps(out)
