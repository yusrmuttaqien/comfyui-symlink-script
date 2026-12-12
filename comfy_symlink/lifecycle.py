"""Folder-level lifecycle operations and mapping editors.

These manage the link-mode mappings (input, output, workflows) around a git
pull. Setup creates the folder-level symlinks. Prepare hides them and restores
_old so git pull sees real folders. Finish archives the git folders and puts
the symlinks back.
"""
import os
import shutil
from pathlib import Path

from comfy_symlink.config import save_config
from comfy_symlink.tier import (move_back, ensure_parent, prune_empty,
                                setup_tier_mode)


def run_lifecycle_action(cfg, maps, selected, action):
    """Run setup, prepare, or finish on the selected link-mode mappings."""
    base = Path(cfg["base"])
    for i in sorted(selected):
        if i >= len(maps):
            continue
        m = maps[i]
        p = base / m["app"]
        target = m["disk"]
        parent = p.parent
        if not parent.is_dir():
            parent.mkdir(parents=True, exist_ok=True)
        if action == "setup":
            if p.is_symlink():
                continue
            if p.is_dir():
                old = p.with_name(p.name + "_old")
                if old.exists():
                    continue
                p.rename(old)
            os.symlink(target, p)
        elif action == "prepare":
            hidden = p.with_name(p.name + "_symlink")
            old = p.with_name(p.name + "_old")
            if p.is_symlink():
                p.rename(hidden)
            if old.is_dir():
                old.rename(p)
        elif action == "finish":
            hidden = p.with_name(p.name + "_symlink")
            old = p.with_name(p.name + "_old")
            if p.is_dir() and not p.is_symlink():
                if old.is_dir():
                    shutil.rmtree(old)
                p.rename(old)
            if hidden.is_symlink():
                hidden.rename(p)


def delete_folder(base, m, move_log, undo_log):
    """Remove a managed folder. Link drops the symlink and restores _old.
    Tier returns branch files to disk, drops per-file symlinks, removes the
    real folder. The disk folder and its files are kept in both cases."""
    p = Path(base) / m["app"]
    if m.get("mode") == "tier":
        disk = Path(m["disk"])
        branch = Path(m["branch"]) if m.get("branch") else None
        if p.is_dir() and not p.is_symlink():
            for f in sorted(p.rglob("*")):
                if f.is_symlink():
                    rel = str(f.relative_to(p))
                    tgt = Path(os.readlink(f))
                    if branch is not None and tgt.is_relative_to(branch):
                        move_back(rel, p, disk, branch, move_log, undo_log)
                    f.unlink()
                elif f.is_file():
                    rel = f.relative_to(p)
                    dst = disk / rel
                    ensure_parent(dst)
                    shutil.move(str(f), str(dst))
            for d in sorted(p.rglob("*"), reverse=True):
                if d.is_dir():
                    prune_empty(d)
            prune_empty(p)
    else:
        hidden = p.with_name(p.name + "_symlink")
        old = p.with_name(p.name + "_old")
        if p.is_symlink():
            p.unlink()
        if hidden.is_symlink():
            hidden.unlink()
        if old.is_dir():
            old.rename(p)


def switch_mode(base, m, move_log, undo_log):
    """Flip a folder between link and tier. link to tier removes the folder
    symlink and builds a real folder of per-file symlinks. tier to link moves
    branch and app-only files to disk, drops per-file symlinks, removes the
    real folder, and recreates the folder-level symlink to disk."""
    p = Path(base) / m["app"]
    disk = Path(m["disk"])
    branch = Path(m["branch"]) if m.get("branch") else None
    if m.get("mode", "link") == "link":
        setup_tier_mode(p, disk, branch)
        m["mode"] = "tier"
    else:
        if p.is_dir() and not p.is_symlink():
            for f in sorted(p.rglob("*")):
                if f.is_symlink():
                    rel = str(f.relative_to(p))
                    tgt = Path(os.readlink(f))
                    if branch is not None and tgt.is_relative_to(branch):
                        move_back(rel, p, disk, branch, move_log, undo_log)
                    f.unlink()
                elif f.is_file():
                    rel = f.relative_to(p)
                    dst = disk / rel
                    ensure_parent(dst)
                    shutil.move(str(f), str(dst))
            for d in sorted(p.rglob("*"), reverse=True):
                if d.is_dir():
                    prune_empty(d)
            prune_empty(p)
        if not p.exists():
            os.symlink(disk, p)
        m["mode"] = "link"


def edit_maps(cfg):
    """Interactive add/remove of mappings, persisted to symlink_map.json."""
    from rich.console import Console
    from rich.table import Table
    console = Console()
    maps = cfg["maps"]
    while True:
        console.print(Table.from_rows(
            header=["#", "App", "Disk", "Mode"],
            rows=[[str(i), m["app"], m["disk"], m.get("mode", "link")]
                  for i, m in enumerate(maps)]))
        cmd = console.input("[dim]a add | r remove | q done: [/]")
        if cmd == "q":
            break
        if cmd == "a":
            app = console.input("App path: ")
            disk = console.input("Disk path: ")
            mode = console.input("Mode tier/link [link]: ") or "link"
            maps.append({"app": app, "disk": disk, "mode": mode})
        elif cmd == "r":
            try:
                idx = int(console.input("Index to remove: "))
                if 0 <= idx < len(maps):
                    maps.pop(idx)
            except ValueError:
                pass
    save_config(cfg)


def change_base(cfg):
    """Prompt for a new base directory and persist it."""
    from rich.console import Console
    console = Console()
    raw = console.input("New base directory [" + cfg["base"] + "]: ")
    nb = Path(raw).expanduser().resolve() if raw else Path(cfg["base"])
    if nb.is_dir():
        cfg["base"] = str(nb)
        save_config(cfg)