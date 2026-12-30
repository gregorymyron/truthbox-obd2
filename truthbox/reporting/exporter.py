"""Timestamped JSON, Markdown, and standalone HTML report exporters for MicroSD storage."""

from __future__ import annotations

import html
import json
import re
from pathlib import Path
from typing import Any

from truthbox.analyzer.verdict import ScanReport

_SAFE_TOKEN_RE = re.compile(r"[^A-Za-z0-9_-]+")


def _safe_stem(report: ScanReport) -> str:
    vin_part = _SAFE_TOKEN_RE.sub("", report.mode09.vin or "NOVIN")[:17] or "NOVIN"
    verdict_part = _SAFE_TOKEN_RE.sub("", report.verdict)[:10] or "SCAN"
    return f"{report.scan_id}_{vin_part}_{verdict_part}"


def _fmt_opt(val: Any, suffix: str = "") -> str:
    if val is None:
        return "N/A"
    return f"{val}{suffix}"


def render_markdown(report: ScanReport) -> str:
    """Render a clean human-readable Markdown pre-purchase inspection report."""
    m1 = report.mode01
    m9 = report.mode09
    lines: list[str] = [
        f"# TRUTH BOX PRE-PURCHASE REPORT — **{report.verdict}**",
        "",
        f"> **{report.headline}**",
        "",
        "## Summary",
        f"- **Verdict:** `{report.verdict}`",
        f"- **Wiped CEL Suspected:** `{'YES' if report.wiped_cel_suspected else 'NO'}`",
        f"- **Timestamp:** `{report.timestamp_local}` (UTC: `{report.timestamp_utc}`)",
        f"- **VIN:** `{m9.vin or 'Not Reported'}`" + (" *(valid)*" if m9.vin_valid else ""),
        f"- **Adapter / Protocol:** `{report.adapter.identifier}` | `{report.adapter.protocol_name or 'N/A'}`",
        f"- **Scan Duration:** `{report.duration_ms:.0f} ms`",
        "",
        "## Key Findings",
    ]

    if report.findings:
        for f in report.findings:
            tag = f.severity.upper()
            lines.append(f"- **[{tag}] {f.title}** — {f.detail}")
    else:
        lines.append("- None")

    lines.extend(
        [
            "",
            "## Mode $01 — Wiped-CEL Forensics & Live Snapshot",
            "| Metric | Value |",
            "| --- | --- |",
            f"| Check Engine Light (MIL) | {'**ON**' if (m1.readiness and m1.readiness.mil_on) else 'OFF'} |",
            f"| Distance Since DTCs Cleared (PID 31) | {_fmt_opt(m1.distance_since_clear_km, ' km')} ({_fmt_opt(m1.distance_since_clear_mi, ' mi')}) |",
            f"| Warm-Ups Since DTCs Cleared (PID 30) | {_fmt_opt(m1.warmups_since_clear)} |",
            f"| Time Since DTCs Cleared (PID 4E) | {_fmt_opt(m1.time_since_clear_min, ' min')} |",
            f"| Battery / Control Module Voltage | {_fmt_opt(m1.effective_voltage, ' V')} (ATRV: {_fmt_opt(m1.adapter_voltage, ' V')}) |",
            f"| Engine RPM (PID 0C) | {_fmt_opt(m1.rpm, ' RPM')} |",
            f"| Coolant Temp (PID 05) | {_fmt_opt(m1.coolant_temp_c, ' °C')} |",
            f"| Fuel Trim Bank 1 (STFT / LTFT) | {_fmt_opt(m1.stft_b1_pct, '%')} / {_fmt_opt(m1.ltft_b1_pct, '%')} |",
            f"| Fuel Trim Bank 2 (STFT / LTFT) | {_fmt_opt(m1.stft_b2_pct, '%')} / {_fmt_opt(m1.ltft_b2_pct, '%')} |",
            "",
            "### Readiness Monitors (PID 01)",
        ]
    )

    if m1.readiness and m1.readiness.monitors:
        lines.append(
            f"Completed: **{m1.readiness.complete_count} / {m1.readiness.supported_count}** "
            f"(Ignition: `{m1.readiness.ignition_type}`, Raw: `{m1.readiness.raw_hex}`)"
        )
        lines.append("")
        lines.append("| Monitor | Type | Status |")
        lines.append("| --- | --- | --- |")
        for mon in m1.readiness.monitors:
            if not mon.supported:
                continue
            status = "COMPLETE" if mon.complete else "**INCOMPLETE**"
            mtype = "Continuous" if mon.continuous else "Non-Continuous"
            lines.append(f"| {mon.name} | {mtype} | {status} |")
    else:
        lines.append("_Readiness data unavailable._")

    lines.extend(["", "## Modes $03 / $07 / $0A — Diagnostic Trouble Codes"])
    for label, dtcs in (
        ("Active DTCs (Mode $03)", report.dtcs_active),
        ("Pending DTCs (Mode $07)", report.dtcs_pending),
        ("Permanent DTCs (Mode $0A — Survives Code Clear)", report.dtcs_permanent),
    ):
        lines.append(f"### {label}")
        if dtcs:
            for d in dtcs:
                ecu = f" [ECU {d.ecu_id}]" if d.ecu_id else ""
                lines.append(f"- **`{d.code}`**{ecu}: {d.description}")
        else:
            lines.append("- None")

    lines.extend(["", "## Mode $06 — Misfire, O2 & Catalyst Onboard Monitors"])
    if report.mode06.tests:
        lines.append("| Monitor | Test | Value | Range | Result |")
        lines.append("| --- | --- | --- | --- | --- |")
        for t in report.mode06.tests:
            res = "PASS" if t.passed else "**FAIL**"
            if t.borderline:
                res = "WARN (Borderline)"
            lines.append(
                f"| {t.obdmid_name} (`0x{t.obdmid:02X}`) | {t.tid_name} | "
                f"{t.value} {t.unit} | {t.min_limit}..{t.max_limit} | {res} |"
            )
    else:
        lines.append("_No CAN Mode $06 tests decoded._")

    if report.mode06.raw_fallbacks:
        lines.extend(["", "### Mode $06 Raw Hex Fallbacks"])
        for fb in report.mode06.raw_fallbacks:
            lines.append(f"- **`{fb.command}` ({fb.obdmid_hex})**: {fb.reason}")
            if fb.partial_payload_hex:
                lines.append(f"  - Partial payload: `{fb.partial_payload_hex}`")
            for raw_ln in fb.raw_hex_lines:
                lines.append(f"  - Raw: `{raw_ln}`")

    lines.extend(["", "## Mode $09 — Vehicle & ECU Calibration Integrity"])
    lines.append(f"- **VIN (PID 02):** `{m9.vin or 'N/A'}`")
    if m9.calibration_ids:
        cals = ", ".join(f"`{c['calid']}` (ECU {c['ecu_id'] or '?'})" for c in m9.calibration_ids)
        lines.append(f"- **Calibration IDs (PID 04):** {cals}")
    else:
        lines.append("- **Calibration IDs (PID 04):** N/A")
    if m9.cvns:
        cvns = ", ".join(f"`{c['cvn']}` (ECU {c['ecu_id'] or '?'})" for c in m9.cvns)
        lines.append(f"- **CVNs (PID 06):** {cvns}")
    else:
        lines.append("- **CVNs (PID 06):** N/A")

    lines.append("")
    return "\n".join(lines)


