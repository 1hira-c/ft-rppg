from __future__ import annotations

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys

from .analyze import analyze_source, write_json
from .dashboard import run_dashboard, write_dashboard_screenshot
from .fusion_analysis import analyze_trace_fusion, write_fusion_csv, write_fusion_json
from .papertracker import inspect_papertracker
from .pulsoid import PulsoidCollector, write_pulsoid_csv
from .roi import default_grid, parse_roi


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ft-rppg",
        description="Experimental rPPG pulse-rate estimation from face-tracking/NIR video.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    analyze = subparsers.add_parser("analyze", help="analyze a video, URL, or camera index")
    analyze.add_argument(
        "source",
        help=(
            "video path/URL, numeric camera index, papertracker[:face|left-eye|right-eye], "
            "or papertracker-window"
        ),
    )
    analyze.add_argument(
        "--mode", choices=("gray", "green", "pos"), default="gray", help="signal extraction mode"
    )
    analyze.add_argument(
        "--roi",
        action="append",
        default=[],
        metavar="X,Y,W,H",
        help="normalized ROI; repeat for multiple regions (default: 3x3 grid)",
    )
    analyze.add_argument("--window", type=float, default=20.0, help="rolling window in seconds")
    analyze.add_argument("--update", type=float, default=1.0, help="estimate interval in seconds")
    analyze.add_argument("--duration", type=float, help="stop after this many seconds")
    analyze.add_argument("--preview", action="store_true", help="show frames, ROIs, and estimate")
    analyze.add_argument("--quiet", action="store_true", help="suppress rolling console output")
    analyze.add_argument(
        "--rolling-only",
        action="store_true",
        help="keep only the active analysis window in memory for indefinite monitoring",
    )
    analyze.add_argument(
        "--emit-candidates",
        action="store_true",
        help="append spectral candidates and normalized motion to the rolling CSV",
    )
    analyze.add_argument("--output", type=Path, help="write final JSON result")
    analyze.add_argument("--csv", type=Path, help="write rolling estimates as CSV")
    analyze.add_argument(
        "--trace-csv", type=Path, help="write exact per-frame timestamps and ROI mean signals"
    )
    analyze.add_argument(
        "--record", type=Path, help="record the analyzed frames (AVI is recommended for live capture)"
    )
    analyze.add_argument(
        "--pulsoid",
        action="store_true",
        help="read a Pulsoid reference stream using PULSOID_ACCESS_TOKEN",
    )
    analyze.add_argument(
        "--pulsoid-csv", type=Path, help="write every received Pulsoid sample as CSV"
    )

    fuse = subparsers.add_parser(
        "fuse-traces", help="fuse simultaneous face and eye trace CSV recordings"
    )
    fuse.add_argument("--face", type=Path, required=True, help="face trace CSV")
    fuse.add_argument("--left-eye", type=Path, required=True, help="left-eye trace CSV")
    fuse.add_argument("--right-eye", type=Path, required=True, help="right-eye trace CSV")
    fuse.add_argument(
        "--mode", choices=("gray", "green", "pos"), default="gray", help="signal mode"
    )
    fuse.add_argument("--window", type=float, default=30.0, help="rolling window in seconds")
    fuse.add_argument("--update", type=float, default=1.0, help="estimate interval in seconds")
    fuse.add_argument(
        "--motion-reject",
        type=float,
        default=1.7,
        help="reject after eye-camera motion reaches this baseline ratio",
    )
    fuse.add_argument(
        "--motion-recovery",
        type=float,
        default=1.3,
        help="resume after motion falls to this baseline ratio",
    )
    fuse.add_argument("--csv", type=Path, help="write the fused timeline as CSV")
    fuse.add_argument("--output", type=Path, help="write the fusion summary as JSON")
    fuse.add_argument(
        "--reference-pulsoid",
        type=Path,
        help="score the fixed path against Pulsoid; never used to choose candidates",
    )

    dashboard = subparsers.add_parser(
        "dashboard", help="show a live rolling comparison graph from analyzer CSV files"
    )
    dashboard.add_argument("--face-csv", type=Path, required=True)
    dashboard.add_argument("--left-eye-csv", type=Path, required=True)
    dashboard.add_argument("--right-eye-csv", type=Path, required=True)
    dashboard.add_argument(
        "--history", type=float, default=120.0, help="visible history in seconds"
    )
    dashboard.add_argument(
        "--refresh", type=float, default=0.25, help="display refresh interval in seconds"
    )
    dashboard.add_argument("--duration", type=float, help="maximum live display duration")
    dashboard.add_argument(
        "--stale-exit", type=float, help="exit after input files stop changing for this long"
    )
    dashboard.add_argument("--run-name", help="optional run label shown in the window")
    dashboard.add_argument(
        "--screenshot", type=Path, help="render one PNG from existing CSV files and exit"
    )

    subparsers.add_parser("papertracker-info", help="inspect local PaperTracker setup without changes")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "papertracker-info":
        print(json.dumps(inspect_papertracker().to_dict(), ensure_ascii=False, indent=2))
        return 0

    if args.command == "fuse-traces":
        if args.window < 12:
            print("error: --window must be at least 12 seconds", file=sys.stderr)
            return 2
        if args.update <= 0:
            print("error: --update must be positive", file=sys.stderr)
            return 2
        if not 1.0 < args.motion_recovery < args.motion_reject:
            print(
                "error: require 1 < --motion-recovery < --motion-reject",
                file=sys.stderr,
            )
            return 2
        try:
            analysis = analyze_trace_fusion(
                {
                    "face": args.face,
                    "left-eye": args.left_eye,
                    "right-eye": args.right_eye,
                },
                window_seconds=args.window,
                update_seconds=args.update,
                mode=args.mode,
                reference_path=args.reference_pulsoid,
                max_motion_burden=args.motion_reject,
                recovery_motion_burden=args.motion_recovery,
            )
            if args.csv is not None:
                args.csv.parent.mkdir(parents=True, exist_ok=True)
                with args.csv.open("w", newline="", encoding="utf-8") as csv_file:
                    write_fusion_csv(analysis, csv_file)
            write_fusion_json(analysis.summary, args.output)
        except (OSError, RuntimeError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        return 0 if analysis.summary.estimate_count else 3

    if args.command == "dashboard":
        if args.history <= 0 or args.refresh <= 0:
            print("error: --history and --refresh must be positive", file=sys.stderr)
            return 2
        if args.duration is not None and args.duration <= 0:
            print("error: --duration must be positive", file=sys.stderr)
            return 2
        if args.stale_exit is not None and args.stale_exit <= 0:
            print("error: --stale-exit must be positive", file=sys.stderr)
            return 2
        try:
            if args.screenshot is not None:
                write_dashboard_screenshot(
                    args.face_csv,
                    args.left_eye_csv,
                    args.right_eye_csv,
                    args.screenshot,
                    history_seconds=args.history,
                    run_name=args.run_name,
                )
            else:
                run_dashboard(
                    args.face_csv,
                    args.left_eye_csv,
                    args.right_eye_csv,
                    history_seconds=args.history,
                    refresh_seconds=args.refresh,
                    duration_seconds=args.duration,
                    stale_exit_seconds=args.stale_exit,
                    run_name=args.run_name,
                )
        except (OSError, RuntimeError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        return 0

    try:
        rois = [parse_roi(value) for value in args.roi] if args.roi else default_grid()
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.window < 12:
        print("error: --window must be at least 12 seconds", file=sys.stderr)
        return 2
    if args.update <= 0:
        print("error: --update must be positive", file=sys.stderr)
        return 2
    if args.duration is not None and args.duration <= 0:
        print("error: --duration must be positive", file=sys.stderr)
        return 2
    if args.pulsoid_csv is not None and not args.pulsoid:
        print("error: --pulsoid-csv requires --pulsoid", file=sys.stderr)
        return 2

    pulsoid = None
    if args.pulsoid:
        access_token = os.environ.get("PULSOID_ACCESS_TOKEN", "")
        if not access_token:
            print(
                "error: --pulsoid requires the PULSOID_ACCESS_TOKEN environment variable",
                file=sys.stderr,
            )
            return 2
        pulsoid = PulsoidCollector(access_token)

    try:
        with ExitStack() as stack:
            csv_file = None
            if args.csv is not None:
                args.csv.parent.mkdir(parents=True, exist_ok=True)
                csv_file = stack.enter_context(
                    args.csv.open("w", newline="", encoding="utf-8")
                )
            trace_csv_file = None
            if args.trace_csv is not None:
                args.trace_csv.parent.mkdir(parents=True, exist_ok=True)
                trace_csv_file = stack.enter_context(
                    args.trace_csv.open("w", newline="", encoding="utf-8")
                )
            summary = analyze_source(
                args.source,
                rois,
                mode=args.mode,
                window_seconds=args.window,
                update_seconds=args.update,
                duration_seconds=args.duration,
                preview=args.preview,
                quiet=args.quiet,
                rolling_only=args.rolling_only,
                emit_candidates=args.emit_candidates,
                csv_file=csv_file,
                trace_csv_file=trace_csv_file,
                record_path=args.record,
                pulsoid=pulsoid,
            )
        if args.pulsoid_csv is not None and pulsoid is not None:
            args.pulsoid_csv.parent.mkdir(parents=True, exist_ok=True)
            with args.pulsoid_csv.open("w", newline="", encoding="utf-8") as csv_file:
                write_pulsoid_csv(pulsoid.samples(), csv_file)
        write_json(summary, args.output)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.pulsoid and summary.pulsoid_sample_count == 0:
        print(
            f"error: no Pulsoid samples received (client error: {summary.pulsoid_error_type or 'none'})",
            file=sys.stderr,
        )
        return 4
    return 0 if summary.estimate.bpm is not None else 3
