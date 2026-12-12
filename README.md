# comfyui-symlink-script

A textual TUI that manages ComfyUI model folders with a two-layer scheme:
a folder-level lifecycle on the main page, and per-file tiering in a
drill-down view.

## Layers

- app: the folder ComfyUI reads.
- disk: the storage folder holding real cold files.
- branch: the fast tier folder holding real hot files.

A folder runs in link mode (one folder-level symlink to disk) or tier mode
(a real folder of per-file symlinks, each pointing at disk or branch).

## Main page keys

- o open tier view, space select, a select all
- 1 link, 2 unlink, 3 relink
- d delete, m switch mode, n register, r refresh, q quit

## Per-file view keys

- f to branch, b to disk, s setup, u undo, y reconcile, h hidden
- space select, r refresh, q back

Reconcile (y) walks both the disk and the branch folder. It creates a symlink
for every file missing from the app folder and removes symlinks whose target is
gone, so a new file dropped into either tier appears after a reconcile.

## Install

    python3 -m venv venv
    venv/bin/pip install -r requirements.txt
    venv/bin/python comfyui_symlink_tui.py

State lives in three files that share one folder: symlink_map.json holds the
app to disk to branch mapping, move_log.json and undo_log.json hold the move
history. By default they sit beside the script. The filesystem is the source of
truth for per-file tier.

Use --config to point the whole set at another folder:

    venv/bin/python comfyui_symlink_tui.py --config /path/to/state/alt.json

The config and both logs are then read and written inside /path/to/state.