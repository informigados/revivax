<p align="left">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="web/static/images/revivax-logo-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="web/static/images/revivax-logo-light.svg">
    <img src="web/static/images/revivax-logo-light.svg" alt="RevivaX" width="260">
  </picture>
</p>

**Local file recovery for Windows, Linux, and macOS**

<p align="left">
  <a href="https://github.com/informigados/revivax/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-MIT-22c55e.svg" alt="License"></a>
  <a href="https://github.com/informigados/revivax/releases/tag/v2.2.0"><img src="https://img.shields.io/badge/release-v2.2.0-0078D6" alt="RevivaX release v2.2.0"></a>
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white" alt="Python 3.10+"></a>
  <a href="https://github.com/informigados/revivax/releases/latest"><img src="https://img.shields.io/badge/platform-Windows%20%7C%20Linux%20%7C%20macOS-0078D6" alt="Windows, Linux, and macOS downloads"></a>
  <img src="https://img.shields.io/badge/backend-Flask-000000?logo=flask&logoColor=white" alt="Flask">
  <a href="https://github.com/informigados/revivax/blob/main/SECURITY.md"><img src="https://img.shields.io/badge/security-policy-2563eb" alt="Security Policy"></a>
  <a href="https://github.com/informigados/revivax/blob/main/CONTRIBUTING.md"><img src="https://img.shields.io/badge/contributions-welcome-f59e0b" alt="Contributing"></a>
  <a href="https://deepwiki.com/informigados/revivax"><img src="docs/assets/deepwiki.svg" alt="DeepWiki"></a>
</p>

## 🧭 Overview

**RevivaX 2.2.0** scans folders, physical disks, and raw disk images on Windows, Linux, and macOS. It reads the source without writing to it, displays recoverable candidates in a local dashboard, and extracts selected files to an explicit destination.

The current implementation is designed for **local execution only**. The web interface binds to `127.0.0.1`, the scanner avoids writes to scanned devices, and recovery output is written only to explicitly selected destinations.

The interface opens in **Portuguese (Brazil)** by default, with translations in **English**, **Portuguese (Portugal)**, and **Spanish**. It follows your system’s light or dark theme initially. Use the theme button to save a different preference.

![RevivaX 2.2.0 Overview in English](docs/assets/revivax-en.png)

## Downloads