def render_html(report: ScanReport) -> str:
    """Render a stark, self-contained offline HTML report tailored for mobile/desktop review."""
    esc = html.escape
    colors = {
        "PASS": ("#063b22", "#00e676", "#d7ffe8"),
        "SUSPECT": ("#422a00", "#ffb300", "#fff0c2"),
        "FAIL": ("#4a0b0b", "#ff3b3b", "#ffd6d6"),
    }
    bg, accent, text_hi = colors.get(report.verdict, ("#1c2330", "#64b5f6", "#ffffff"))
    m1 = report.mode01
    m9 = report.mode09

    findings_html = "".join(
        f'<div class="finding sev-{esc(f.severity)}">'
        f'<span class="badge">{esc(f.severity.upper())}</span> '
        f'<strong>{esc(f.title)}</strong>'
        f'<div class="detail">{esc(f.detail)}</div></div>'
        for f in report.findings
    ) or '<div class="muted">No findings recorded.</div>'

    def _dtc_block(title: str, items: list[Any]) -> str:
        if not items:
            return f'<div class="subhead">{esc(title)}</div><div class="muted">None</div>'
        rows = "".join(
            f'<div class="dtc-row"><code>{esc(d.code)}</code> '
            f'<span class="ecu">[{esc(d.ecu_id or "ECU")}]</span> {esc(d.description)}</div>'
            for d in items
        )
        return f'<div class="subhead">{esc(title)}</div>{rows}'

    monitors_rows = ""
    if m1.readiness:
        for mon in m1.readiness.monitors:
            if not mon.supported:
                continue
            cls = "ok" if mon.complete else "bad"
            lbl = "COMPLETE" if mon.complete else "INCOMPLETE"
            monitors_rows += (
                f"<tr><td>{esc(mon.name)}</td>"
                f"<td class='{cls}'>{lbl}</td></tr>"
            )

    m06_rows = "".join(
        f"<tr><td>{esc(t.obdmid_name)}</td><td>{esc(t.tid_name)}</td>"
        f"<td>{esc(str(t.value))} {esc(t.unit)}</td>"
        f"<td>{esc(str(t.min_limit))}..{esc(str(t.max_limit))}</td>"
        f"<td class='{'ok' if t.passed and not t.borderline else ('warn' if t.borderline else 'bad')}'>"
        f"{'PASS' if t.passed and not t.borderline else ('WARN' if t.borderline else 'FAIL')}</td></tr>"
        for t in report.mode06.tests
    )

    fb_html = ""
    if report.mode06.raw_fallbacks:
        fb_items = "".join(
            f"<div class='raw-box'><strong>{esc(fb.command)} ({esc(fb.obdmid_hex)})</strong>: "
            f"{esc(fb.reason)}<pre>{esc(chr(10).join(fb.raw_hex_lines))}</pre></div>"
            for fb in report.mode06.raw_fallbacks
        )
        fb_html = f"<h3>Mode $06 Raw Hex Fallback Log</h3>{fb_items}"

    cals_str = ", ".join(str(c["calid"]) for c in m9.calibration_ids) or "N/A"
    cvns_str = ", ".join(str(c["cvn"]) for c in m9.cvns) or "N/A"

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Truth Box Report — {esc(report.verdict)} ({esc(m9.vin or report.scan_id)})</title>
<style>
  body{{margin:0;background:#0b0e14;color:#e6edf3;font-family:system-ui,-apple-system,sans-serif;line-height:1.45;padding:14px;max-width:860px;margin:auto}}
  .banner{{background:{bg};border:3px solid {accent};border-radius:12px;padding:18px;margin-bottom:14px;text-align:center}}
  .verdict{{font-size:44px;font-weight:900;letter-spacing:3px;color:{accent};margin:0}}
  .headline{{font-size:17px;font-weight:700;color:{text_hi};margin-top:6px}}
  .meta{{font-size:13px;color:#b8c4d4;margin-top:8px}}
  .card{{background:#141a24;border:1px solid #263245;border-radius:10px;padding:14px;margin-bottom:12px}}
  h2{{margin:0 0 10px;font-size:16px;color:#7cc4ff;text-transform:uppercase;letter-spacing:1px}}
  h3{{margin:12px 0 6px;font-size:14px;color:#9fb2c9}}
  .finding{{padding:10px;border-radius:8px;margin-bottom:8px;border-left:5px solid #555;background:#10151e}}
  .sev-fail{{border-left-color:#ff3b3b}} .sev-suspect{{border-left-color:#ffb300}} .sev-info{{border-left-color:#00e676}}
  .badge{{display:inline-block;padding:2px 7px;border-radius:4px;font-size:11px;font-weight:800;background:#222c3c;color:#fff}}
  .sev-fail .badge{{background:#a81919}} .sev-suspect .badge{{background:#946500}} .sev-info .badge{{background:#0d6b3d}}
  .detail{{font-size:13px;color:#c2cfdf;margin-top:4px}}
  .grid{{display:grid;grid-template-columns:repeat(2,1fr);gap:8px}}
  .kv{{background:#0f141d;padding:10px;border-radius:8px;border:1px solid #222e40}}
  .kv .k{{font-size:11px;color:#8fa3bd;text-transform:uppercase}} .kv .v{{font-size:17px;font-weight:700;margin-top:2px}}
  table{{width:100%;border-collapse:collapse;font-size:13px}}
  th,td{{text-align:left;padding:7px 6px;border-bottom:1px solid #232f42}}
  th{{color:#8fa3bd;font-size:12px}}
  .ok{{color:#00e676;font-weight:700}} .warn{{color:#ffb300;font-weight:700}} .bad{{color:#ff5252;font-weight:700}}
  .subhead{{font-weight:700;margin:10px 0 4px;color:#b4c6dc}}
  .dtc-row{{padding:6px 8px;background:#0f141d;border-radius:6px;margin-bottom:4px;font-size:14px}}
  .ecu{{color:#8fa3bd;font-size:12px}}
  .muted{{color:#7e90a8;font-size:13px}}
  code,pre{{font-family:ui-monospace,Consolas,monospace}}
  .raw-box{{background:#0b0f17;border:1px solid #2a374b;padding:8px;border-radius:6px;margin-top:6px;font-size:12px}}
  pre{{margin:6px 0 0;white-space:pre-wrap;color:#9ed0ff}}
</style>
</head>
<body>
  <div class="banner">
    <div class="verdict">{esc(report.verdict)}</div>
    <div class="headline">{esc(report.headline)}</div>
    <div class="meta">VIN: <code>{esc(m9.vin or "NOT REPORTED")}</code> &bull; {esc(report.timestamp_local)} &bull; {esc(report.adapter.protocol_name or "N/A")}</div>
  </div>

  <div class="card">
    <h2>Findings</h2>
    {findings_html}
  </div>

  <div class="card">
    <h2>Wiped-CEL Forensics &amp; Snapshot (Mode $01)</h2>
    <div class="grid">
      <div class="kv"><div class="k">Dist Since Clear (PID 31)</div><div class="v">{esc(_fmt_opt(m1.distance_since_clear_km, " km"))} ({esc(_fmt_opt(m1.distance_since_clear_mi, " mi"))})</div></div>
      <div class="kv"><div class="k">Warm-Ups Since Clear (PID 30)</div><div class="v">{esc(_fmt_opt(m1.warmups_since_clear))}</div></div>
      <div class="kv"><div class="k">Time Since Clear (PID 4E)</div><div class="v">{esc(_fmt_opt(m1.time_since_clear_min, " min"))}</div></div>
      <div class="kv"><div class="k">Battery Voltage</div><div class="v">{esc(_fmt_opt(m1.effective_voltage, " V"))}</div></div>
      <div class="kv"><div class="k">Fuel Trim Bank 1</div><div class="v">ST {esc(_fmt_opt(m1.stft_b1_pct, "%"))} / LT {esc(_fmt_opt(m1.ltft_b1_pct, "%"))}</div></div>
      <div class="kv"><div class="k">Engine RPM / Coolant</div><div class="v">{esc(_fmt_opt(m1.rpm, " RPM"))} / {esc(_fmt_opt(m1.coolant_temp_c, " °C"))}</div></div>
    </div>
    <h3>Readiness Monitors</h3>
    <table><thead><tr><th>Monitor</th><th>Status</th></tr></thead><tbody>{monitors_rows or "<tr><td colspan='2' class='muted'>Unavailable</td></tr>"}</tbody></table>
  </div>

  <div class="card">
    <h2>Diagnostic Trouble Codes ($03 / $07 / $0A)</h2>
    {_dtc_block("Active DTCs (Mode $03)", report.dtcs_active)}
    {_dtc_block("Pending DTCs (Mode $07)", report.dtcs_pending)}
    {_dtc_block("Permanent DTCs (Mode $0A — Survives Clear)", report.dtcs_permanent)}
  </div>

  <div class="card">
    <h2>Mode $06 — Misfire, O2 &amp; Catalyst Tests</h2>
    <table><thead><tr><th>Monitor</th><th>Test</th><th>Value</th><th>Range</th><th>Result</th></tr></thead>
    <tbody>{m06_rows or "<tr><td colspan='5' class='muted'>No CAN Mode $06 tests decoded</td></tr>"}</tbody></table>
    {fb_html}
  </div>

  <div class="card">
    <h2>Mode $09 — Vehicle &amp; Calibration IDs</h2>
    <div class="grid">
      <div class="kv"><div class="k">VIN (PID 02)</div><div class="v"><code>{esc(m9.vin or "N/A")}</code></div></div>
      <div class="kv"><div class="k">Calibration ID (PID 04)</div><div class="v"><code>{esc(cals_str)}</code></div></div>
      <div class="kv"><div class="k">CVN (PID 06)</div><div class="v"><code>{esc(cvns_str)}</code></div></div>
      <div class="kv"><div class="k">Adapter</div><div class="v">{esc(report.adapter.identifier)}</div></div>
    </div>
  </div>
</body>
</html>
"""


def save_report_bundle(report: ScanReport, report_dir: Path) -> dict[str, str]:
    """Save JSON, Markdown, and standalone HTML copies to report_dir and update report.saved_files."""
    report_dir.mkdir(parents=True, exist_ok=True)
    stem = _safe_stem(report)

    json_path = report_dir / f"{stem}.json"
    md_path = report_dir / f"{stem}.md"
    html_path = report_dir / f"{stem}.html"

    saved = {
        "json": str(json_path),
        "markdown": str(md_path),
        "html": str(html_path),
    }
    report.saved_files = saved

    json_path.write_text(json.dumps(report.to_dict(), indent=2), encoding="utf-8")
    md_path.write_text(render_markdown(report), encoding="utf-8")
    html_path.write_text(render_html(report), encoding="utf-8")
    return saved


def list_saved_reports(report_dir: Path, limit: int = 30) -> list[dict[str, Any]]:
    """List previously saved Truth Box JSON reports sorted newest-first."""
    if not report_dir.exists():
        return []

    entries: list[dict[str, Any]] = []
    json_files = sorted(report_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for path in json_files[:limit]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        stem = path.stem
        entries.append(
            {
                "stem": stem,
                "scan_id": data.get("scan_id", stem),
                "timestamp_local": data.get("timestamp_local", ""),
                "verdict": data.get("verdict", "UNKNOWN"),
                "headline": data.get("headline", ""),
                "vin": (data.get("mode09") or {}).get("vin") or "NO VIN",
                "wiped_cel_suspected": bool(data.get("wiped_cel_suspected", False)),
                "has_html": (report_dir / f"{stem}.html").exists(),
                "has_md": (report_dir / f"{stem}.md").exists(),
                "json_file": path.name,
            }
        )
    return entries
