"""Textual TUI for the ComfyUI Symlink Manager.

The main page is the folder lifecycle list. Every managed folder shows its
app path, disk path, branch path, mode, and state. Enter on a tiered folder
opens its per-file browser. Setup, prepare, and finish run on selected link
folders. n registers a new folder.

Vocabulary.
  app    the ComfyUI-relative folder ComfyUI reads.
  disk   the storage folder holding real cold files.
  branch the fast tier folder holding real hot files.
  on disk / on branch / in app / other are the tier values for a file.
"""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import ClassVar

from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.containers import Vertical, Horizontal
from textual.screen import Screen, ModalScreen
from textual.widgets import (Button, DataTable, Input, Label, RadioButton,
                             RadioSet, Static)

from comfy_symlink.config import (
    load_config, save_config, load_move_log, save_move_log,
    load_undo_log, save_undo_log,
)
from comfy_symlink.state import entry_state, state_label, file_state, tier_state
from comfy_symlink.tier import (
    move_to_fast, move_back, undo_last, space_check, space_free,
    setup_tier_mode, reconcile,
)
from comfy_symlink.lifecycle import (run_lifecycle_action, edit_maps,
                                     change_base, delete_folder, switch_mode)


def human_size(n):
    if n is None:
        return "-"
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return "%.1f %s" % (n, unit) if unit != "B" else "%d B" % n
        n /= 1024


class _Progress:
    """Adapter so tier functions can call progress.start/finish."""

    def __init__(self, cb):
        self.cb = cb
        self.total = 0

    def start(self, total):
        self.total = total
        self.cb(0, total)

    def finish(self):
        self.cb(self.total, self.total)

    def __call__(self, done, total):
        self.cb(done, total)


GROUP_BG = [
    "#4caf50", "#2196f3", "#f44336", "#ffeb3b",
    "#e91e63", "#00bcd4", "#ff9800", "#9c27b0",
]

TIER_STYLE = {"branch": "magenta", "disk": "green", "app": "yellow",
              "other": "red"}


def _kb(pairs, second=None):
    """Build a two-line key bar Text from (key, desc) pairs."""
    t = Text()
    for row in (pairs, second):
        if row is None:
            continue
        if t.plain:
            t.append("\n")
        for i, (k, d) in enumerate(row):
            if i:
                t.append("   ", style="dim")
            t.append(k, style="bold yellow")
            t.append(" " + d, style="dim")
    return t


def _kbg(groups):
    """Build a key bar Text grouped by scope, one labelled line per group."""
    t = Text()
    for gi, (label, pairs) in enumerate(groups):
        if gi:
            t.append("\n")
        t.append(label + " ", style="bold cyan")
        for i, (k, d) in enumerate(pairs):
            if i:
                t.append("   ", style="dim")
            t.append(k, style="bold yellow")
            t.append(" " + d, style="dim")
    return t


KEYBAR_MAIN = _kbg([
    ("row", [("o", "Open"), ("space", "Select")]),
    ("sel", [("1", "Link"), ("2", "Unlink"), ("3", "Relink")]),
    ("all", [("q", "Quit"), ("r", "Refresh"), ("n", "Register")]),
])
KEYBAR_TIER = _kb(
    [("q", "Back"), ("f", "To branch"), ("b", "To disk"),
     ("s", "Setup tier"), ("u", "Undo")],
    [("y", "Reconcile"), ("h", "Hidden"), ("r", "Refresh"),
     ("space", "Select")])


# --------------------------------------------------------------------------
# Per-file browser (tier mode), drilled into from a folder row
# --------------------------------------------------------------------------

