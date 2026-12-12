"""Per-file tiering for the models mapping (option 2, reverse design).

The view folder (ComfyUI/models on NVMe) is a real folder holding per-file
symlinks. The home tier (exfat) holds real cold files. The fast tier (NVMe)
holds real hot files. Moving a file repoints the symlink in the view folder
and moves the real file between the home and fast tiers.
"""
import hashlib
import os
import shutil
import time
from pathlib import Path


def ensure_parent(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)


def _copy(src, dst, progress=None, size=0):
    """Copy src to dst in chunks, reporting bytes moved, then remove src."""
    done = 0
    with open(src, "rb") as f, open(dst, "wb") as g:
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            g.write(chunk)
            done += len(chunk)
            if progress:
                progress(done, size)
    Path(src).unlink()


def prune_empty(parent):
    """Delete parent if it is an empty directory."""
    parent = Path(parent)
    try:
        if parent.is_dir() and not any(parent.iterdir()):
            parent.rmdir()
    except OSError:
        pass


def space_free(path):
    st = os.statvfs(str(path))
    return st.f_bavail * st.f_frsize


def space_check(fast_root, total_size):
    free = space_free(fast_root)
    return free >= total_size, free


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _repoint(view_path, target):
    """Remove whatever sits at view_path and create a symlink to target."""
    view_path = Path(view_path)
    if view_path.is_symlink() or view_path.exists():
        view_path.unlink()
    os.symlink(str(target), str(view_path))


def move_to_fast(rel, view_root, home_root, fast_root, move_log, undo_log,
                 progress=None):
    """Move the real file from home to fast, repoint the view symlink to fast."""
    view_path = Path(view_root) / rel
    home_path = Path(home_root) / rel
    fast_path = Path(fast_root) / rel
    ensure_parent(fast_path)
    size = home_path.stat().st_size if home_path.is_file() else 0
    if progress:
        progress.start(size)
    _copy(home_path, fast_path, progress, size)
    if progress:
        progress.finish()
    _repoint(view_path, fast_path)
    entry = {"rel": rel, "view": str(view_path), "home": str(home_path),
             "fast": str(fast_path), "size": size, "time": _now()}
    move_log.append(entry)
    undo_log.insert(0, {"type": "move_to_fast", **entry})
    return entry


def move_back(rel, view_root, home_root, fast_root, move_log, undo_log,
              progress=None):
    """Move the real file from fast to home, repoint the view symlink to home."""
    view_path = Path(view_root) / rel
    home_path = Path(home_root) / rel
    fast_path = Path(fast_root) / rel
    size = fast_path.stat().st_size if fast_path.is_file() else 0
    ensure_parent(home_path)
    if progress:
        progress.start(size)
    _copy(fast_path, home_path, progress, size)
    if progress:
        progress.finish()
    _repoint(view_path, home_path)
    move_log[:] = [e for e in move_log if e.get("rel") != rel]
    undo_log.insert(0, {"type": "move_back", "rel": rel, "view": str(view_path),
                        "home": str(home_path), "fast": str(fast_path),
                        "size": size, "time": _now()})
    prune_empty(fast_path.parent)
    return undo_log[0]


def undo_last(move_log, undo_log, view_root, home_root, fast_root, progress=None):
    """Reverse the most recent per-file move."""
    from comfy_symlink.config import save_undo_log, save_move_log
    if not undo_log:
        return None
    entry = undo_log[0]
    t = entry["type"]
    rel = entry["rel"]
    view_path = Path(view_root) / rel
    home_path = Path(home_root) / rel
    fast_path = Path(fast_root) / rel
    if t == "move_to_fast":
        ensure_parent(home_path)
        if progress:
            progress.start(entry["size"])
        shutil.move(str(fast_path), str(home_path))
        if progress:
            progress.finish()
        _repoint(view_path, home_path)
        move_log[:] = [e for e in move_log if e.get("rel") != rel]
        prune_empty(fast_path.parent)
    elif t == "move_back":
        ensure_parent(fast_path)
        if progress:
            progress.start(entry["size"])
        shutil.move(str(home_path), str(fast_path))
        if progress:
            progress.finish()
        _repoint(view_path, fast_path)
        move_log.append({"rel": rel, "view": str(view_path), "home": str(home_path),
                         "fast": str(fast_path), "size": entry["size"],
                         "time": entry["time"]})
    undo_log.pop(0)
    save_undo_log(undo_log)
    save_move_log(move_log)
    return entry


