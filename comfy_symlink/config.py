"""Config and state files for the ComfyUI Symlink Manager."""
import json
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = SCRIPT_DIR / "symlink_map.json"
MOVE_LOG_PATH = SCRIPT_DIR / "move_log.json"
UNDO_LOG_PATH = SCRIPT_DIR / "undo_log.json"

# mode "tier" = per-file tiering, real folder on NVMe with per-file symlinks.
# mode "link" = folder-level lifecycle, folder-level symlink to target.
DEFAULT_MAPS = [
    {"app": "ComfyUI/models", "disk": "/mnt/SSD 512GB/models",
     "branch": "/mnt/AI/models", "mode": "tier"},
    {"app": "ComfyUI/input", "disk": "/mnt/AI/medias", "mode": "link"},
    {"app": "ComfyUI/output", "disk": "/mnt/AI/medias", "mode": "link"},
    {"app": "ComfyUI/user/default/workflows", "disk": "/mnt/AI/workflows",
     "mode": "link"},
]

DEFAULT_FAST_TIER_ROOT = "/mnt/AI/models"


def detect_base():
    """Find the ComfyUI checkout base directory.

    The script lives at <runner>/scripts/comfyui_symlink_tui.py and the
    checkout lives at <runner>/main. Fall back to the runner root.
    """
    runner = SCRIPT_DIR.parent
    candidate = runner / "main"
    if (candidate / "ComfyUI").is_dir():
        return str(candidate)
    return str(runner)


def load_config():
    """Load config, falling back to defaults and the detected base."""
    cfg = {
        "version": 1,
        "base": detect_base(),
        "fast_tier_root": DEFAULT_FAST_TIER_ROOT,
        "maps": [dict(m) for m in DEFAULT_MAPS],
    }
    if CONFIG_PATH.exists():
        try:
            data = json.loads(CONFIG_PATH.read_text())
            cfg["base"] = data.get("base", cfg["base"])
            cfg["fast_tier_root"] = data.get("fast_tier_root", cfg["fast_tier_root"])
            maps = data.get("maps")
            if maps:
                clean = []
                for m in maps:
                    app = m.get("app") or m.get("local")
                    disk = m.get("disk") or m.get("target")
                    mode = m.get("mode", "link")
                    entry = {"app": app, "disk": disk, "mode": mode}
                    if m.get("branch"):
                        entry["branch"] = m["branch"]
                    clean.append(entry)
                cfg["maps"] = clean
        except Exception:
            pass
    return cfg


def save_config(cfg):
    CONFIG_PATH.write_text(json.dumps(cfg, indent=4))


def load_move_log():
    if MOVE_LOG_PATH.exists():
        try:
            return json.loads(MOVE_LOG_PATH.read_text())
        except Exception:
            return []
    return []


def save_move_log(log):
    MOVE_LOG_PATH.write_text(json.dumps(log, indent=4))


def load_undo_log():
    if UNDO_LOG_PATH.exists():
        try:
            return json.loads(UNDO_LOG_PATH.read_text())
        except Exception:
            return []
    return []


def save_undo_log(log):
    UNDO_LOG_PATH.write_text(json.dumps(log, indent=4))


def push_undo(log, entry):
    log.insert(0, entry)
    save_undo_log(log)


def pop_undo(log):
    if log:
        entry = log.pop(0)
        save_undo_log(log)
        return entry
    return None