class TierScreen(Screen):
    BINDINGS: ClassVar = [
        ("q", "back", "Back"),
        ("f", "move_branch", "Move to branch"),
        ("b", "move_disk", "Move to disk"),
        ("s", "setup", "Setup tier mode"),
        ("u", "undo", "Undo last move"),
        ("y", "reconcile", "Reconcile symlinks"),
        ("h", "toggle_hidden", "Toggle hidden files"),
        ("r", "refresh", "Refresh"),
        ("space", "toggle", "Toggle selection"),
    ]

    CSS = """
    #title { height: auto; padding: 0 1; text-style: bold; background: $panel; }
    #keybar { height: auto; padding: 0 1; }
    #status { height: auto; padding: 0 1; }
    #files { height: 1fr; }
    """

    def __init__(self, cfg, mapping):
        super().__init__()
        self.cfg = cfg
        self.mapping = mapping
        self.view_root = Path(cfg["base"]) / mapping["app"]
        self.disk_root = Path(mapping["disk"])
        self.branch_root = Path(mapping.get("branch") or cfg["fast_tier_root"])
        self.move_log = load_move_log()
        self.undo_log = load_undo_log()
        self.selected: set[str] = set()
        self._group_map: dict[str, list[str]] = {}
        self._tier_by_rel: dict[str, str] = {}
        self.show_hidden = False
        self._busy = False

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(
                "PER-FILE TIERING  |  app %s  |  disk %s  |  branch %s"
                % (self.mapping["app"], self.disk_root, self.branch_root),
                id="title")
            yield Static("loading...", id="status")
            yield DataTable(id="files", cursor_type="row",
                            cursor_foreground_priority="renderable")
        yield Static(KEYBAR_TIER, id="keybar")

    def on_mount(self) -> None:
        table = self.query_one(DataTable)
        table.add_columns("Path", "Size", "Tier", "Target")
        self.refresh_files()

    def _status(self, msg) -> None:
        self.query_one("#status", Static).update(msg)

    def _footer_status(self):
        free = space_free(self.branch_root) if self.branch_root.exists() else 0
        moved = sum(e["size"] for e in self.move_log)
        t = Text()
        t.append("app   ", style="bold cyan")
        t.append("the folder ComfyUI reads:  ", style="cyan")
        t.append(str(self.view_root) + "\n", style="cyan")
        t.append("disk  ", style="bold green")
        t.append("cold files live here:  ", style="green")
        t.append(str(self.disk_root) + "\n", style="green")
        t.append("branch ", style="bold magenta")
        t.append("hot files live here:  ", style="magenta")
        t.append(str(self.branch_root) + "\n", style="magenta")
        t.append("free  ", style="bold yellow")
        t.append("free space on branch:  ", style="yellow")
        t.append(human_size(free) + "\n", style="yellow")
        t.append("moved ", style="bold blue")
        t.append("files on branch:  ", style="blue")
        t.append(human_size(moved) + " (" + str(len(self.move_log)) + ")\n",
                 style="blue")
        t.append("setup ", style="bold")
        setup = ("done" if (self.view_root.is_dir()
                            and not self.view_root.is_symlink())
                 else "not run")
        t.append(setup, style="green" if setup == "done" else "red")
        t.append("  hidden: " + ("shown" if self.show_hidden else "hidden"),
                 style="dim")
        t.append("\n")
        t.append("tier  ", style="bold")
        t.append("on disk = real file on disk   on branch = real file on branch"
                 "   in app = real file in app   other = elsewhere", style="dim")
        return t

    @work(thread=True, exclusive=True)
    def refresh_files(self) -> None:
        files = []
        if self.view_root.is_dir() and not self.view_root.is_symlink():
            for dirpath, _d, filenames in os.walk(str(self.view_root)):
                for fn in filenames:
                    if not self.show_hidden and (
                            fn.startswith(".") or fn.startswith("._")):
                        continue
                    p = Path(dirpath) / fn
                    rel = str(p.relative_to(self.view_root))
                    info = file_state(p)
                    tier = tier_state(p, self.disk_root, self.branch_root)
                    parent = Path(rel).parent
                    group = "" if parent == Path(".") else str(parent)
                    files.append((rel, info["size"], tier,
                                  str(info["target"] or ""), group))
        groups: dict[str, list] = {}
        tier_by_rel: dict[str, str] = {}
        for rel, size, tier, target, group in files:
            groups.setdefault(group, []).append((rel, size, tier, target))
            tier_by_rel[rel] = tier
        self._tier_by_rel = tier_by_rel
        rows = []
        group_map: dict[str, list[str]] = {}
        for gi, group in enumerate(sorted(groups, key=lambda g: (g == "", g))):
            members = groups[group]
            total = sum(m[1] for m in members)
            label = (group + "/") if group else "(root)"
            key = "group:" + group
            group_map[key] = [m[0] for m in members]
            bg = GROUP_BG[gi % len(GROUP_BG)]
            rows.append((label, human_size(total), "%d files" % len(members),
                         "", key, True, bg))
            for rel, size, tier, target in sorted(members, key=lambda m: m[0]):
                rows.append((rel, human_size(size), tier, target, rel, False, bg))
        self._group_map = group_map

        def render() -> None:
            table = self.query_one(DataTable)
            cursor_key = None
            if table.row_count:
                try:
                    cursor_key = table.coordinate_to_cell_key(
                        table.cursor_coordinate).row_key.value
                except Exception:
                    cursor_key = None
            table.clear()
            for label, size, tier, target, key, is_header, bg in rows:
                if is_header:
                    s = "bold black on " + bg
                    table.add_row(Text(label, style=s), Text(size, style=s),
                                  Text(tier, style=s), Text(target, style=s),
                                  key=key)
                else:
                    mark = "*" if key in self.selected else " "
                    s = "black on " + bg
                    table.add_row(Text(mark + label, style=s),
                                  Text(size, style=s), Text(tier, style=s),
                                  Text(target, style=s), key=key)
            if cursor_key is not None:
                try:
                    table.move_cursor(row=table.get_row_index(cursor_key))
                except Exception:
                    pass
            self._status(self._footer_status())
            self.update_keybar()

        self.app.call_from_thread(render)

    def _eff_tiers(self):
        tiers = []
        key = self._selected_rel()
        if key and not key.startswith("group:"):
            tiers.append(self._tier_by_rel.get(key))
        tiers.extend(self._tier_by_rel.get(r) for r in self.selected)
        return [t for t in tiers if t]

    def update_keybar(self) -> None:
        eff = [t for t in self._eff_tiers() if t]
        f_dim = (not eff) or all(t == "branch" for t in eff)
        b_dim = (not eff) or all(t == "disk" for t in eff)
        u_dim = not self.undo_log
        s_dim = self.view_root.is_dir() and not self.view_root.is_symlink()
        t = Text()
        t.append("row ", style="bold cyan")
        t.append("space", style="bold yellow")
        t.append(" Select   ", style="dim")
        t.append("h", style="bold yellow")
        t.append(" Hidden\n", style="dim")
        t.append("sel ", style="bold cyan")
        for k, d, dim in (("f", "To branch", f_dim), ("b", "To disk", b_dim),
                          ("u", "Undo", u_dim)):
            t.append(k, style="dim" if dim else "bold yellow")
            t.append(" " + d + "   ", style="dim")
        t.append("\n")
        t.append("all ", style="bold cyan")
        for k, d, dim in (("q", "Back", False), ("r", "Refresh", False),
                          ("s", "Setup", s_dim), ("y", "Reconcile", False)):
            t.append(k, style="dim" if dim else "bold yellow")
            t.append(" " + d + "   ", style="dim")
        self.query_one("#keybar", Static).update(t)

    def on_data_table_row_highlighted(self, event) -> None:
        self.update_keybar()

    def _selected_rel(self):
        table = self.query_one(DataTable)
        if table.row_count == 0:
            return None
        return table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value

    def action_back(self) -> None:
        self.app.pop_screen()

    def action_refresh(self) -> None:
        self.refresh_files()

    def action_toggle_hidden(self) -> None:
        self.show_hidden = not self.show_hidden
        self.refresh_files()

    def action_toggle(self) -> None:
        key = self._selected_rel()
        if key is None:
            return
        if key.startswith("group:"):
            rels = self._group_map.get(key, [])
        else:
            rels = [key]
        if all(r in self.selected for r in rels):
            for r in rels:
                self.selected.discard(r)
        else:
            for r in rels:
                self.selected.add(r)
        self.refresh_files()

    def _targets(self):
        key = self._selected_rel()
        if key and key.startswith("group:"):
            return list(self._group_map.get(key, []))
        if key:
            return [key]
        return sorted(self.selected)

    def _make_progress(self, label: str):
        last = [0.0]

        def on_progress(done: int, total: int) -> None:
            now = time.monotonic()
            if now - last[0] < 0.25 and done < total:
                return
            last[0] = now
            pct = done * 100 // total if total else 0
            mb = done / (1 << 20)

            def update() -> None:
                self._status("%s: %d MB (%d%%)" % (label, mb, pct))

            self.app.call_from_thread(update)

        return on_progress

    @work(thread=True)
    def _do_move(self, kind: str, rels: list) -> None:
        self._busy = True
        try:
            if kind == "branch":
                total = sum(file_state(self.disk_root / r)["size"] for r in rels)
                ok, free = space_check(self.branch_root, total)
                if not ok:
                    self.app.call_from_thread(self._status,
                                              "not enough space, need %s have %s"
                                              % (human_size(total), human_size(free)))
                    return
                for r in rels:
                    move_to_fast(r, self.view_root, self.disk_root,
                                 self.branch_root, self.move_log, self.undo_log,
                                 progress=_Progress(self._make_progress("moving")))
            else:
                for r in rels:
                    move_back(r, self.view_root, self.disk_root,
                              self.branch_root, self.move_log, self.undo_log,
                              progress=_Progress(self._make_progress("moving back")))
            save_move_log(self.move_log)
            save_undo_log(self.undo_log)

            def finish() -> None:
                self.selected.clear()
                self._status("%s %d file(s)" % (kind, len(rels)))
                self.refresh_files()

            self.app.call_from_thread(finish)
        finally:
            self._busy = False

    def action_move_branch(self) -> None:
        if self._busy:
            return
        rels = self._targets()
        if rels:
            self._do_move("branch", rels)

    def action_move_disk(self) -> None:
        if self._busy:
            return
        rels = [r for r in self._targets()
                if tier_state(self.view_root / r, self.disk_root,
                              self.branch_root) == "branch"]
        if rels:
            self._do_move("disk", rels)

    @work(thread=True)
    def _do_setup(self) -> None:
        count, conflicts = setup_tier_mode(self.view_root, self.disk_root,
                                           self.branch_root)

        def finish() -> None:
            self._status("setup tier mode, %d symlinks, %d conflicts"
                         % (count, conflicts))
            self.refresh_files()

        self.app.call_from_thread(finish)

    def action_setup(self) -> None:
        if not self._busy:
            self._do_setup()

    @work(thread=True)
    def _do_undo(self) -> None:
        entry = undo_last(self.move_log, self.undo_log, self.view_root,
                          self.disk_root, self.branch_root)
        save_move_log(self.move_log)
        save_undo_log(self.undo_log)

        def finish() -> None:
            self._status("undid %s" % entry["type"] if entry else "nothing to undo")
            self.refresh_files()

        self.app.call_from_thread(finish)

    def action_undo(self) -> None:
        if not self._busy:
            self._do_undo()

    @work(thread=True)
    def _do_reconcile(self) -> None:
        created, removed = reconcile(self.view_root, self.disk_root,
                                     self.branch_root)

        def finish() -> None:
            self._status("reconcile: %d created, %d removed" % (created, removed))
            self.refresh_files()

        self.app.call_from_thread(finish)

    def action_reconcile(self) -> None:
        if not self._busy:
            self._do_reconcile()


