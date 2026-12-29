"""Command-line entry point: `python -m radar`."""

from __future__ import annotations

import argparse
import json
import logging
import sys

from radar import __version__

# The watcher shares this module, so everything heavy is imported inside the commands.


def _setup_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)-5s %(name)s · %(message)s",
        datefmt="%H:%M:%S",
    )


def _build_worker(args: argparse.Namespace, *, need_db: bool = False):
    from radar.config import load_settings
    from radar.db import Database
    from radar.profile import load_profile
    from radar.worker import Worker

    settings = load_settings()
    if getattr(args, "profile", None):
        settings.profile = args.profile
    if need_db and not settings.database_url:
        raise SystemExit("error: DATABASE_URL is not set")
    db = Database(settings.database_url) if settings.database_url else None
    return Worker(settings, load_profile(settings.profile), db, getattr(args, "dry_run", False))


def _cmd_init_db(args: argparse.Namespace) -> int:
    from radar.worker import SCHEMA_PATH

    _build_worker(args, need_db=True).db.migrate(SCHEMA_PATH.read_text(encoding="utf-8"))
    print("schema is up to date ✓")
    return 0


def _cmd_list_profiles(args: argparse.Namespace) -> int:
    from radar.profile import PROFILES_DIR, load_profile

    profiles = sorted(PROFILES_DIR.glob("*.yaml"))
    if not profiles:
        print(f"no profiles found in {PROFILES_DIR}")
        return 1
    print(f"profiles in {PROFILES_DIR}:")
    for path in profiles:
        try:
            p = load_profile(path.stem)
            print(f"  • {p.name:<35} {p.description}")
        except Exception as exc:
            print(f"  ! {path.stem:<35} (load error: {exc})")
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    from radar import watch

    if args.profile:
        import os

        os.environ["PROFILE"] = args.profile  # inherited by the worker processes
    if not (args.once or args.dry_run):
        watch.main()
        return 0

    # A single check runs in this process, which keeps it easy to debug.
    worker = _build_worker(args)
    watcher = watch.Watcher(worker.bootstrap(), worker=lambda task, payload: worker.process(payload))
    watcher.tick()
    if not args.dry_run:
        watcher.flush()
    return 0


def _cmd_worker(args: argparse.Namespace) -> int:
    payload = json.loads(sys.stdin.read() or "{}")
    worker = _build_worker(args)
    if args.task == "bootstrap":
        json.dump(worker.bootstrap(), sys.stdout)
    elif args.task == "process":
        worker.process(payload)
    elif args.task == "sweep":
        worker.process({"hours": payload.get("hours")})
        worker.sweep(payload.get("market"))
    elif args.task == "telegram":
        worker.telegram()
    return 0


def _cmd_sweep(args: argparse.Namespace) -> int:
    _build_worker(args, need_db=True).sweep()
    return 0


def _cmd_tag(args: argparse.Namespace) -> int:
    done = _build_worker(args, need_db=True).tag_backlog(args.limit)
    print(f"tagged {done} listings")
    return 0


def _cmd_export(args: argparse.Namespace) -> int:
    from radar.export import export

    count = export(_build_worker(args, need_db=True).db, args.format, sys.stdout, args.include_personal)
    print(f"exported {count} listings", file=sys.stderr)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="radar",
        description="Kamernet Radar — real-time rental scraper with LLM scoring and multi-channel notifications.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("-v", "--verbose", action="store_true", help="enable debug logging")

    subparsers = parser.add_subparsers(dest="command")

    run_parser = subparsers.add_parser("run", help="scrape continuously (default)")
    run_parser.add_argument("--once", action="store_true", help="run a single check and exit")
    run_parser.add_argument(
        "--profile",
        help="profile name (e.g. 'generic') or path to a YAML file; overrides PROFILE env",
    )
    run_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="run a single check without notifications or DB writes",
    )
    run_parser.set_defaults(func=_cmd_run)

    subparsers.add_parser(
        "init-db", help="run schema.sql against DATABASE_URL to create tables"
    ).set_defaults(func=_cmd_init_db)

    subparsers.add_parser("list-profiles", help="list available profiles").set_defaults(
        func=_cmd_list_profiles
    )

    subparsers.add_parser(
        "sweep", help="compare the database with Kamernet's sitemap once: online status, edits, market totals"
    ).set_defaults(func=_cmd_sweep)

    tag_parser = subparsers.add_parser(
        "tag", help="read facts from stored descriptions with a decision model"
    )
    tag_parser.add_argument("--limit", type=int, default=1000)
    tag_parser.set_defaults(func=_cmd_tag)

    export_parser = subparsers.add_parser("export", help="write all listings to stdout as CSV or JSON lines")
    export_parser.add_argument("--format", choices=["csv", "jsonl"], default="csv")
    export_parser.add_argument(
        "--include-personal", action="store_true", help="also export landlord names, ids and house numbers"
    )
    export_parser.set_defaults(func=_cmd_export)

    worker_parser = subparsers.add_parser("worker")  # started by the watcher, not by people
    worker_parser.add_argument("task", choices=["bootstrap", "process", "sweep", "telegram"])
    worker_parser.set_defaults(func=_cmd_worker)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _setup_logging(args.verbose)

    if not args.command:
        # Default: run continuously, load profile from env
        args.command = "run"
        args.once = False
        args.profile = None
        args.dry_run = False
        args.func = _cmd_run

    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