Download [RevivaX 2.2.0](https://github.com/informigados/revivax/releases/tag/v2.2.0) from GitHub Releases. Choose the Windows x64 installer or the Linux/macOS archive for your architecture. The release includes `SHA256SUMS.txt` for download verification. [Latest stable release](https://github.com/informigados/revivax/releases/latest)

## ✨ Features

- 🔎 **Quick Scan and Deep Scan** for signature-based discovery and structural format validation.
- 🧩 **Declarative signature catalog** in `core/signatures/builtin.json` with offsets, optional footers, size bounds, and format-specific validation.
- 💽 **Read-only physical disk access** on Windows, Linux, and macOS with the appropriate OS permissions.
- 📁 **Folder and disk image input** for scanning accessible files or an existing raw image.
- 🗂️ **Filesystem metadata** from NTFS for supported Windows folders and from NTFS, FAT32, exFAT, and extent-based ext4 for supported volumes and disk images.
- 🧾 **Raw imaging** with resumable checkpoints and a manifest containing the SHA-256 digest and unreadable-block details.
- 🧠 **SMART health monitoring** with bundled `smartctl` and a basic PowerShell fallback on Windows.
- ❔ **In-app Help** with 23 FAQs in all four interface languages. The results screen links directly to explanations of why scans find active files, what each file state means, and how to preview and recover files.
- 👁 **File previews** for common raster images, text, and ZIP directory entries. Preview runs before recovery and is available for partial results after stopping a scan. Other formats show result details.
- **Search and saved sessions** with combined filters, persistent local scan history, and portable session files for evidence review.
- ♻️ **Selective recovery** of discovered files to a separate output directory.
- 📊 **Local dashboard** with scan progress, results, logs, and system status.
- 🌐 **Multilingual interface** with Portuguese (Brazil) as default plus English, Portuguese (Portugal), and Spanish.
- 🔒 **Read-only scanning policy** for the source device.
- 📦 **Native packages** for Windows x64, Linux x64 and ARM64, and macOS Intel and Apple Silicon.

## 🚀 Which `.bat` file should you use?

There are now **three** `.bat` files in the repository, each with a clear purpose:

- `RevivaX.bat`
  The **official launcher** for running the system on Windows.
  It:
  - requests administrator elevation when needed,
  - checks whether Python is available,
  - verifies required dependencies,
  - installs only runtime dependencies if missing,
  - starts `main.py`.

- `build.bat`
  The **build script** for packaging RevivaX with PyInstaller.
  It generates `dist\RevivaX\RevivaX.exe`.

- `build-installer.bat`
  The **installer build script** for packaging the PyInstaller output with Inno Setup.
  It generates `dist\installer\RevivaX-Setup.exe`.

## ⚙️ Runtime behavior

When you launch the application through `RevivaX.bat`, the startup flow is:

1. Elevate to administrator if needed.
2. Check Python availability.
3. Verify core dependencies.
4. Install missing runtime dependencies.
5. Start `main.py`.

Inside `main.py`, RevivaX also:

- prepares required directories,
- initializes the recovery and SMART managers,
- checks `smartctl` availability,
- binds to `127.0.0.1`,
- finds the first available port starting from `5000`,
- opens a desktop window when a supported backend is available. Use `--no-webview` to open it in the browser or `--no-browser` to run only the local server.

Persistent restoration of the last scan is **disabled by default** to avoid mixing old state into a new session. If needed for diagnostics, enable it explicitly with:

```bat
set REVIVAX_RESTORE_LAST_JOB=1
python main.py
```

Other supported environment variables:

- `REVIVAX_RESTORE_LAST_JOB`
  Enables automatic restoration of the last saved recovery job when set to `1`, `true`, `yes`, or `on`.
- `REVIVAX_ALLOWED_ORIGINS`
  Optional comma-separated allowlist for local cross-origin API access.
  Example:

```bat
set REVIVAX_ALLOWED_ORIGINS=http://localhost:5000,http://127.0.0.1:5000
python main.py
```

## 🛠️ Requirements

- Python 3.10 or newer when running from source on Windows, Linux, or macOS
- Windows 10 or Windows 11 (64-bit) and [Microsoft Edge WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/) for the Windows installer and desktop window
- OS permissions to read a physical disk. On Linux and macOS, attached disks appear in the drive list alongside mounted folders.

Official packages include `smartctl` 7.5, its drive database, licence, and corresponding source. When running from source, RevivaX can use smartmontools installed through a system package manager. The SMART screen shows which engine is available. Building the Windows installer requires Inno Setup 6.

## ▶️ Quick Start

Download `RevivaX-Setup.exe` from the [latest GitHub release](https://github.com/informigados/revivax/releases/latest), or run `build-installer.bat` to build the installer locally. Close RevivaX before running the installer to upgrade. The installer offers a desktop shortcut selected by default. RevivaX opens maximized from the desktop or Start menu. Use the title bar to minimize, restore, maximize, or close the window.

Open **Recovery**, select a drive or enter the full path to a folder or raw disk image, and start a scan. Select the results you want and choose a **Recovery destination** before extracting them.

Use a separate physical drive for disk images and recovered files. **Image first** is selected by default for physical disks. The imaging controls pause, resume, or stop the copy and preserve a checkpoint. Deep scans can inspect supported volume layouts within GPT and MBR disk images. Use **Export report** to save a JSON record of scan and recovery evidence, or **Export session** to share a portable copy of the results for review.

### Recovery coverage

In **Recovery → Browse the format catalog**, search by extension or format name. The catalog is grouped by use and shows the detection method for each entry.

In the results, combine search by name, extension or original path with size, file state and discovery filters. The selection count shows how many selected files match the current filters across all pages. Use the eye button to open a preview. When a scan is stopped, the results found so far remain available for selection and recovery.

The **State** column distinguishes existing files, files with deletion evidence, results whose state is unknown, and raw fragments shown as **Other**. Use the counters above the filters to switch between these groups. Confidence is shown separately for each candidate.

Open **Sessions** to browse, reopen, import, export, or delete saved scans. A reopened local folder or image session allows preview and extraction when its source and selected files can be verified. Imported sessions are stored locally for review. Deleting a session removes it from the history and leaves the original media and recovered files intact. Exported sessions may contain local paths. Sessions reopen results already found. Resuming the scanner itself across restarts is a separate capability.

| Detection method | How recovery works | Examples |
| --- | --- | --- |
| By signature | Identifies a binary signature or a known container subtype in the data. The quality of carving depends on the structural checks available for that format. | PDF, PNG, JPEG, WAV, ZIP, DOCX, TAR, ISO, CAB, OLE2 |
| Header identification | Identifies a file by an exact PRONOM header when its boundary is known, such as in an accessible folder. | ArcExplorer projects, design files, scientific formats, and legacy archives |
| By metadata | Uses a known name from an accessible folder or a readable filesystem record. Deep metadata recovery supports NTFS, FAT32, exFAT, and extent-based ext4 layouts. | Python, TypeScript, shell scripts, CSV, JSON, SVG, DWG, DMG, EXE, DLL, MSI |

The catalog contains 654 extension entries and 532 distinct patterns across signature carving and header identification. The header supplement uses fixed rules from PRONOM v125 by The National Archives (UK), under the [Open Government Licence v3.0](https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/). [PRONOM signature files](https://pronom.nationalarchives.gov.uk/signature-list)

Conventional development names such as `Dockerfile`, `Makefile`, `.gitignore`, and `.env` are preserved in unique recovery subfolders. A macOS `.app` bundle is a directory. Files within the bundle can be recovered individually when readable.

- Deep scans can rebuild resident files and fragmented files from readable NTFS records. With **All types** selected, supported filesystem metadata can also yield files without a binary signature, including text and JSON.
- Extent-based ext4 recovery can use surviving directory entries and inode mappings. A deleted file is selected by metadata only if its inode and all its initialized data blocks still appear free. Sparse regions are returned as zeros.
- Raw carving validates container boundaries for WAV, AVI, WebP, USTAR, and ISO 9660. MP4 and MOV detection uses the start of the `ftyp` box.
- ZIP carving checks the central directory, the end record, and the archive comment, then detects common ZIP-based formats by their entries. It supports ordinary single-volume ZIP archives up to 128 MiB in raw scans. ZIP64 and split ZIP archives fall outside that validation.
- OLE2 carving uses root storage streams to identify DOC, XLS, PPT, and Outlook MSG. Other or ambiguous compound files are labelled `.ole`. The raw OLE2 scan window is up to 128 MiB.
- In **Deep Scan**, choose **All types** and enable **Look for fragments in free space** on an NTFS, FAT32, or exFAT image. RevivaX reads clusters marked free and skips clusters covered by existing metadata results. The limits are 256 MiB of free data, the first 8 GiB of the data area, or 4,096 fragments per inspected volume. Unclassified fragments are exported byte-for-byte as `.bin`.

### Recommended: Windows launcher

```bat
RevivaX.bat
```

This is the simplest and official way to start the project on Windows.

### Manual start

```bash
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
python main.py
```

On Windows, RevivaX opens in a desktop window when WebView2 is available. To use a browser, run `python main.py --no-webview` or open the local address shown in the terminal:

```text
http://127.0.0.1:5000
```

If port `5000` is already in use, RevivaX automatically selects the next available local port.

### Linux and macOS

Download the `.tar.gz` archive for your operating system and CPU from the [latest GitHub release](https://github.com/informigados/revivax/releases/latest). Choose `x64` for Intel or AMD 64-bit systems and `arm64` for Apple Silicon or ARM64 Linux. Extract the archive and open `RevivaX.app` when included, or run `./RevivaX/RevivaX` from the extraction directory. Linux archives are built on Ubuntu 22.04. The macOS archives are ad hoc signed and are not notarized. Verify a download using the release's `SHA256SUMS.txt`.

To run from source:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python main.py
```

On macOS, RevivaX can use a native Cocoa window. On Linux, a source installation can use a [supported GTK or Qt desktop backend](https://github.com/r0x0r/pywebview/blob/master/docs/guide/installation.md). A Linux package can open a standalone window through an installed Chromium-compatible browser. The same dashboard also works in the default browser.

Select a physical disk from the drive list for direct read-only access. A mounted volume selected by its mount path exposes accessible files. Signature carving works on readable raw sources. The folder picker uses Tk when available, and path fields accept manual input.

The Linux data directory is `${XDG_DATA_HOME:-$HOME/.local/share}/revivax`. On macOS it is `~/Library/Application Support/RevivaX`. Set `REVIVAX_HOME` to choose a different directory for runtime data.

To build the app on the current platform, install `requirements-dev.txt`, run `python scripts/prepare_smartctl.py`, then run `python -m PyInstaller --noconfirm RevivaX.spec`. Preparing smartctl uses 7-Zip on Windows and a C++ compiler plus make on Linux and macOS. Open `dist/RevivaX.app` on macOS or run the executable from `dist/RevivaX/` on Linux.

## 🧪 Validation

The current project includes smoke coverage for the most important flows:

```bash
pip install -r requirements-dev.txt
python -m pytest -q
```

Tests cover raw images, NTFS/FAT32/exFAT/ext4 fixtures, imaging, format validation, previews, and reopening completed and stopped sessions. The [release workflow](.github/workflows/release.yml) tests the installed Windows application, native disk reads from disposable devices, and Linux/macOS archives on Ubuntu 22.04 and 24.04 in x64 and ARM64, macOS 15 on Intel and Apple Silicon, and macOS 26 on Apple Silicon. These runs exercise virtual machines and disposable devices. Feedback from physical disks should include the OS version, CPU architecture, and type of source used.

Run the [reproducible recovery benchmark](CONTRIBUTING.md#recovery-benchmark) to compare extracted contents by SHA-256 on synthetic disk images. The baseline reports exact matches and partial or nonmatching outputs separately.

## 📦 Packaging

### Build the executable with PyInstaller

```bat
build.bat
```

This uses the official [RevivaX.spec](RevivaX.spec) and produces:

```text
dist\RevivaX\RevivaX.exe
```

Packaging details:

- the installer, shortcuts, and desktop window use the RevivaX icon,
- static and template assets are bundled,
- the executable is marked to request **administrator elevation**,
- writable runtime data is redirected to a user-writable application directory when running as a packaged app.

### Build the installer with Inno Setup

```bat
build-installer.bat
```

This requires `ISCC.exe` from **Inno Setup 6** and produces:

```text
dist\installer\RevivaX-Setup.exe
```

The repository includes the installer script in [installer.iss](installer.iss).

## 🏗️ Project Structure

```text
revivax/
├── core/
│   ├── carver.py
│   ├── recovery.py
│   ├── scanner.py
│   ├── smart_monitor.py
│   └── smartctl_setup.py
├── tests/
│   └── test_smoke.py
├── tools/
├── web/
│   ├── app.py
│   ├── static/
│   └── templates/
├── build.bat
├── build-installer.bat
├── installer.iss
├── RevivaX.bat
├── RevivaX.spec
├── main.py
├── requirements.txt
├── requirements-dev.txt
├── CONTRIBUTING.md
├── SECURITY.md
└── README.md
```

## 🔒 Security Notes

- RevivaX binds to **localhost only** (`127.0.0.1`).
- Source scanning is intended to remain **read-only**.
- Recovery output is written to a separate target directory.
- Device and file inputs in the web layer are sanitized before sensitive operations.
- Protected system directories are rejected as recovery destinations.

Please read [SECURITY.md](SECURITY.md) before reporting vulnerabilities.

## 📝 Changelog

See the [changelog](CHANGELOG.md) for release notes and version history.

## 🤝 Contributing

Contributions are welcome. Before opening a pull request, read [CONTRIBUTING.md](CONTRIBUTING.md) for the expected workflow, testing guidance, and project-specific constraints around read-only recovery behavior.

## 👥 Authors

- [Alex Brito](https://github.com/alexbritodev)
- [INformigados](https://informigados.com.br/)

## 📄 License

This project is licensed under the [MIT License](LICENSE).