# --------------------------------------------------------------------------
# Register screen: add a new folder
# --------------------------------------------------------------------------

class RegisterScreen(ModalScreen):
    BINDINGS: ClassVar = [("escape", "cancel", "Cancel")]

    CSS = """
    RegisterScreen { align: center middle; }
    #reg { width: 72; height: auto; padding: 1 2; border: round $primary; }
    #reg .title { text-style: bold; color: $primary; margin-bottom: 1; }
    #reg Horizontal { height: auto; margin-bottom: 1; }
    #reg Horizontal Label { width: 8; height: 1; content-align: left middle; }
    #reg Input { width: 1fr; }
    #regbtns { height: auto; align: right middle; margin-top: 1; }
    #regfoot { height: 1; color: $text-muted; margin-top: 1; }
    #regstatus { height: 1; color: $error; }
    """

    def __init__(self, cfg):
        super().__init__()
        self.cfg = cfg

    def compose(self) -> ComposeResult:
        with Vertical(id="reg"):
            yield Label("Register folder", classes="title")
            with Horizontal():
                yield Label("app")
                yield Input(placeholder="path relative to base, e.g. models", id="app")
            with Horizontal():
                yield Label("disk")
                yield Input(placeholder="/mnt/SSD 512GB/models", id="disk")
            with Horizontal():
                yield Label("branch")
                yield Input(placeholder="/mnt/AI/models  (tier only)", id="branch")
            with Horizontal():
                yield Label("mode")
                with RadioSet(id="modeset"):
                    yield RadioButton("link", id="mode_link", value=True)
                    yield RadioButton("tier", id="mode_tier")
            yield Label("", id="regstatus")
            with Horizontal(id="regbtns"):
                yield Button("Save", id="save", variant="primary")
                yield Button("Cancel", id="cancel")
            yield Static("esc cancel", id="regfoot")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "cancel":
            self.app.pop_screen()
            return
        app = self.query_one("#app", Input).value.strip()
        disk = self.query_one("#disk", Input).value.strip()
        branch = self.query_one("#branch", Input).value.strip()
        mode = "tier" if self.query_one("#mode_tier", RadioButton).value else "link"
        if not app or not disk:
            self.query_one("#regstatus", Label).update("app and disk are required")
            return
        if not Path(disk).is_dir():
            self.query_one("#regstatus", Label).update("disk folder does not exist")
            return
        entry = {"app": app, "disk": disk, "mode": mode}
        if branch:
            entry["branch"] = branch
        self.cfg["maps"].append(entry)
        save_config(self.cfg)
        self.app.pop_screen()

    def action_cancel(self) -> None:
        self.app.pop_screen()


