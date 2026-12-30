<p align="left">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="web/static/images/revivax-logo-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="web/static/images/revivax-logo-light.svg">
    <img src="web/static/images/revivax-logo-light.svg" alt="RevivaX" width="260">
  </picture>
</p>

**Local file recovery for Windows**

<p align="left">
  <a href="https://github.com/informigados/revivax/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-MIT-22c55e.svg" alt="License"></a>
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white" alt="Python 3.10+"></a>
  <img src="https://img.shields.io/badge/platform-Windows%2010%2F11-0078D6?logo=windows&logoColor=white" alt="Windows 10/11">
  <img src="https://img.shields.io/badge/backend-Flask-000000?logo=flask&logoColor=white" alt="Flask">
  <a href="https://github.com/informigados/revivax/blob/main/SECURITY.md"><img src="https://img.shields.io/badge/security-policy-2563eb" alt="Security Policy"></a>
  <a href="https://github.com/informigados/revivax/blob/main/CONTRIBUTING.md"><img src="https://img.shields.io/badge/contributions-welcome-f59e0b" alt="Contributing"></a>
  <a href="https://deepwiki.com/informigados/revivax"><img src="docs/assets/deepwiki.svg" alt="DeepWiki"></a>
</p>

## 🧭 Overview

**RevivaX** is a Windows-first file recovery system focused on safe, read-only inspection of drives, folders, and raw disk images. It combines a Flask-based local dashboard with a Python recovery engine that can scan by file signatures, estimate recoverability, inspect SMART health data, and carve matching files to a separate output directory.

The current implementation is designed for **local execution only**. The web interface binds to `127.0.0.1`, the scanner avoids writes to scanned devices, and recovery output is written only to explicitly selected destinations.

The interface opens in **Portuguese (Brazil)** by default, with translations in **English**, **Portuguese (Portugal)**, and **Spanish**. It follows your system’s light or dark theme initially. Use the theme button to save a different preference.

![RevivaX 1.4.0 recovery workspace and format catalog in English](docs/assets/revivax-en.png)

## ✨ Features

- 🔎 **Quick Scan and Deep Scan** for signature-based discovery and structural format validation.
- 🧩 **Declarative signature catalog** in `core/signatures/builtin.json` with offsets, optional footers, size bounds, and format-specific validation.
- 💽 **Raw device access on Windows** for low-level disk inspection when running with administrator privileges.
- 📁 **Folder and disk image input** for scanning accessible files or an existing raw image.
- 🗂️ **Filesystem metadata** from NTFS for supported Windows folders, and from NTFS, FAT32, and exFAT for supported volumes and volume images.
- 🧾 **Raw imaging** with resumable checkpoints and a manifest containing the SHA-256 digest and unreadable-block details.
- 🧠 **SMART health monitoring** with `smartctl` integration and PowerShell fallback.
- ♻️ **Selective recovery** of discovered files to a separate output directory.
- 📊 **Local dashboard** with scan progress, results, logs, and system status.
- 🌐 **Multilingual interface** with Portuguese (Brazil) as default plus English, Portuguese (Portugal), and Spanish.
- 🔒 **Read-only scanning policy** for the source device.
- 📦 **PyInstaller build** for generating the Windows executable.
- 🧰 **Inno Setup installer script** for packaging the distribution folder into a Windows installer.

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
- opens the Windows desktop window automatically. Use `--no-webview` to open it in the browser or `--no-browser` to run only the local server.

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

- Windows 10 or Windows 11 (64-bit for the installer)
- [Microsoft Edge WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/) for the desktop window
- Python 3.10 or newer when running from source
- Administrator privileges for physical/raw disk access
- Internet access on first run if dependencies or `smartctl` need to be fetched

Optional:

- `smartmontools` installed globally, although RevivaX can also use a local `tools/smartctl.exe` and has a Windows PowerShell fallback for SMART summaries
- Inno Setup 6, only if you want to generate the Windows installer

## ▶️ Quick Start

