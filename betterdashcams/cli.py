"""`bdc` command line entry point.

Each feature registers its own subcommands here with one line.
"""

from __future__ import annotations

import argparse
import os
import sys

from . import __version__, runtime
from .ffmpeg import FFmpegError


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bdc", description="Better dashcam footage tools.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)
    from . import extras  # optional downloads in the packaged app (registered first: fewer merge conflicts)
    extras.add_parser(sub)
    from . import updater  # bdc update (GitHub main)
    updater.add_parser(sub)

    from .combine import command as combine_cmd
    combine_cmd.add_parser(sub)
    from .transcribe import cli as transcribe_cmd
    transcribe_cmd.add_parser(sub)
    from .highlights import command as highlights_cmd
    highlights_cmd.add_parser(sub)
    from .importer import command as import_cmd
    import_cmd.add_parser(sub)
    from .search import command as search_cmd
    search_cmd.add_parser(sub)
    from .export import command as export_cmd
    export_cmd.add_parser(sub)
    from .report import command as report_cmd
    report_cmd.add_parser(sub)
    from .stats import command as stats_cmd
    stats_cmd.add_parser(sub)
    from . import synthetic
    synthetic.add_parser(sub)
    g = sub.add_parser("gui", help="open the desktop app (needs: pip install -e '.[gui]')")
    g.set_defaults(func=lambda args: __import__("betterdashcams.gui", fromlist=["main"]).main([]))
    # Other features: add `from .<feature> import command; command.add_parser(sub)` here.

    return parser


def main(argv: list[str] | None = None) -> int:
    runtime.setup()
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["_pip"]:  # packaged app: pip for `bdc extras` (not shown in --help)
        from .extras import run_pip
        return run_pip(argv[1:])
    if os.environ.get("BDC_OWN_PROCESS_GROUP") and hasattr(os, "setpgrp"):
        # Started by the GUI: lead a process group of our own so a Cancel can
        # stop the ffmpeg children as well (see gui/jobs.py kill_tree).
        try:
            os.setpgrp()
        except OSError:
            pass
    if os.environ.get("BDC_PARENT_PID"):
        from .parentwatch import watch_parent
        watch_parent()  # the app crashed or was force-quit: don't run on unseen
    args = build_parser().parse_args(argv)
    try:
        return args.func(args) or 0
    except FFmpegError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