# --------------------------------------------------------------------------
# Main page: folder lifecycle list
# --------------------------------------------------------------------------

class SymlinkApp(App):
    CSS = """
    #title { height: auto; padding: 0 1; text-style: bold; background: $panel; }
    #keybar { height: auto; padding: 0 1; }
    #status { height: auto; padding: 0 1; }
    #folders { height: 1fr; }
    """

    BINDINGS: ClassVar = [
        ("q", "quit", "Quit"),
        ("o", "open", "Open folder"),
        ("space", "toggle", "Toggle selection"),
        ("1", "setup", "Setup"),
        ("2", "prepare", "Prepare"),
        ("3", "finish", "Finish"),
        ("r", "refresh", "Refresh"),
        ("n", "register", "Register folder"),
        ("d", "delete", "Delete folder"),
        ("m", "mode", "Switch mode"),
        ("a", "select_all", "Select all"),
    ]

    def __init__(self, cfg):
        super().__init__()
        self.cfg = cfg
        self.selected: set[int] = set()

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static("FOLDER LIFECYCLE  |  all managed folders", id="title")
            yield Static("loading...", id="status")
            yield DataTable(id="folders", cursor_type="row",
                            cursor_foreground_priority="renderable")
        yield Static(KEYBAR_MAIN, id="keybar")

    def on_mount(self) -> None:
        table = self.query_one(DataTable)
        table.add_columns("App", "Disk", "Branch", "Mode", "Status")
        self.refresh_folders()

    def _status(self, msg) -> None:
        self.query_one("#status", Static).update(msg)

    def _cursor_is_tier(self) -> bool:
        i = self._cursor_index()
        return (i is not None and i < len(self.cfg["maps"])
                and self.cfg["maps"][i].get("mode") == "tier")

    def update_keybar(self) -> None:
        tier = self._cursor_is_tier()
        open_style = "dim" if not tier else "bold yellow"
        space_style = "bold yellow"
        sel_has_tier = (any(self.cfg["maps"][i].get("mode") == "tier"
                            for i in self.selected)
                        or self._cursor_is_tier())
        sel_style = "dim" if sel_has_tier else "bold yellow"
        t = Text()
        t.append("row ", style="bold cyan")
        t.append("o", style=open_style)
        t.append(" Open   ", style="dim")
        t.append("space", style=space_style)
        t.append(" Select\n", style="dim")
        t.append("sel ", style="bold cyan")
        for k, d in (("1", "Link"), ("2", "Unlink"), ("3", "Relink")):
            t.append(k, style=sel_style)
            t.append(" " + d + "   ", style="dim")
        t.append("\n")
        t.append("all ", style="bold cyan")
        for k, d in (("q", "Quit"), ("r", "Refresh"), ("n", "Register"),
                     ("d", "Delete"), ("m", "Mode"), ("a", "Select all")):
            t.append(k, style="bold yellow")
            t.append(" " + d + "   ", style="dim")
        self.query_one("#keybar", Static).update(t)

    def on_data_table_row_highlighted(self, event) -> None:
        self.update_keybar()

    def _footer_status(self):
        t = Text()
        t.append("base    ", style="bold cyan")
        t.append(str(self.cfg["base"]) + "\n", style="cyan")
        t.append("folders ", style="bold green")
        t.append("%d total  " % len(self.cfg["maps"]), style="green")
        t.append("%d selected" % len(self.selected), style="yellow")
        t.append("\n")
        tiers = sum(1 for m in self.cfg["maps"] if m.get("mode") == "tier")
        links = len(self.cfg["maps"]) - tiers
        t.append("modes   ", style="bold magenta")
        t.append("%d tier  " % tiers, style="magenta")
        t.append("%d link" % links, style="green")
        t.append("\n")
        t.append("cols    ", style="bold")
        t.append("Status: linked=symlink  broken=missing target  "
                 "unlinked=prepared  unset=not linked  -=tier", style="dim")
        return t

    @work(thread=True, exclusive=True)
    def refresh_folders(self) -> None:
        base = Path(self.cfg["base"])
        self.selected = {i for i in self.selected if i < len(self.cfg["maps"])}
        rows = []
        for i, m in enumerate(self.cfg["maps"]):
            tier = m.get("mode") == "tier"
            st = entry_state(base, m["app"])
            if tier:
                status, sstyle = "-", "dim"
            elif st["symlink"]:
                if st["target"] and not Path(st["target"]).exists():
                    status, sstyle = "broken", "red"
                else:
                    status, sstyle = "linked", "green"
            elif st["hidden"]:
                status, sstyle = "unlinked", "yellow"
            else:
                status, sstyle = "unset", "dim"
            mark = "* " if i in self.selected else ""
            rows.append((
                (
                    Text(mark + m["app"], style="cyan"),
                    Text(m["disk"], style="green"),
                    Text(m.get("branch", "") or "-",
                         style="magenta" if m.get("branch") else "dim"),
                    Text(m.get("mode", "link"),
                         style="magenta" if tier else "green"),
                    Text(status, style=sstyle),
                ),
                i))

        def render() -> None:
            table = self.query_one(DataTable)
            cursor_key = None
            if table.row_count:
                try:
                    cursor_key = table.coordinate_to_cell_key(
                        table.cursor_coordinate).row_key.value
                except Exception:
                    cursor_key = None
            table.clear()
            for cells, i in rows:
                table.add_row(*cells, key=str(i))
            if cursor_key is not None:
                try:
                    table.move_cursor(row=table.get_row_index(cursor_key))
                except Exception:
                    pass
            self._status(self._footer_status())
            self.update_keybar()

        self.call_from_thread(render)

    def _cursor_index(self):
        table = self.query_one(DataTable)
        if table.row_count == 0:
            return None
        return int(table.coordinate_to_cell_key(
            table.cursor_coordinate).row_key.value)

    def action_refresh(self) -> None:
        self.refresh_folders()

    def action_delete(self) -> None:
        targets = set(self.selected)
        if not targets:
            i = self._cursor_index()
            if i is None:
                self._status("nothing selected")
                return
            targets = {i}
        n = len(targets)
        move_log = load_move_log()
        undo_log = load_undo_log()
        for i in sorted(targets, reverse=True):
            delete_folder(Path(self.cfg["base"]), self.cfg["maps"][i],
                          move_log, undo_log)
            self.cfg["maps"].pop(i)
        save_config(self.cfg)
        save_move_log(move_log)
        save_undo_log(undo_log)
        self.selected = set()
        self.refresh_folders()
        self._status("deleted %d folder(s)" % n)

    def action_mode(self) -> None:
        if not self.selected:
            self._status("nothing selected")
            return
        move_log = load_move_log()
        undo_log = load_undo_log()
        for i in sorted(self.selected):
            switch_mode(Path(self.cfg["base"]), self.cfg["maps"][i],
                        move_log, undo_log)
        save_config(self.cfg)
        save_move_log(move_log)
        save_undo_log(undo_log)
        self.refresh_folders()
        self._status("mode switched")

    def action_select_all(self) -> None:
        all_idx = set(range(len(self.cfg["maps"])))
        if self.selected == all_idx:
            self.selected = set()
        else:
            self.selected = all_idx
        self.refresh_folders()
        self._status("selected all" if self.selected else "cleared selection")

    def action_toggle(self) -> None:
        i = self._cursor_index()
        if i is None:
            return
        if i in self.selected:
            self.selected.discard(i)
        else:
            self.selected.add(i)
        self.refresh_folders()

    def action_open(self) -> None:
        i = self._cursor_index()
        if i is None:
            return
        m = self.cfg["maps"][i]
        if m.get("mode") == "tier":
            self.push_screen(TierScreen(self.cfg, m))

    def _run(self, action: str) -> None:
        link_maps = [m for m in self.cfg["maps"]
                     if m.get("mode", "link") == "link"]
        link_idx = {m["app"]: j for j, m in enumerate(link_maps)}
        sel = set()
        for i in self.selected:
            m = self.cfg["maps"][i]
            if m.get("mode", "link") == "link":
                sel.add(link_idx[m["app"]])
        run_lifecycle_action(self.cfg, link_maps, sel, action)
        self._status("%s done" % action)
        self.refresh_folders()

    def action_setup(self) -> None:
        self._run("setup")

    def action_prepare(self) -> None:
        self._run("prepare")

    def action_finish(self) -> None:
        self._run("finish")

    def action_register(self) -> None:
        self.push_screen(RegisterScreen(self.cfg))


def run_tui(cfg):
    SymlinkApp(cfg).run()