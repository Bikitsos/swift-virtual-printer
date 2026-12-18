# Swift Virtual Printer

A virtual ESC/POS receipt printer for Windows (and other platforms). It listens on raw TCP port **9100** (JetDirect style), accepts ESC/POS print jobs and saves each one as a **PDF**. It runs in the system tray or as a command-line service.

Built with [PySide6](https://doc.qt.io/qtforpython/) and managed with [uv](https://docs.astral.sh/uv/).

## Features

- Raw TCP print server (default `0.0.0.0:9100`)
- ESC/POS to PDF rendering at 203 dpi for 58 mm or 80 mm paper
- A new PDF page at each paper cut, sized to fit its content
- System tray app with a settings window, job list, log view and new-job notifications
- Replies to real-time status requests (`DLE EOT`) so drivers that poll the printer don't stall
- Saves every job as received (raw `.bin` data and PDF), as finalized (exactly what goes to the real printer, logo included), and as a JSON text version with one field per printed line
- Preview any job in the app and reprint it to the real printer
- Shows the status of a **Cy-Net 100** fiscal device (via its RESTful API or file-based driver)
- Optionally forwards each job's original bytes to a real printer (network raw TCP or an installed Windows printer)
- Optional PNG/JPG logo printed at the top of every receipt, in the PDF and on the real printer
- Sorts jobs: receipts matching a configurable marker (default `-R-R-R-` on the first text line) get the logo and go to `receipts/`; Z reports (default: any line contains `Z REPORT`) go to `zreports/` without the logo; everything else prints without the logo and goes to `misc/`
- Optional automatic paper cut for documents that don't contain one (**Printer** tab → *Add a paper cut when the document has none*). It appends `GS V 66 0` (feed to the cutter, partial cut) to the final copy and the real printer, and records `"cut_added"` in the JSON.
- Job clean-up, on by default (**Printer** tab → *Reset the printer before each job and finish an unprinted last line*). It prepends `ESC @` to every job and adds a line feed if the last line was never printed (for example a Windows *Generic / Text Only* test page that ends with a form feed). Without this, such a job leaves text stuck in the printer's buffer, the cut is ignored, and the next receipt prints wrong. Disable it with `--no-cleanup`.

### Supported ESC/POS commands

| Area | Commands |
| --- | --- |
| Text style | `ESC !`, `ESC E`, `ESC G`, `ESC -`, `ESC M`, `GS !`, `GS B` |
| Layout | `LF`, `HT`, `ESC a`, `ESC 2`, `ESC 3`, `ESC $`, `ESC \`, `ESC d`, `ESC J` |
| Code pages | `ESC t` (CP437, 850, 852, 858, 860, 863, 865, 866, 1252) |
| Images | `ESC *`, `GS v 0`, `GS ( L` / `GS 8 L` (store and print raster graphics) |
| Barcodes | `GS k` (UPC-A, EAN-13, EAN-8, CODE39, ITF, CODABAR, CODE128), `GS h`, `GS w`, `GS H` |
| QR codes | `GS ( k` (size, error correction, store, print) |
| Paper | `GS V`, `ESC i`, `ESC m` (cut, which starts a new page) |
| Misc | `ESC @` reset; drawer kick, beeper and other unsupported commands are skipped safely |

Not supported: page mode, NV/downloaded logos, and UPC-E / CODE93 barcodes (these print as a labelled placeholder box).

## Requirements

- [uv](https://docs.astral.sh/uv/getting-started/installation/)
- Python 3.10+ (uv can install it for you)

## Installation

```powershell
git clone <repo-url> swift-virtual-printer
cd swift-virtual-printer
uv sync
```

## Usage

### System tray app

```powershell
uv run virtual-printer-gui              # open the window and the tray icon
uv run virtual-printer-gui --minimized  # start hidden in the tray
```

- **Tray icon:** green means listening, grey means stopped. Click it to open the window.
- **Right-click menu:** Show window, Preview last job, Settings..., About, Quit... (Settings and Quit ask for the service password).
- Closing the window hides it to the tray.
- Receipts are saved in the `receipts` folder next to the app (see [Saved receipts](#saved-receipts)).

#### Main window (for staff, touch friendly)

The main window is made for everyday use on a touch screen, with large buttons and rows:

- **Status cards** at the top: print service, real printer and fiscal device, plus the *Z due by* time when receipt signing is on (orange one hour before, red *Z OVERDUE*).
- **Filter buttons:** *Receipts*, *Z reports*, *Unsigned (N)* (receipts not signed and failed fiscal Z reports) and *All documents* (including misc).
- **Documents table:** time, type, status (*Printed*, *Signed*, *Re-signed*, *UNSIGNED*, *Z issued*, *Z (day already closed)*, *Z FAILED*), signature or error, and the job name. Tap to select (Ctrl/Shift for several), swipe to scroll, double-tap to preview.
- **Preview** shows the receipt. You can switch between *Final (as printed, with logo)* and *As received from the POS*, zoom, **Reprint**, or open the PDF.
- **Reprint** sends the final bytes to the real printer. Receipts and Z reports get a large **COPY** at the top.
- **Re-sign / Retry Z** signs unsigned receipts or retries a failed fiscal Z (unsigned receipts are also signed automatically when the device is back). With nothing selected on the *Unsigned* list, it does all unsigned receipts. **Print after re-signing** prints them as COPY.
- **Issue Z...** closes the fiscal day on the Cy-Net (see [Issue Z](#fiscal-tools)).
- Right-click (or press and hold) a row for: Preview, Reprint, Re-sign, Open final PDF, Open PDF as received, Open JSON, Copy JSON path, Show in folder.
- The fiscal buttons are only shown when the fiscal device is connected through the RESTful API.

#### Settings (password protected)

**Settings** (top right, or in the tray menu) asks for the service password and opens the settings window, which is made for keyboard and mouse:

| Page | Contents |
| --- | --- |
| Print service | Status, Start/Stop, Restart; listen address, port, idle timeout |
| Documents | Paper width, paper cut, clean up jobs; receipt rule, Z report rule, **Test on selected document** |
| Receipt printer | Forwarding to the real printer and its status |
| Logo | Logo image, width, dither, preview |
| Fiscal device | Connection, monitoring, receipt signing, automatic fiscal Z, status and the Z reminder, Show last Z, Resend sign files |
| Storage | Receipts folder, open folders, disk usage, empty folders, delete old jobs |
| Log | The log, Clear log, Copy diagnostics |
| System | Version, updates, change password, reset settings, About, Quit |

Click **Save & Restart service** to apply changes. Closing the window with unsaved changes asks whether to save or discard them.

### Fiscal device (Cy-Net 100)

The **Fiscal device** settings page shows the status of a Cy-Net 100 fiscal device by asking its driver.

| Connection | How | Settings |
| --- | --- | --- |
| RESTful API | `POST http://<address>:<port>/check_system` | Driver address and port (default `127.0.0.1:9999`); the driver's web service must be enabled |
| File-based driver (FES32) | Writes `S` to `command918.txt` in the command folder and reads `answer918.txt` from the answer folder (number 918 avoids clashing with the POS's own command files) | Command and answer folders (default `C:\FISCAL_REQUESTANSWER\COMMAND` / `ANSWER`) |

It shows **Ready**, a warning (e.g. *30 or fewer daily zerosets left*), an error (e.g. *Printer paper end detected*, *Z closure time limit*, *Paper end on device*) or *disconnected*, together with the device counters: last Z number, daily and total signatures, and remaining block signatures (REST); or daily signatures, total zerosets, device date/time, fiscal number and model (file driver). Error codes are translated using the tables in the Cy-Net 100 programmer's manual.

The main window shows a **Fiscal** status card. With *Check every 60 s* turned on (the default), a tray notification appears when the status changes. **Check now** checks immediately. Click **Save & Restart service** to save the fiscal settings.

#### Signing receipts

With **Sign receipts with the fiscal device before printing** ticked (RESTful API only, off by default), every **receipt** is signed before it is printed. Misc documents are not signed; Z reports are handled by the [fiscal Z](#fiscal-z-daily-zeroset) option.

1. The final receipt text (marker removed) is sent to `POST /sign_doc` as `{"doc": "..."}`.
   - Lines are separated by `\r\n`.
   - The logo and any other graphic become `[ΕΙΚΟΝΑ]`.
   - Cuts and trailing blank lines are left out.
   - Characters outside the Greek Windows code page 1253 become `?`, so the device doesn't reject the receipt.
2. The app waits up to 10 seconds for the answer, without blocking the window.
3. The signature block is printed after the last line of the receipt, before the paper feed and cut, as on the Cyprus reference receipts. `**** LEGAL RECEIPT ****` is centred and is left out if the POS already printed it. On 58 mm paper the signature is split into two lines of 20.

```
            **** LEGAL RECEIPT ****

FES S/N: CP-00600543
Signature:
7E2FC62ED90E68E404058D11F89DF4D4698F5BEA
```

If signing fails (driver not reachable, device disconnected, paper end, Z time limit, ...), the receipt still prints as a legal receipt, with the note required by law:

```
            **** LEGAL RECEIPT ****

There is no fiscal signature due to FES failure
```

A tray warning appears, the error is logged, and the job shows in **red as UNSIGNED** in the main window. The job's JSON gets a `"fiscal"` section with the `doc` that was sent and either the signature data (`signature`, `device_serial`, `z_no`, `daily_signatures`, `total_signatures`, `date`, `time`) or the `error`. On the command line: `--fiscal-sign [--fiscal-host 127.0.0.1] [--fiscal-port 9999]`.

#### Automatic re-signing, re-sign and copies

The main window lists every document. Signed receipts are green (*Signed* or *Re-signed*, with the signature and the number of copies printed). Unsigned receipts are red (*UNSIGNED*, with the error). The **Unsigned** button shows how many are waiting.

- **Automatic re-signing:** receipts printed with the failure note (last 31 days) are sent to `sign_doc` again automatically, **without reprinting** them:
  - as soon as a new receipt is signed again (the device is back),
  - when the fiscal status check reports *Ready*,
  - every 60 seconds while some are still pending,
  - and always **before a Z**, so they are part of it.
  The oldest is signed first, and a run stops at the first failure. A tray message reports how many were signed.
- **Re-sign / Retry Z:** does the same by hand for the selected documents (or, with nothing selected on the *Unsigned* list, for all unsigned receipts; failed Zs only when selected).
  - The exact same `doc` text is sent to `sign_doc` again.
  - On success, the *no fiscal signature* note in the final receipt is replaced by the signature block.
  - The final `.bin`, final PDF and JSON are updated. The JSON gets `resigned` (time) and `first_error`.
  - With **Print after re-signing** ticked (off by default; the law doesn't require a reprint), the signed receipt is printed as a **COPY**.
- **Reprint:** every reprint of a receipt or Z report (signed or not) gets a large, bold, centred **COPY** at the very top, and the JSON counts `copies_printed`. All fiscal calls (new receipts, re-signing, Z) go to the device one at a time.
- **Preview** or double-tap shows the final receipt.

#### Fiscal Z (daily zeroset)

With **Issue the fiscal Z (daily zeroset) when the POS prints a Z report** ticked (RESTful API only, off by default), a job that matches the [Z report rule](#z-reports) closes the fiscal day on the Cy-Net. No receipt data is sent: the device already holds the day's signatures.

1. Receipts that printed with the failure note are signed first, so they are part of this Z. If that fails, a tray warning says how many will not be in it.
2. `check_system` is called.
   - If no receipts were signed since the last Z (`daily_signatures` = 0), the day is **not** closed again. `get_z` returns the last Z, and it is printed with the note *(Day already closed: last Z)*. This protects against a reprinted or duplicate Z report.
   - Otherwise `make_z` issues the Z (up to 90 s). The FSD prints its own Z report at the same time; keep both together.
3. The Z data is added to the POS's Z report before the cut, as on the reference Z reports:

```
            **** LEGAL RECEIPT ****

A/A Number of Z-report: 22
Number of legal receipts: 2
FES S/N: CP-00600543
Signature:
AF5323E9467CECE64BC25E2AC327B85AF300CD7D
```

If it fails, the Z report prints *There is no fiscal signature due to FES failure*. It appears in red as **Z FAILED** in the main window. It is **not** retried automatically (a retry would close the fiscal day): the receipts are signed when the device is back and are part of the next Z. You can still select it and click **Re-sign / Retry Z**. The same check prevents a second Z if the day was closed in the meantime. Z reports are listed with type *Z report* and status *Z issued*, *Z (day already closed)* or *Z FAILED*. On the command line: `--fiscal-z`.

#### Cyprus test scenarios

The three FSD test scenarios (normal day; FSD disconnected for receipt #2; FSD disconnected for receipt #2, the Z and receipt #3) behave as on the reference photos: receipts printed during the failure are legal receipts with the failure note, they are signed automatically once the FSD answers (no reprint), and the next Z shows all of them in *Number of legal receipts* (e.g. 4 in scenario 3).

#### Z deadline reminder and capacity warnings

- **24-hour Z reminder.** The Cy-Net refuses to sign more than 24 hours after the first signature since the last Z (error 20, *Z closure time limit*). The Fiscal device settings page shows *Z report due by dd/mm hh:mm*, calculated from the first signed receipt since the last fiscal Z. The reminder is updated every minute and after every receipt.
  - **One hour before:** it turns orange in the main window's *Z due by* card, and a tray warning appears.
  - **When the deadline passes:** it turns red and shows *Z OVERDUE*, with another tray warning.
  - It is only active when receipt signing is on.
- **Capacity warnings.** The fiscal status turns orange (warning) for *Only N signatures left in the current block* (RESTful API, 100 or fewer) and *30 or fewer daily zerosets left in fiscal memory* (file-based driver). *Fiscal memory full* and *Fiscal unit is full* are shown as errors.

#### Fiscal tools

These need the RESTful API connection:

| Tool | Where | What it does |
| --- | --- | --- |
| **Issue Z...** | Main window | Closes the fiscal day (`make_z`) when the POS can't. It asks for confirmation (it can't be undone) and warns about unsigned receipts from today. It uses the same double-Z guard as the automatic Z. A Z slip with the fiscal Z data is saved in `zreports/` and printed on the real printer. |
| **Show last Z** | Settings > Fiscal device | Shows the data of the last Z (`get_z`): Z number, signature, counters, date/time. |
| **Resend sign files** | Settings > Fiscal device | Asks the driver to resend its sign files (`resend_files`). |

### Service password

The settings window and Quit ask for the service password. Ask your administrator for it. After 3 wrong attempts they are locked for 60 seconds. The password is changed on the **System** page. A changed password is saved in the user's settings. The menu prevents casual changes by staff; it is not protection against someone with full access to the computer.

### Updates

The app checks [GitHub Releases](https://github.com/Bikitsos/swift-virtual-printer/releases) for a newer version 5 seconds after it starts. Turn this off under **Help → Check for updates on startup**. When an update is found, a tray notification appears; click it to see what's new. To check by hand, use **Help → Check for updates...** or the tray menu.

Choosing **Download and install** does the following:

1. downloads `SwiftVirtualPrinter-Setup-X.Y.Z.exe` from the release and checks it against the SHA-256 digest GitHub publishes (only GitHub HTTPS addresses are accepted)
2. starts the installer silently and closes the app (Windows asks for permission if the app was installed for all users)
3. restarts the app once the update has finished; settings and receipts are kept

When running from source (`uv run`), the app only offers to open the release page.

### Command line

```powershell
uv run virtual-printer [options]
```

| Option | Default | Description |
| --- | --- | --- |
| `--host` | `0.0.0.0` | Address to bind |
| `--port` | `9100` | TCP port |
| `--output` | `<app>/receipts` | Receipts folder (gets `bin/`, `pdf/`, `json/` and `final/` subfolders) |
| `--paper` | `80` | Paper width in mm (`58` or `80`) |
| `--idle-timeout` | `10` | Seconds of inactivity that end a job |
| `--forward-host` | | Also send each job to a real network printer (raw TCP) |
| `--forward-port` | `9100` | Port for `--forward-host` |
| `--logo` | | PNG/JPG printed at the top of every job |
| `--logo-width` | `60` | Logo width as % of the paper width |
| `--logo-dither` | off | Dither the logo (better for photos and gradients) |
| `--auto-cut` | off | Add a paper cut to jobs that don't contain one |
| `--no-cleanup` | | Don't reset the printer before each job or finish an unprinted last line |
| `--forward-printer` | | Also send each job to an installed Windows printer (RAW); cannot be combined with `--forward-host` |

Press `Ctrl+C` to stop.

### Sending a test job

With the printer running:

```powershell
uv run python scripts/send_test.py [host] [port]
```

This sends a sample receipt with styled text, an image, a CODE128 barcode, a QR code and a cut.

## Receipts and other documents

The POS marks real receipts with a marker text on a known line. The rule is set on the **Receipts** tab:

| Setting | Default | Meaning |
| --- | --- | --- |
| Marker text | `-R-R-R-` | Text that identifies a receipt. Leave it empty to treat **every** job as a receipt. |
| Look at | text line 1 | Which printed text line to check, or **any line** (anywhere in the job). Blank lines and images are not counted, so text line 1 is the first line with text. |
| The line | is exactly the marker | Or *contains the marker*, when the marker is part of a longer line |
| Remove the marker from the printout | on | The marker is removed from what's printed. The whole line goes when nothing else is printed on it. |

**Test on selected document** checks both rules against the document selected in the main window (or the last one received). It shows where the job would go and lists its text lines: lines checked by the receipt rule are marked `>` and lines matched by the Z report rule are marked `Z`.

### Z reports

**Detect Z reports** (on the Documents settings page, on by default) uses its own marker rule, with the same settings as above. The default is *any line contains* `Z REPORT`, and the marker is not removed. Z reports are checked **before** receipts. A job that matches is printed **without the logo** and saved in a `zreports` folder next to the `receipts` folder, with the same subfolders. If a Z report also carries the receipt marker, that marker is removed as well. Untick the group, or leave the marker empty, to turn detection off.

| Job | What happens | Saved in |
| --- | --- | --- |
| Matches the Z report rule | Printed without the logo (marker removed only if enabled) | `zreports/` |
| Matches the receipt rule | The marker is removed (if enabled) and the [logo](#logo) is added. This is what's printed and saved as final. | `receipts/` |
| Anything else (reports, kitchen tickets, test pages...) | Printed exactly as received, **without** the logo | `misc/` |

All three kinds are forwarded to the real printer, shown in the main window (misc as type *Other* in grey, Z reports in blue), and can be previewed and reprinted. The `misc` and `zreports` folders sit next to the `receipts` folder and have the same subfolders. The Storage settings page can empty each of them. The as-received copies in `bin/` and `pdf/` still contain the markers. Greek markers work with the Greek code pages (`ESC t` 14 / 15 / 47).

#### Removing lines from other documents

**Other documents: remove lines** (Documents settings page, off by default) lists texts, one per line. In every *other* document (not a receipt or Z report, so never a fiscal document), each printed line that contains one of these texts is removed before printing. Matching is not case sensitive and works with Greek. Only the line's text and its line feed are removed; formatting commands (bold, alignment, cut) are kept. The removed lines are logged and listed in the job's JSON as `removed_lines`, and **Test on selected document** shows which lines would go. The as-received copy in `bin/` and `pdf/` is unchanged. On the command line: `--misc-remove TEXT` (repeatable).

On the command line: `--receipt-marker TEXT`, `--marker-line N` (`0` = any line), `--marker-contains`, `--keep-marker`, `--zreport-marker TEXT` (empty = off), `--zreport-line N`, `--zreport-exact`.

## Saved receipts

Each job is saved under the same name (`job_YYYYMMDD_HHMMSS_NNNN`) in four subfolders:

```
receipts/
  bin/    raw ESC/POS bytes exactly as received from the POS
  pdf/    PDF of the receipt as received
  final/  finalized receipt as sent to the real printer (logo and all):
          .pdf to view/share, .bin used for reprints
  json/   text version of the final receipt
```

The `receipts` folder sits next to `SwiftVirtualPrinter.exe` (or in the project root when running with `uv run`). The installer makes it writable for normal users and keeps it on uninstall. If the folder can't be written to, the app uses `%LOCALAPPDATA%\Swift Virtual Printer\receipts` instead. You can choose a different folder in the window or with `--output`.

In the JSON file, every printed line is a separate field. Images, barcodes, QR codes and cuts appear as markers:

```json
{
  "job": "job_20261112_095239_0001",
  "received": "2026-11-12T09:52:39",
  "client": "127.0.0.1:51739",
  "size_bytes": 1230,
  "paper_mm": 80.0,
  "app": "Swift Virtual Printer 0.1.1",
  "files": { "bin": "bin/job_20261112_095239_0001.bin", "pdf": "pdf/job_20261112_095239_0001.pdf" },
  "line_count": 19,
  "lines": {
    "line_001": "SWIFT STORE",
    "line_002": "123 Main Street",
    "line_013": "[IMAGE 128x48]",
    "line_014": "[BARCODE code128] 1234567890",
    "line_015": "[QR] https://example.com/receipt/42",
    "line_019": "[CUT]"
  }
}
```

## Logo

On the **Logo** settings page, tick **Print logo at the top of every receipt**, choose a PNG or JPG, set the width (as a percentage of the paper width) and click **Save & Restart service**. The preview shows exactly what the printer will print in black and white.

- The image is scaled to the chosen width. Transparent areas print white.
- By default the image is converted to pure black and white: anything darker than 50% grey prints black. This works best for logos. Turn on **Dither** for photos or gradients.
- The logo is inserted centred at the top of each job (after the job's own reset command), as standard ESC/POS raster graphics (`GS v 0`) that almost every receipt printer supports.
- It appears in the PDF and JSON (as `[IMAGE WxH]`, with a `"logo"` field), and it is also sent to the [real printer](#forwarding-to-a-real-printer) when forwarding is on.
- The `bin/` and `pdf/` copies hold the job exactly as the POS sent it, without the logo. The `final/` copies include it.

## Forwarding to a real printer

The virtual printer can pass every job on, byte for byte, to a real ESC/POS printer while still saving the PDF. Set this up in the **Forward to real printer** section of the window, or with the command-line options above.

- **Network printer:** sends the job over raw TCP to `host:port` (usually port 9100).
- **Installed Windows printer:** sends the job to the Windows print queue with the `RAW` datatype, so the driver doesn't change it. This works with USB receipt printers installed in Windows.

Forwarding runs in the background. A failure (for example the printer being offline) is written to the log and does not affect the PDF. Settings that would forward to the virtual printer itself are refused. Do not point a Windows printer queue back at the virtual printer, because that would also create a loop.

### Printer status

The **Forwarding** tab shows whether the real printer is ready (**Check now** checks immediately). The status bar shows it too: green means ready, orange means online but with a warning such as *paper near end*, red means offline. With *Check every 30 s* turned on (the default), a tray notification appears when the printer goes offline, runs out of paper, or comes back. Reprinting to a printer that looks offline asks for confirmation first.

| Printer type | How the status is read | Detects |
| --- | --- | --- |
| Network (raw TCP) | ESC/POS real-time status `DLE EOT 1-4` | offline, cover open, paper near end/out, cutter and other errors, no response |
| Installed Windows printer with the **Epson Advanced Printer Driver** (e.g. TM-T88IV USB) | Epson Status API (`EpsStmApi.dll`) | offline/turned off, cover open, paper near end/out, cutter and other errors |
| Other installed Windows printers | Windows print queue | paused, offline / "Use printer offline", paper problems, error, jobs stuck in the queue |

The Receipt printer settings page shows which method was used (*via ...*). If the Epson Status API isn't installed, the app falls back to the Windows print queue. The queue is less precise: a USB printer that is switched off often shows up only once a job gets stuck.

## Building a Windows exe

```powershell
.\build.bat            # build with the current version
.\build.bat patch      # 0.1.0 -> 0.1.1, then build
.\build.bat minor      # 0.1.0 -> 0.2.0, then build
.\build.bat major      # 0.1.0 -> 1.0.0, then build
.\build.bat 2.3.4      # set an exact version, then build
```

### Versioning

The version is defined in one place: `__version__` in [src/swift_virtual_printer/__init__.py](src/swift_virtual_printer/__init__.py). The package metadata, the exe's file properties (right-click → Properties → Details), the installer file name, the window title, the tray tooltip, the **About** screen and `--version` all read it from there. Show or change it without building:

```powershell
uv run python scripts/bump_version.py          # show the current version
uv run python scripts/bump_version.py patch    # bump it
```

Each exe build also records its build date and git commit, and the **About** screen (Help → About, or About in the tray menu) shows them.

### Publishing a GitHub release

```powershell
.\release.bat patch    # or minor, major, or an exact X.Y.Z
```

`release.bat` checks that you are on `main` with no uncommitted changes, bumps the version, commits, creates the tag `vX.Y.Z` and pushes both. Pushing the tag starts the [Release workflow](.github/workflows/release.yml), which runs on a Windows runner and:

1. checks that the tag matches `__version__`
2. builds the exe and the installer with `build.bat`
3. publishes a GitHub release with auto-generated release notes, with `SwiftVirtualPrinter-Setup-X.Y.Z.exe` and `SwiftVirtualPrinter-X.Y.Z-portable.zip` attached

You can follow progress under the repository's **Actions** tab. A release can also be started by pushing any `vX.Y.Z` tag by hand, as long as it matches `__version__`.

To test the build pipeline without publishing anything, run the workflow by hand: `gh workflow run release.yml` (or **Actions → Release → Run workflow**). A manual run builds the exe and installer but skips the version check and publishing.

`build.bat` installs the build dependencies, closes any running copy of the app, and builds the app folder `dist\SwiftVirtualPrinter\` (`SwiftVirtualPrinter.exe` plus an `_internal` folder, no console window). It also builds a portable zip of that folder, `dist\SwiftVirtualPrinter-X.Y.Z-portable.zip`. Python does not need to be installed on the target machine. The exe accepts `--minimized`.

The app is built as a folder rather than a single exe on purpose. A single-file exe unpacks Python into `%TEMP%\_MEI...` every time it starts, and antivirus scanners or temp cleaners can break that, causing *"Failed to load Python DLL"* errors. The folder build loads everything from the install folder and starts faster.

If [Inno Setup 6](https://jrsoftware.org/isinfo.php) is installed (`winget install JRSoftware.InnoSetup`), it also builds an installer, `dist\SwiftVirtualPrinter-Setup-<version>.exe`, from [installer.iss](installer.iss). The version number comes from `pyproject.toml`.

The installer:

- installs for all users (admin) or only the current user (you choose in the setup dialog)
- adds Start Menu shortcuts, plus an optional desktop shortcut
- can start the app with Windows, minimized to the tray (on by default)
- can add a Windows Firewall rule for port 9100 (off by default, admin installs only)
- registers an uninstaller under **Settings → Apps** and in the Start Menu

Uninstalling closes the app and removes its files, shortcuts, startup entry, firewall rule and saved settings. Printed PDFs are kept.

To build only the exe by hand:

```powershell
uv run --group build pyinstaller --noconfirm --clean virtual-printer.spec
```

## Printing from Windows

1. Open **Settings → Bluetooth & devices → Printers & scanners → Add device → Add manually**.
2. Choose **Add a printer using an IP address or hostname**.
3. Enter the machine's address (for example `127.0.0.1`) and select **TCP/IP Device**.
4. When asked for the port type, use **Standard / Generic Network Card** with **Raw** protocol on port **9100**.
5. Pick an ESC/POS driver (for example a vendor's "TM-T88" or "POS-80" driver). **Generic / Text Only** also works for plain text.

Point-of-sale software that prints straight to a network printer can be given the IP address and port 9100 directly.

## How a job ends

A job is finished when the client closes the connection. If the client keeps the connection open, the job ends after the idle timeout. Jobs larger than 64 MB are rejected.

## Security

By default the printer listens on all network interfaces, like a real network printer, so anyone on your network can send it jobs. Use `--host 127.0.0.1` (or set the listen address in the settings window) to accept only local jobs. Allow port 9100 through the Windows Firewall only if other machines need to print to it.

## Project layout

```
src/swift_virtual_printer/
  escpos.py   ESC/POS parser that builds a page layout
  render.py   PDF renderer (QPdfWriter / QPainter)
  server.py   TCP print server (QTcpServer)
  forward.py  forwarding to a real printer (raw TCP / Windows spooler)
  updater.py  update check, download and install from GitHub Releases
  logo.py     PNG/JPG logo conversion and injection into jobs
  main.py     command-line entry point
  gui.py      system tray app
scripts/
  send_test.py  sends a sample receipt
```
