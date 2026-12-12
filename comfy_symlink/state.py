"""State detection for folders and files."""
import os
from pathlib import Path


def entry_state(base: Path, local: str) -> dict:
    """Inspect one folder-level mapping and report every artifact present."""
    p = base / local
    return {
        "symlink": p.is_symlink(),
        "hidden": (p.with_name(p.name + "_symlink")).is_symlink(),
        "backup": p.with_name(p.name + "_old").is_dir(),
        "real": p.is_dir() and not p.is_symlink(),
        "target": os.readlink(p) if p.is_symlink() else None,
    }


def state_label(st: dict) -> str:
    bits = []
    if st["symlink"]:
        bits.append("symlink active -> %s" % st["target"])
    if st["hidden"]:
        bits.append("symlink hidden (_symlink)")
    if st["backup"]:
        bits.append("backup present (_old)")
    if st["real"]:
        bits.append("real folder")
    if not bits:
        bits.append("nothing")
    return " | ".join(bits)


def file_state(path) -> dict:
    """Inspect one file or folder for the per-file view."""
    p = Path(path)
    info = {
        "path": str(p),
        "name": p.name,
        "is_dir": p.is_dir(),
        "is_symlink": p.is_symlink(),
        "target": None,
        "size": 0,
        "exists": p.exists(),
    }
    if p.is_symlink():
        info["target"] = os.readlink(p)
        tp = Path(info["target"])
        if not tp.is_absolute():
            tp = p.parent / tp
        info["exists"] = tp.exists()
        if tp.is_file():
            info["size"] = tp.stat().st_size
    elif p.is_file():
        info["size"] = p.stat().st_size
    return info


def resolve_root(root):
    """Resolve the folder-level symlink so walking sees real files."""
    root = Path(root)
    if root.is_symlink():
        return root.resolve()
    return root


def walk_files(root):
    """Yield all files under root, resolving the folder-level symlink first."""
    root = resolve_root(root)
    for dirpath, _dirnames, filenames in os.walk(root):
        for fn in filenames:
            yield Path(dirpath) / fn


def tier_state(view_path, home_root, fast_root):
    """Classify a file in the view folder as cold, hot, real, or other.

    cold = symlink pointing into the home tier (exfat real file).
    hot  = symlink pointing into the fast tier (NVMe real file).
    real = a real file sitting in the view folder itself.
    """
    p = Path(view_path)
    if not p.is_symlink():
        return "app"
    target = Path(os.readlink(str(p)))
    if not target.is_absolute():
        target = p.parent / target
    try:
        target.resolve().relative_to(Path(fast_root).resolve())
        return "branch"
    except ValueError:
        pass
    try:
        target.resolve().relative_to(Path(home_root).resolve())
        return "disk"
    except ValueError:
        return "other"