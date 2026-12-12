"""CLI entry point for the ComfyUI Symlink Manager."""
import argparse
from pathlib import Path

from comfy_symlink.config import load_config, save_config, use_config_path
from comfy_symlink.tui import run_tui


def main():
    parser = argparse.ArgumentParser(description="ComfyUI Symlink Manager")
    parser.add_argument("--base", type=Path, default=None,
                        help="Base directory for relative local paths")
    parser.add_argument("--config", type=Path, default=None,
                        help="Config file to load and save (default symlink_map.json)")
    args = parser.parse_args()
    if args.config:
        use_config_path(args.config)
    cfg = load_config()
    if args.base:
        cfg["base"] = str(args.base.resolve())
        save_config(cfg)
    run_tui(cfg)


if __name__ == "__main__":
    main()