def reconcile(view_root, home_root, fast_root):
    """Two-way sync between the view folder and the home tier.

    Creates a symlink for every home-tier file missing in the view folder,
    and removes every view symlink whose target no longer exists. Returns
    (created, removed).
    """
    view_root = Path(view_root)
    home_root = Path(home_root)
    fast_root = Path(fast_root)
    home_files = set()
    for dp, _d, fns in os.walk(str(home_root)):
        for fn in fns:
            home_files.add(str((Path(dp) / fn).relative_to(home_root)))
    fast_files = set()
    for dp, _d, fns in os.walk(str(fast_root)):
        for fn in fns:
            fast_files.add(str((Path(dp) / fn).relative_to(fast_root)))
    view_rels = set()
    for dp, _d, fns in os.walk(str(view_root)):
        for fn in fns:
            view_rels.add(str((Path(dp) / fn).relative_to(view_root)))
    created = 0
    for rel in home_files - view_rels:
        vp = view_root / rel
        vp.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(str(home_root / rel), str(vp))
        created += 1
    for rel in (fast_files - view_rels) - home_files:
        vp = view_root / rel
        vp.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(str(fast_root / rel), str(vp))
        created += 1
    removed = 0
    for rel in view_rels:
        vp = view_root / rel
        if vp.is_symlink():
            tgt = Path(os.readlink(str(vp)))
            if not tgt.is_absolute():
                tgt = vp.parent / tgt
            if not tgt.exists():
                vp.unlink()
                removed += 1
    return created, removed


def _same_file(a, b):
    """True when two files have the same size and matching head/tail hash."""
    sa, sb = a.stat().st_size, b.stat().st_size
    if sa != sb:
        return False
    if sa == 0:
        return True
    chunk = 1 << 20
    with open(a, "rb") as fa, open(b, "rb") as fb:
        ha = hashlib.sha256(fa.read(chunk)).hexdigest()
        hb = hashlib.sha256(fb.read(chunk)).hexdigest()
        fa.seek(max(0, sa - chunk))
        fb.seek(max(0, sb - chunk))
        ha += hashlib.sha256(fa.read(chunk)).hexdigest()
        hb += hashlib.sha256(fb.read(chunk)).hexdigest()
    return ha == hb


def setup_tier_mode(view_root, home_root, fast_root):
    """Migrate the view folder to a real folder with per-file symlinks.

    Removes a folder-level symlink at view_root if present, creates the real
    folder, then walks home_root and creates a symlink in view_root for every
    file, pointing at the home-tier real file. An app real file at the same
    relative path is replaced silently when identical to the disk file, or
    renamed to <name>.conflict when it differs. Returns (count, conflicts).
    """
    view_root = Path(view_root)
    home_root = Path(home_root)
    if view_root.is_symlink():
        view_root.unlink()
    view_root.mkdir(parents=True, exist_ok=True)
    count = 0
    conflicts = 0
    for dirpath, _dirnames, filenames in os.walk(str(home_root)):
        rel_dir = os.path.relpath(dirpath, str(home_root))
        view_dir = view_root if rel_dir == "." else view_root / rel_dir
        view_dir.mkdir(parents=True, exist_ok=True)
        for fn in filenames:
            home_file = Path(dirpath) / fn
            view_file = view_dir / fn
            if view_file.is_symlink():
                view_file.unlink()
            elif view_file.exists():
                if _same_file(view_file, home_file):
                    view_file.unlink()
                else:
                    view_file.rename(view_file.with_name(fn + ".conflict"))
                    conflicts += 1
            os.symlink(str(home_file), str(view_file))
            count += 1
    return count, conflicts