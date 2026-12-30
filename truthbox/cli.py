"""Command-line interface for Truth Box (pre-purchase scan, web UI, probe & raw hex console)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from truthbox import __version__
from truthbox.analyzer import run_truthbox_scan
from truthbox.config import (
    DEFAULT_TCP_HOST,
    DEFAULT_TCP_PORT,
    DEFAULT_WEB_HOST,
    DEFAULT_WEB_PORT,
    AppConfig,
    TransportConfig,
    resolve_default_report_dir,
)
from truthbox.reporting import save_report_bundle
from truthbox.transport import ELM327Error, ELM327Session, MOCK_PROFILES
from truthbox.web import create_app


def _add_transport_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--target",
        default=f"tcp://{DEFAULT_TCP_HOST}:{DEFAULT_TCP_PORT}",
        help=(
            "Adapter target URI or device path "
            "(e.g. tcp://192.168.0.10:35000, /dev/ttyUSB0, serial:///dev/rfcomm0?baudrate=38400, mock://suspect)."
        ),
    )
    parser.add_argument(
        "--baudrate",
        default="38400",
        help="Serial baudrate (integer or 'auto' to probe 38400/115200/9600/500000). Default: 38400.",
    )
    parser.add_argument(
        "--protocol",
        default="0",
        help="ELM327 ATSP protocol code ('0' = auto-detect, '6' = CAN 11/500). Default: 0.",
    )
    parser.add_argument(
        "--mock",
        action="store_true",
        help="Use the built-in ELM327 hex simulator instead of real hardware.",
    )
    parser.add_argument(
        "--mock-profile",
        choices=sorted(MOCK_PROFILES),
        default="clean",
        help="Vehicle profile to simulate when --mock is enabled. Default: clean.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Output machine-readable JSON.",
    )


def _build_transport_config(args: argparse.Namespace) -> TransportConfig:
    raw_baud = str(args.baudrate).strip().lower()
    baudrate = None if raw_baud == "auto" else int(raw_baud)
    target = f"mock://{args.mock_profile}" if args.mock else args.target
    return TransportConfig(
        target=target,
        baudrate=baudrate,
        protocol=args.protocol,
        mock_profile=args.mock_profile,
    )


def _cmd_scan(args: argparse.Namespace) -> int:
    cfg = _build_transport_config(args)
    report_dir = Path(args.report_dir).expanduser() if args.report_dir else resolve_default_report_dir()

    def _progress(pct: int, msg: str) -> None:
        if not args.as_json:
            print(f"[{pct:3d}%] {msg}", file=sys.stderr)

    try:
        report = run_truthbox_scan(cfg, progress_cb=_progress)
    except ELM327Error as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    saved: dict[str, str] = {}
    if not args.no_save:
        saved = save_report_bundle(report, report_dir)

    if args.as_json:
        print(json.dumps(report.to_dict(), indent=2))
        return 0 if report.verdict == "PASS" else 2

    m1 = report.mode01
    m9 = report.mode09
    bar = "=" * 54
    print(f"\n{bar}")
    print(f"  TRUTH BOX VERDICT : {report.verdict}")
    print(f"  {report.headline}")
    if report.wiped_cel_suspected:
        print("  *** WARNING: WIPED CHECK ENGINE LIGHT SUSPECTED ***")
    print(bar)
    print(f"VIN       : {m9.vin or 'Not Reported'}")
    print(f"Protocol  : {report.adapter.protocol_name or 'N/A'} ({report.adapter.identifier})")
    print(f"Voltage   : {m1.effective_voltage if m1.effective_voltage is not None else 'N/A'} V")
    print(
        f"Since Clr : {m1.distance_since_clear_km} km / "
        f"{m1.warmups_since_clear} warm-ups / {m1.time_since_clear_min} min"
    )
    if m1.readiness:
        print(
            f"Readiness : {m1.readiness.complete_count}/{m1.readiness.supported_count} complete "
            f"(MIL={'ON' if m1.readiness.mil_on else 'OFF'})"
        )
    print(
        f"DTCs      : {len(report.dtcs_active)} Active, "
        f"{len(report.dtcs_pending)} Pending, {len(report.dtcs_permanent)} Permanent"
    )
    print(
        f"Mode $06  : {len(report.mode06.tests)} decoded, "
        f"{len(report.mode06.failed_tests)} failed, "
        f"{len(report.mode06.raw_fallbacks)} raw fallback(s)"
    )

    if report.findings:
        print("\nFindings:")
        for f in report.findings:
            print(f"  [{f.severity.upper():<7}] {f.title}")
            print(f"            {f.detail}")

    if saved:
        print("\nSaved Reports:")
        for fmt, path in saved.items():
            print(f"  {fmt:<9}: {path}")

    return 0 if report.verdict == "PASS" else 2


def _cmd_serve(args: argparse.Namespace) -> int:
    t_cfg = _build_transport_config(args)
    report_dir = Path(args.report_dir).expanduser() if args.report_dir else resolve_default_report_dir()
    app_cfg = AppConfig(
        transport=t_cfg,
        report_dir=report_dir,
        web_host=args.host,
        web_port=args.port,
    )
    app = create_app(app_cfg)
    print(f"Truth Box v{__version__} UI listening on http://{args.host}:{args.port}")
    print(f"Default target : {t_cfg.target}")
    print(f"Report folder  : {report_dir}")
    app.run(host=args.host, port=args.port, debug=False, use_reloader=False, threaded=True)
    return 0


def _cmd_probe(args: argparse.Namespace) -> int:
    cfg = _build_transport_config(args)
    try:
        with ELM327Session.from_config(cfg) as session:
            samples = {}
            for cmd in ("0101", "0131", "03", "0A", "06A3", "0902"):
                samples[cmd] = session.send_obd(cmd).to_dict()

            payload = {
                "adapter": session.info.to_dict(),
                "samples": samples,
            }
    except ELM327Error as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if args.as_json:
        print(json.dumps(payload, indent=2))
        return 0

    info = payload["adapter"]
    print(f"Adapter   : {info['identifier']} ({info['transport_desc']})")
    print(f"Voltage   : {info['voltage_raw'] or 'N/A'}")
    print(f"Protocol  : {info['protocol_name'] or 'N/A'} [{info['protocol_number'] or '?'}]")
    print(f"ECU Link  : {'CONNECTED' if info['ecu_connected'] else 'NO ECU RESPONSE'}")
    print(f"Headers   : {'ON (ATH1)' if info['headers_enabled'] else 'OFF (ATH0)'}")
    if info["warnings"]:
        for warn in info["warnings"]:
            print(f"  [WARN] {warn}")
    print("\nSample Raw OBD-II Transactions:")
    for cmd, res in payload["samples"].items():
        status = res["error"] or f"{len(res['messages'])} ECU msg(s)"
        fb = " [FALLBACK]" if res["fallback_used"] else ""
        print(f"  {cmd:<6} -> {status}{fb} ({res['elapsed_ms']:.1f} ms)")
        for msg in res["messages"]:
            ecu = msg["ecu_id"] or "NOHDR"
            print(f"           [{ecu}] {msg['payload_hex']}")
        for warn in res["warnings"]:
            print(f"           [WARN] {warn}")
    return 0


def _cmd_raw(args: argparse.Namespace) -> int:
    cfg = _build_transport_config(args)
    try:
        with ELM327Session.from_config(cfg) as session:
            cmd = args.command.strip()
            if cmd.upper().startswith("AT"):
                resp = session.send_at(cmd)
            else:
                resp = session.send_obd(cmd)
    except ELM327Error as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if args.as_json:
        print(json.dumps(resp.to_dict(), indent=2))
        return 0

    print(f"Command : {resp.command} ({resp.elapsed_ms:.1f} ms)")
    if resp.error:
        print(f"Error   : {resp.error}")
    for msg in resp.messages:
        print(
            f"ECU {msg.ecu_id or 'NONE'} (complete={msg.iso_tp_complete}, "
            f"fallback={msg.fallback_used}): {msg.payload_hex}"
        )
    if not resp.messages and resp.lines:
        for line in resp.lines:
            print(f"  {line}")
    if resp.raw_hex_lines:
        print("Raw hex :")
        for line in resp.raw_hex_lines:
            print(f"  {line}")
    for warn in resp.warnings:
        print(f"Warning : {warn}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="truthbox",
        description="Truth Box — OBD-II Pre-Purchase Diagnostic Appliance (Termux / PC)",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    sub = parser.add_subparsers(dest="subcommand", required=True)

    scan_p = sub.add_parser("scan", help="Run full automated Truth Box pre-purchase health check.")
    _add_transport_args(scan_p)
    scan_p.add_argument(
        "--report-dir",
        default=None,
        help="Folder to save JSON/Markdown/HTML reports (defaults to Termux MicroSD or ./reports).",
    )
    scan_p.add_argument(
        "--no-save",
        action="store_true",
        help="Skip writing report files to disk.",
    )
    scan_p.set_defaults(func=_cmd_scan)

    serve_p = sub.add_parser("serve", help="Start the local 720x1280 Note II Flask Web UI.")
    _add_transport_args(serve_p)
    serve_p.add_argument("--host", default=DEFAULT_WEB_HOST, help=f"Bind host (default {DEFAULT_WEB_HOST}).")
    serve_p.add_argument("--port", type=int, default=DEFAULT_WEB_PORT, help=f"Bind port (default {DEFAULT_WEB_PORT}).")
    serve_p.add_argument(
        "--report-dir",
        default=None,
        help="Folder to save/load reports (defaults to Termux MicroSD or ./reports).",
    )
    serve_p.set_defaults(func=_cmd_serve)

    probe_p = sub.add_parser("probe", help="Initialize ELM327 link and run transport smoke check.")
    _add_transport_args(probe_p)
    probe_p.set_defaults(func=_cmd_probe)

    raw_p = sub.add_parser("raw", help="Send a single raw AT or hex OBD-II command.")
    _add_transport_args(raw_p)
    raw_p.add_argument("command", help="Raw AT or hex OBD-II command (e.g. 'ATRV', '0101', '0902').")
    raw_p.set_defaults(func=_cmd_raw)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
