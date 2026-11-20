"""``python -m evalloop check <path>`` -- the one-shot M1 command.

A thin argument layer over :func:`evalloop.run.check`; all the work is there. The three exit codes
are the driver's honest outcomes (``AGENT.md`` / ``USER_EXPERIENCE.md``): 0 clean, 1 a problem
found, 2 nothing could be decided.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from evalloop.connect.scan import inspect_sqlite, render_scan, scan
from evalloop.run import RunResult, check
from evalloop.session import Session


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="evalloop", description="Evaluate a repository, honestly.")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("check", help="run the whole loop on a path and write summary.md")
    run.add_argument("path", help="the file or repository to evaluate")
    run.add_argument("--store", required=True, help="directory for the metric store and summary.md")
    run.add_argument("--out", default=None, help="where to write summary.md (default: <store>/summary.md)")
    run.add_argument("--seed", type=int, default=0, help="seed for a deterministic run id and sandbox")
    run.add_argument(
        "--no-llm",
        action="store_true",
        default=True,
        help="grade on harvested oracles only, with zero egress (the M1 default and guarantee)",
    )
    run.add_argument("--wall-seconds", type=float, default=30.0, help="per-grading wall-clock cap")
    run.add_argument(
        "--calibrate-native",
        action="store_true",
        help="also run the repo's own pytest once, OUTSIDE the sandbox; a sandbox failure whose test passes "
        "there is reported inconclusive (environment), not as a problem",
    )
    run.add_argument("--native-seconds", type=float, default=300.0, help="wall-clock cap for the native run")
    run.add_argument(
        "--install",
        action="store_true",
        help="when the tests need packages that aren't installed, build an EvalLoop environment for the project "
        "(~/.evalloop/envs) and install them from PyPI; your project and your Python are not changed",
    )

    conn = sub.add_parser("connect", help="discover the databases and vector stores a repo talks to")
    conn.add_argument("path", help="the repository to scan (nothing is opened)")

    probe = sub.add_parser("probe", help="open a local SQLite file read-only and describe it")
    probe.add_argument("--sqlite", required=True, help="path to a local SQLite file")
    probe.add_argument("--endpoint", default=None, help="endpoint name for the grant and audit (default: sqlite:///<name>)")

    start = sub.add_parser("start", help="watch a repo and evaluate on every change, with a live dashboard")
    start.add_argument("path", nargs="?", default=None,
                       help="the repository to watch (omit it with --bot, and tell the bot in its chat)")
    start.add_argument("--store", default=None, help="directory for the metric store (default: ~/.evalloop/store)")
    start.add_argument("--interval", type=float, default=2.0, help="seconds between change checks")
    start.add_argument("--port", type=int, default=7420, help="port for the live dashboard")
    start.add_argument("--no-serve", action="store_true", help="do not start the dashboard server")
    start.add_argument("--once", action="store_true", help="run a single tick and exit (no loop)")
    start.add_argument("--bot", action="store_true", help="also open the floating desktop bot (on-screen, not a browser tab)")
    start.add_argument(
        "--author",
        action="store_true",
        help="when a file has no test, WRITE one with the configured model (needs GROQ_API_KEY and prices; sends code off this machine)",
    )
    start.add_argument("--budget", default="1.00", help="spend cap in USD for authored tests this session")
    start.add_argument(
        "--calibrate-native",
        action="store_true",
        help="when a tick has failures, also run the repo's own pytest once OUTSIDE the sandbox; a failure "
        "that passes there is shown inconclusive (environment), not as a problem",
    )
    start.add_argument(
        "--install",
        action="store_true",
        help="install the packages a project's tests need without asking (into ~/.evalloop/envs; downloads from PyPI)",
    )
    start.add_argument("--max-rows", type=int, default=None, help="row cap each permission request asks for (default: none set)")
    start.add_argument("--max-seconds", type=float, default=None, help="time cap each permission request asks for (default: none set)")

    consents = sub.add_parser("consents", help="list or revoke the approvals the bot remembers for a repo")
    consents_sub = consents.add_subparsers(dest="action", required=True)
    clist = consents_sub.add_parser("list", help="show the remembered approvals")
    clist.add_argument("path", nargs="?", default=".", help="the repository (default: .)")
    crevoke = consents_sub.add_parser("revoke", help="forget one approval (by endpoint), or all of them")
    crevoke.add_argument("endpoint", nargs="?", default=None, help="the endpoint, as `consents list` shows it")
    crevoke.add_argument("--all", action="store_true", help="forget every remembered approval")
    crevoke.add_argument("--path", default=".", help="the repository (default: .)")

    sql = sub.add_parser("sql", help="check a project's SQL against its database, read-only, and manage original results")
    sql_sub = sql.add_subparsers(dest="action", required=True)
    scheck = sql_sub.add_parser(
        "check",
        help="run every query in the app's .py files, its .env and its .sql files against the database, read-only; "
        "naming the project here is the approval the bot would otherwise ask for",
    )
    scheck.add_argument("path", nargs="?", default=".", help="the project (default: .)")
    scheck.add_argument("--sqlite", default=None, help="the SQLite file to check against (default: the first one in the project)")
    saccept = sql_sub.add_parser("accept", help="the current results are right: make them the original results")
    saccept.add_argument("path", nargs="?", default=".", help="the project (default: .)")
    saccept.add_argument("keys", nargs="*", help="only these queries, as `sql check` names them (default: all)")

    bot = sub.add_parser("bot", help="open the floating desktop bot, connected to a running `start` session")
    bot.add_argument("--host", default="127.0.0.1", help="host the session dashboard is served on")
    bot.add_argument("--port", type=int, default=7420, help="port the session dashboard is served on")
    return parser


def _print_result(result: RunResult, stream: object) -> None:
    write = stream.write  # type: ignore[attr-defined]
    write(f"EvalLoop: {result.outcome.value.upper()} (run {result.run_id})\n")
    write(f"  report: {result.summary_path}\n")
    if result.permission_requests:
        write("  permission requests (a missing tool is a request, not a skip):\n")
        for line in result.permission_requests:
            write(f"    - {line}\n")
    for line in result.skipped:
        write(f"  skipped: {line}\n")


def _consents(args: argparse.Namespace) -> int:
    """`evalloop consents list|revoke`: the remembered approvals, read and edited in the store."""
    import datetime

    from evalloop.capability.consent_store import store_for

    path = args.path
    store = store_for(path)
    records = store.load()
    if store.problem:
        sys.stdout.write(f"  warning: {store.problem}\n")
    if args.action == "list":
        sys.stdout.write(f"EvalLoop consents: {store.path}\n")
        if not records:
            sys.stdout.write("  nothing remembered; the bot will ask before connecting to anything\n")
        for r in records:
            when = datetime.datetime.fromtimestamp(r.granted_at).strftime("%Y-%m-%d %H:%M")
            until = (
                datetime.datetime.fromtimestamp(r.expires_at).strftime("%Y-%m-%d %H:%M")
                if r.expires_at is not None else "no expiry"
            )
            sys.stdout.write(f"  - {r.endpoint or '(any endpoint)'}  [{r.tool.value}]\n")
            sys.stdout.write(f"      approved by {r.granted_by} on {when}, {until}; {r.reason}\n")
            if r.credential_source:
                sys.stdout.write(f"      credential source: {r.credential_source} (the value is never stored)\n")
        return 0
    if args.all:
        count = store.clear()
        sys.stdout.write(f"  forgot {count} approval{'s' if count != 1 else ''}\n")
        return 0
    if args.endpoint is None:
        sys.stderr.write("evalloop consents revoke: name an endpoint (see `evalloop consents list`) or pass --all\n")
        return 2
    matches = [r for r in records if r.endpoint == args.endpoint]
    if not matches:
        sys.stdout.write(f"  no remembered approval for {args.endpoint!r}\n")
        return 1
    for r in matches:
        store.remove(r.tool, r.endpoint)
    sys.stdout.write(f"  forgot {args.endpoint}; a running session stops using it on its next tick\n")
    return 0


def _session_report(session: Session, store: str) -> None:
    """T23.4: on stop, the session's findings, printed and kept as ``<store>/session-report.md``."""
    import json
    from pathlib import Path

    from evalloop.session.chat import report_text

    text = report_text(json.loads(session.snapshot_json()), limit=50)
    sys.stdout.write(f"\n{text}\n")
    try:
        path = Path(store) / "session-report.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"# EvalLoop session report\n\nWatched: {session.root or 'nothing'}\n\n{text}\n", encoding="utf-8")
        sys.stdout.write(f"  report: {path}\n")
    except OSError as exc:
        sys.stdout.write(f"  report not saved: {exc}\n")


