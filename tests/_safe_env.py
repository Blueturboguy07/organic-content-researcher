"""Isolate the process environment before importing researcher."""
import atexit
import os
import shutil
import sys
import tempfile

STRIP_VARS = (
    "PUBLIK_API_KEY",
    "APIFY_TOKEN",
    "SEARCH_API_KEY",
    "SEARCH_PROVIDER",
    "LLM_COMMAND",
    "PUBLIK_SELF_TEST",
    "FRAMES_COMMAND",
)

_EXTRA_STRIP_VARS = (
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _get_or_create_home():
    for mod_name in ("tests._safe_env", "_safe_env"):
        mod = sys.modules.get(mod_name)
        if mod is not None and mod is not sys.modules.get(__name__) and hasattr(mod, "SAFE_HOME"):
            return mod.SAFE_HOME
    path = tempfile.mkdtemp(prefix="researcher_safe_home_")
    atexit.register(shutil.rmtree, path, True)
    return path


SAFE_HOME = _get_or_create_home()


def apply(env=None):
    """Apply safe test environment values to env (defaults to os.environ) and return it."""
    target = os.environ if env is None else env
    target["HOME"] = SAFE_HOME
    if os.name == "nt":
        target["USERPROFILE"] = SAFE_HOME
    target["LLM_API_KEY"] = "test-key"
    for var in STRIP_VARS:
        target.pop(var, None)
    for var in _EXTRA_STRIP_VARS:
        target.pop(var, None)
    return target


def subproc_env(extra=None, remove=()):
    """Return a clean environment dictionary for subprocesses started by tests."""
    env = apply(dict(os.environ))
    for var in remove:
        env.pop(var, None)
    if extra:
        env.update(extra)
    return env


apply()