Download `RevivaX-Setup.exe` from the [RevivaX 1.4.0 release](https://github.com/informigados/revivax/releases/tag/v1.4.0), or run `build-installer.bat` to build the installer locally. Close RevivaX before running the installer to upgrade. The installer offers a desktop shortcut selected by default. RevivaX opens maximized from the desktop or Start menu. Use the title bar to minimize, restore, maximize, or close the window.

Open **Recovery**, select a drive or enter the full path to a folder or raw disk image, and start a scan. Select the results you want and choose a **Recovery destination** before extracting them.

Use a different physical drive for disk images and recovered files when working from a physical source. Recovery depends on how much data remains readable. Overwrites, SSD TRIM, encryption, and fragmentation can reduce the chance of success. Filesystem metadata parsing for NTFS, FAT32, and exFAT requires the image to start at the volume boot sector.

### Recovery coverage

In **Recovery → Browse the format catalog**, search by extension or format name. The catalog is grouped by use and shows the detection method for each entry.

| Detection method | How recovery works | Examples |
| --- | --- | --- |
| By signature | Identifies a binary signature or a known container subtype in the data. The quality of carving depends on the structural checks available for that format. | PDF, PNG, JPEG, WAV, ZIP, DOCX, TAR, ISO, CAB, OLE2 |
| By metadata | Uses a known name from an accessible folder or a readable filesystem record. Deep metadata recovery supports NTFS, FAT32, and exFAT. | Python, TypeScript, shell scripts, CSV, JSON, SVG, DWG, DMG, EXE, DLL, MSI |

Conventional development names such as `Dockerfile`, `Makefile`, `.gitignore`, and `.env` are preserved in unique recovery subfolders. A macOS `.app` bundle is a directory. Files within the bundle can be recovered individually when readable.

- Deep scans can rebuild resident files and fragmented files from readable NTFS records. With **All types** selected, supported filesystem metadata can also yield files without a binary signature, including text and JSON.
- Raw carving validates container boundaries for WAV, AVI, WebP, USTAR, and ISO 9660. MP4 and MOV detection uses the start of the `ftyp` box.
- ZIP carving checks the central directory, the end record, and the archive comment, then detects common ZIP-based formats by their entries. It supports ordinary single-volume ZIP archives up to 128 MiB in raw scans. ZIP64 and split ZIP archives fall outside that validation.
- OLE2 carving uses root storage streams to identify DOC, XLS, PPT, and Outlook MSG. Other or ambiguous compound files are labelled `.ole`. The raw OLE2 scan window is up to 128 MiB.
- In **Deep Scan**, choose **All types** and enable **Look for fragments in free space** on an NTFS or FAT32 volume image. RevivaX reads clusters marked free and skips clusters covered by existing metadata results. The inspection stops at 256 MiB of free data read, the first 8 GiB of the data area, or 4,096 fragments, whichever comes first. Fragments are exported byte-for-byte as `.bin`. A text-like label describes the sampled bytes and does not establish a file boundary.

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

RevivaX opens in a desktop window when WebView2 is available. To use a browser, run `python main.py --no-webview` or open the local address shown in the terminal:

```text
http://127.0.0.1:5000
```

If port `5000` is already in use, RevivaX automatically selects the next available local port.

## 🧪 Validation

The current project includes smoke coverage for the most important flows:

```bash
pip install -r requirements-dev.txt
python -m pytest -q
```

Covered scenarios include:

- raw image file scanning,
- NTFS, FAT32, and exFAT metadata using synthetic fixtures,
- raw imaging and format validation,
- API-based scan flow,
- recovery flow,
- export flow.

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

### 1.4.0

- Moved built-in signatures to JSON and corrected carving offsets for formats with displaced signatures.
- Added structure-based size detection for AVI, WebP, USTAR, and ISO 9660, and corrected WAV and MOV boundaries.
- Classified DOCX, XLSX, PPTX, OpenDocument, EPUB, APK, and JAR using ZIP directory entries.
- Enabled NTFS metadata recovery from volume images, included uncatalogued formats when filesystem metadata is usable, and rejected incomplete NTFS data runs.
- Added OLE2 subtype detection and opt-in inspection of unclaimed free space in NTFS and FAT32 volume images.
- Organized the catalog into 11 categories, including development, design, disk images, and system files. Added name-based recovery for common formats and CAB signature detection.

### 1.3.0

- Redesigned all five screens with a desktop sidebar, a compact menu on smaller screens, and a footer that stays at the bottom of short pages.
- Added light and dark themes with system preference detection and a saved manual choice.
- Improved the scan setup, progress, result selection, SMART diagnostics, and system logs.
- Fixed deletion of open recovery logs on Windows and refreshed the English overview screenshot.

### 1.2.0

- Added the RevivaX wordmark for light and dark backgrounds and a matching Windows icon and favicon.
- The Windows installer selects the desktop shortcut by default and launches a native window with standard window controls.
- Updated the four interface languages, including navigation labels and scan errors.
- Refreshed the English screenshot with sample drive data.

### 1.1.1

- Validate scan sources and output paths against local Windows volumes and check the resolved location before writing.
- Keep recovered files within the selected destination, including when output subdirectories redirect elsewhere.
- Accept eligible Windows drive letters as sources for disk imaging.

### 1.1.0

- Added raw imaging with resumable checkpoints, SHA-256, and unreadable-block recording.
- Expanded filesystem-aware scanning and structured validation of recovered files.
- Fixed result selection after sorting, scan cancellation, and the packaged Windows folder picker.
- Added an explicit recovery destination and per-file recovery errors.

### 2026-03-20 (1.0.0)

- Initial release.

## 🤝 Contributing

Contributions are welcome. Before opening a pull request, read [CONTRIBUTING.md](CONTRIBUTING.md) for the expected workflow, testing guidance, and project-specific constraints around read-only recovery behavior.

## 👥 Authors

- [Alex Brito](https://github.com/alexbritodev)
- [INformigados](https://informigados.com.br/)

## 📄 License

This project is licensed under the [MIT License](LICENSE).
