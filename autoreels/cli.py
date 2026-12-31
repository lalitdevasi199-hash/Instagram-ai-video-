"""Command line: python -m autoreels <run|doctor|refresh-token|status>"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

from .config import load_config
from .util import FatalError, log, redact, setup_logging


def _summary(md: str) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(md + "\n")


def cmd_run(args) -> int:
    from . import instagram
    from .hosting import make_host
    from .llm import LLM
    from .pipeline import Services, run_once
    from .state import State

    cfg = load_config()
    if args.dry_run:
        dry = cfg.out_dir / "dry-data"
        shutil.rmtree(dry, ignore_errors=True)
        dry.mkdir(parents=True, exist_ok=True)
        real = cfg.data_dir / "history.json"
        if real.exists():
            shutil.copy(real, dry / "history.json")  # dedupe against real history, but write nothing real
        state = State(dry, cfg["timezone"])
    else:
        state = State(cfg.data_dir, cfg["timezone"])
    try:
        svc = Services(llm=LLM(cfg))
        if not args.dry_run:
            svc.ig = instagram.InstagramClient(cfg.secret("IG_USER_ID"), cfg.secret("IG_ACCESS_TOKEN"),
                                               base=cfg.ig_graph_base, version=cfg.ig_api_version)
            svc.host = make_host(cfg)
    except FatalError as e:
        log.error("Setup problem: %s", e)
        from .notify import notify
        notify(cfg, "AutoReels: setup problem", redact(str(e)), priority="high", tags=["warning"])
        _summary(f"### AutoReels\n:x: Setup problem: {redact(str(e))}")
        return 1
    result = run_once(cfg, state, svc, dry_run=args.dry_run, force=args.force, respect_window=args.respect_window,
                          topic=args.topic, angle=args.angle)
    log.info("Result: %s", result)
    icon = {"published": ":white_check_mark:", "rendered": ":movie_camera:", "skipped": ":zzz:", "waiting": ":hourglass:", "failed": ":x:"}.get(result["status"], "")
    _summary(f"### AutoReels {icon} {result['status']}\n"
             f"- Title: {result.get('title', '')}\n- Link: {result.get('permalink', '')}\n- Details: {result.get('reason') or result.get('error') or ''}")
    return 1 if result["status"] == "failed" else 0


def cmd_doctor(args) -> int:
    from .doctor import format_results, run_doctor
    from .notify import notify

    cfg = load_config()
    results = run_doctor(cfg)
    text = format_results(results)
    print(text)
    _summary("### AutoReels doctor\n```\n" + text + "\n```")
    failed = [r for r in results if not r[1]]
    if args.notify:
        notify(cfg, "AutoReels doctor: " + ("all checks passed" if not failed else f"{len(failed)} problem(s)"),
               text, tags=["stethoscope"])
    return 1 if failed else 0


def cmd_refresh(args) -> int:
    from .notify import notify
    from .token_refresh import run_refresh

    cfg = load_config()
    try:
        status = run_refresh(cfg)
    except FatalError as e:
        log.error("Token refresh failed: %s", e)
        notify(cfg, "AutoReels: Instagram token refresh failed", redact(str(e)), priority="high", tags=["warning"])
        return 1
    log.info("Token refreshed; expires %s; persisted=%s", status["expires_at"], status["persisted"])
    _summary(f"### Token refreshed\nExpires: {status['expires_at']}  \nSaved as secret: {status['persisted']}")
    return 0


def cmd_status(args) -> int:
    from .state import State

    cfg = load_config()
    st = State(cfg.data_dir, cfg["timezone"])
    events = st.events()
    pub = [e for e in events if e.get("event") == "published"]
    print(f"Topics reserved: {len(st.topics())} | Published: {len(pub)} | Failed events: {sum(1 for e in events if e.get('event') == 'failed')}")
    for e in pub[-10:]:
        print(f"  {e['ts']}  {e.get('title')}  {e.get('permalink')}")
    for j in st.list_jobs(("failed", "dead", "in_progress")):
        print(f"  job {j['id']} status={j['status']} stage={j.get('stage')} attempts={j.get('attempts')}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="autoreels", description="AutoReels AI")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="create and publish today's Reel")
    r.add_argument("--dry-run", action="store_true", help="make the video but do not publish or change history")
    r.add_argument("--respect-window", action="store_true", help="hold a ready Reel until the best posting time (publishing.post_time)")
    r.add_argument("--topic", default="", help="make a Reel about this exact topic instead of auto-picking one")
    r.add_argument("--angle", default="", help="optional angle/tone for --topic")
    r.add_argument("--force", action="store_true", help="ignore the posts-per-day guard")
    r.set_defaults(fn=cmd_run)
    d = sub.add_parser("doctor", help="check keys, tools and connectivity")
    d.add_argument("--notify", action="store_true", help="also send the result to your phone")
    d.set_defaults(fn=cmd_doctor)
    sub.add_parser("refresh-token", help="extend the Instagram token").set_defaults(fn=cmd_refresh)
    sub.add_parser("status", help="show recent posts and unfinished jobs").set_defaults(fn=cmd_status)
    args = p.parse_args(argv)
    setup_logging(args.verbose)
    try:
        return args.fn(args)
    except FatalError as e:
        log.error("%s", redact(str(e)))
        return 1


if __name__ == "__main__":
    sys.exit(main())
