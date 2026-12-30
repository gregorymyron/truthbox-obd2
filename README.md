# Truth Box — OBD-II Pre-Purchase Inspection Appliance

Lightweight Python 3 CLI + offline-first single-page Flask Web UI (`127.0.0.1:8080`) designed to turn a repurposed **Samsung Galaxy Note II (`n7100`, stripped LineageOS, no GApps, Termux)** into a fast, dedicated pre-purchase OBD-II diagnostic appliance.

## What It Checks (Automated Pre-Purchase Scan)
- **Mode `$01` (Wiped-CEL Forensics & Live Snapshot)**:
  - Emissions Readiness Monitors (`PID 01` — Spark & Compression ignition, MIL state)
  - Distance since DTCs cleared (`PID 31`), Warm-ups since cleared (`PID 30`), Time since cleared (`PID 4E`)
  - Control Module & Adapter Battery Voltage (`PID 42` + `ATRV`)
  - Short-Term & Long-Term Fuel Trims (`PID 06/07/08/09`), RPM (`0C`), Coolant Temp (`05`)
- **Modes `$03` / `$07` / `$0A` (DTCs)**:
  - Active, Pending, and **Permanent DTCs** (Mode `$0A` codes survive code clears — catches wiped CELs!)
- **Mode `$06` (CAN ISO 15765-4 Onboard Tests)**:
  - Misfire counters (`0xA1`–`0xAD` EWMA & current-cycle), Catalyst (`0x21`/`0x22`), and O2 sensor tests
  - Graceful **raw hex fallback logging** whenever a cheap ELM327 clone drops ISO-TP frames
- **Mode `$09` (Vehicle Integrity)**:
  - VIN (`PID 02`), Calibration IDs (`PID 04`), and CVNs (`PID 06`)
- **Stark Verdict & MicroSD Output**:
  - Instant **PASS / SUSPECT / FAIL** banner tuned for the Note II's **720×1280** screen with S Pen / thumb-sized buttons
  - Saves timestamped **JSON + Markdown + standalone offline HTML** to MicroSD (`~/storage/external-1/TruthBox` -> `~/storage/shared/TruthBox` -> `./reports`)

---

## Simple Install onto Samsung Galaxy Note II (n7100, Stripped LineageOS, No GApps)

### Step 0 — Install Termux (No Play Store / No GApps Needed)
Download the **F-Droid ARMv7 (`armeabi-v7a`)** APK of **Termux** (and optionally **Termux:Widget** for a 1-tap home screen icon) and sideload over USB from your PC:
```bash
adb install termux-app_v*_armeabi-v7a.apk
adb install termux-widget_*.apk   # optional, for 1-tap home icon
```
*(Tip: Use the F-Droid build of Termux, never the obsolete Play Store build.)*

### Option A — 1-Command Offline USB/ADB Push (Recommended if Note II has No Wi-Fi)
From your PC:
```bash
./scripts/push_to_note2.sh
```
That packages Truth Box + all pure-Python wheels (`pyserial`, `Flask` — zero Rust/C compiler needed on ARMv7) and pushes `truthbox-note2-bundle.tar.gz` to `/sdcard/Download/` on the Note II.

Then open **Termux** on the Note II and run **one line**:
```bash
termux-setup-storage && tar -xzf ~/storage/downloads/truthbox-note2-bundle.tar.gz -C ~ && bash ~/truthbox/termux/install_note2.sh
```

### Option B — 1-Line Install Inside Termux (Fastest if Note II Has Wi-Fi)
Open **Termux** on the Note II and run **one line**:
```bash
curl -fsSL https://raw.githubusercontent.com/gregorymyron/truthbox-obd2/main/install.sh | bash
```
Or clone manually:
```bash
pkg update -y && pkg install -y python git
git clone https://github.com/gregorymyron/truthbox-obd2.git ~/truthbox
bash ~/truthbox/termux/install_note2.sh
```

### Launch on the Note II
- **1-Tap Home Screen Icon**: Add the **Termux:Widget** widget to your LineageOS home screen and tap **`TruthBox-UI.sh`**.
- **Or from Termux**:
  ```bash
  ~/truthbox/termux/start_truthbox.sh
  ```
  This starts the local server on `http://127.0.0.1:8080`, holds a wake lock, and opens the Note II browser automatically.

---

## Connecting ELM327 Adapters on the Note II (`n7100`)
- **Wi-Fi ELM327 (Easiest on Stock/LineageOS Kernel)**: Join the adapter's Wi-Fi AP (e.g. `WiFi_OBDII`), then tap **Wi-Fi ELM327** (`tcp://192.168.0.10:35000`) in the UI. Works without root or custom USB kernel drivers.
- **USB OTG ELM327 (FTDI / CH340 / CP2102)**: Plug in via Micro-USB OTG cable. If your LineageOS kernel exposes `/dev/ttyUSB0` or `/dev/ttyACM0`, it auto-appears as a tap chip in the UI (note: non-root Android may need `chmod 666 /dev/ttyUSB0` via Magisk/root or a Termux USB bridge).
- **Bluetooth Classic ELM327**: Bind via `rfcomm bind 0 <MAC>` (rooted) and select `/dev/rfcomm0`.

---

## PC Bench Testing (Offline `--mock` Simulator)
Test every verdict path (`clean`, `suspect`, `fail`, `flaky_clone`) without a car:
```bash
# CLI full Truth Box scan
python3 -m truthbox.cli scan --mock --mock-profile suspect

# Start the 720x1280 Web UI on PC
python3 -m truthbox.cli serve --mock --mock-profile suspect
# Open http://127.0.0.1:8080
```