def _sql(args: argparse.Namespace) -> int:
    """`evalloop sql check|accept`: the session's SQL check, run once from the command line.

    The same files the session checks (the app's ``.py`` files and standalone ``.sql`` queries, never
    the test suite) against a read-only snapshot, each compared with its original result. Exit codes
    match ``check``: 0 clean, 1 a problem found, 2 nothing could be checked.
    """
    from pathlib import Path

    from evalloop.grade.dbcheck import check_file, check_sql_file, find_sqlite
    from evalloop.grade.sql_baseline import SqlBaselines
    from evalloop.run import is_test_file
    from evalloop.session.poller import snapshot

    root = Path(args.path)
    results = SqlBaselines(root)
    if args.action == "accept":
        count = results.accept(args.keys or None)
        sys.stdout.write(
            f"  {count} original result{'s' if count != 1 else ''} replaced; the next check records the current ones\n"
            if count else "  no recorded results to replace (they are recorded the first time a query runs)\n"
        )
        return 0 if count or not args.keys else 1
    db = Path(args.sqlite) if args.sqlite else find_sqlite(root)
    if db is None or not db.is_file():
        sys.stdout.write(f"EvalLoop sql: no SQLite database {'at ' + str(db) if db else 'in ' + str(root)}; nothing to check against\n")
        return 2
    sys.stdout.write(f"EvalLoop sql: {root} against {db} (read-only)\n")
    checked = failed = 0
    for rel in sorted(f for f in snapshot(root) if f.endswith((".py", ".sql")) and not is_test_file(f)):
        path = root / rel
        cases = (check_sql_file(path, db, root=root, baselines=results) if rel.endswith(".sql")
                 else check_file(path, db, root=root, baselines=results))
        for case in cases:
            checked += 1
            failed += case.verdict == "failed"
            sys.stdout.write(f"  {case.verdict.upper():<7} {rel}  {case.name}\n          {case.category}: {case.detail}\n")
    if not checked:
        sys.stdout.write("  no SQL found in the app's code, .env or .sql files\n")
        return 2
    sys.stdout.write(f"  {checked} quer{'y' if checked == 1 else 'ies'} checked, {failed} with a problem\n")
    return 1 if failed else 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command == "check":
        result = check(
            args.path,
            store_dir=args.store,
            out_path=args.out,
            no_llm=args.no_llm,
            seed=args.seed,
            wall_seconds=args.wall_seconds,
            calibrate_native=args.calibrate_native,
            native_seconds=args.native_seconds,
            install=args.install,
        )
        _print_result(result, sys.stdout)
        return result.exit_code
    if args.command == "connect":
        report = scan(args.path)
        sys.stdout.write(render_scan(report))
        # 0 = something found to consider, 2 = nothing referenced (nothing to decide).
        return 0 if report.findings else 2
    if args.command == "probe":
        inspection = inspect_sqlite(args.sqlite, endpoint=args.endpoint)
        sys.stdout.write(f"EvalLoop probe: {inspection.endpoint}\n")
        sys.stdout.write(f"  {inspection.probe.detail}\n")
        sys.stdout.write(f"  read-only: {inspection.read_only}\n")
        for table in inspection.schema.tables:
            cols = ", ".join(f"{c.name}:{c.type}" for c in table.columns)
            sys.stdout.write(f"  table {table.name} ({cols})\n")
        # 0 = reachable and read-only (validated), 1 = reachable but not read-only, 2 = unreachable.
        if not inspection.probe.reachable:
            return 2
        return 0 if inspection.read_only else 1
    if args.command == "start":
        author = None
        if args.author:
            from decimal import Decimal

            from evalloop.capability.grok import AuthoringUnavailable, build_groq_router
            from evalloop.capability.llm import Clearance
            from evalloop.run import Author

            try:
                author = Author(
                    router=build_groq_router(budget_usd=Decimal(args.budget)),
                    clearance=Clearance(
                        granted_by="evalloop start --author",
                        reason="the operator asked for tests to be written when none exist",
                    ),
                )
                sys.stdout.write("  authoring: ON — a file with no test gets one written for it\n")
            except AuthoringUnavailable as exc:
                sys.stdout.write(f"  authoring: OFF — {exc}\n")
        from pathlib import Path

        from evalloop.capability.broker import Caps

        if args.path is None and not args.bot:
            sys.stderr.write("evalloop start: give a folder to watch, or pass --bot and tell the bot in its chat\n")
            return 2
        store = args.store if args.store is not None else str(Path.home() / ".evalloop" / "store")
        session = Session(
            args.path, store_dir=store, author=author, calibrate_native=args.calibrate_native,
            caps=Caps(max_rows=args.max_rows, max_seconds=args.max_seconds),
            avatar_path=str(Path.home() / ".evalloop" / "avatar.json"),
            install=args.install,
        )
        server = None if args.no_serve else session.serve(port=args.port)
        if server is not None:
            what = args.path if args.path else "nothing yet (click the bot and tell it a folder)"
            sys.stdout.write(f"EvalLoop watching {what}\n  dashboard: http://127.0.0.1:{args.port}/  (Ctrl-C to stop)\n")
        if args.once:
            from evalloop.session.state import exit_code_for

            card = session.tick()
            if card is None:
                sys.stdout.write("  tick: no change\n")
                return 0
            sys.stdout.write(f"  tick: {card.outcome.upper()} ({', '.join(card.trigger) or 'the repository'})\n")
            return exit_code_for(card.outcome)
        if args.bot:
            # The GUI owns the main thread; the watcher loop runs beside it and stops when the pet
            # closes. Prefer the Qt pet (true transparency); fall back to the stdlib Tk one only if
            # PySide6 is not installed.
            import threading as _threading

            watcher = _threading.Thread(target=session.run_forever, kwargs={"interval": args.interval}, daemon=True)
            watcher.start()
            try:
                from evalloop.session.overlay_qt import run_overlay_qt

                sys.stdout.write("  bot: transparent desktop pet opened — click him to chat, R: report, P: permissions, drag to move, Esc to close\n")
                run_overlay_qt(port=args.port, poll=max(1.0, args.interval))
            except ImportError:
                from evalloop.session.overlay import run_overlay

                sys.stdout.write("  bot: PySide6 not installed — using the basic Tk pet (pip install PySide6 for the real one)\n")
                run_overlay(port=args.port, poll=max(1.0, args.interval))
            session.stop()
            return 0
        try:
            session.run_forever(interval=args.interval)
        except KeyboardInterrupt:
            session.stop()
            sys.stdout.write("\nstopped.\n")
        _session_report(session, store)
        return 0
    if args.command == "consents":
        return _consents(args)
    if args.command == "sql":
        return _sql(args)
    if args.command == "bot":
        from evalloop.session.overlay import run_overlay

        run_overlay(host=args.host, port=args.port)
        return 0
    parser.error("no command")  # unreachable: the subparser is required


if __name__ == "__main__":
    raise SystemExit(main())
