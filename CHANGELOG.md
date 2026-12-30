# Changelog

## 2.2.0

Download the Windows x64 installer, Linux or macOS archives for x64 and ARM64, and `SHA256SUMS.txt` from the [RevivaX 2.2.0 release](https://github.com/informigados/revivax/releases/tag/v2.2.0).

- Expanded all eight Help topics with FAQs about choosing a source, interpreting active and deleted files, previewing and recovering results, managing sessions, reading SMART data, and sharing logs.
- Linked scan results directly to the Help topic that explains file states and recovery options.
- Updated the developer credits for INformigados and Alex Brito in all four interface languages.

## 2.1.0

Download the Windows x64 installer, Linux or macOS archives for x64 and ARM64, and `SHA256SUMS.txt` from the [RevivaX 2.1.0 release](https://github.com/informigados/revivax/releases/tag/v2.1.0).

- Added a dedicated Sessions workspace for opening, importing, exporting, and deleting scan history. Imported sessions are saved locally for review.
- Added per-file state labels and quick access to active, deleted, unknown, and raw-fragment results.
- Grouped exports, filters, selection, and recovery actions into responsive toolbars with labelled icons.

## 2.0.0

Download the Windows x64 installer or a Linux/macOS archive for x64 or ARM64 from the [RevivaX 2.0.0 release](https://github.com/informigados/revivax/releases/tag/v2.0.0). The release includes `SHA256SUMS.txt` for all five packages. The [package validation](https://github.com/informigados/revivax/actions/runs/52806029407) passed across the build and compatibility matrix.

- Added read-only physical-disk scanning and imaging on Linux and macOS, with checks that recovery destinations use separate physical disks.
- Added deep scans of GPT and MBR disk images, including MBR logical partitions and filesystem-relative recovery offsets.
- Made image-first scanning the default for physical disks. Imaging can pause, resume, or stop at a verified checkpoint.
- Expanded the catalog to 532 distinct patterns across raw signature carving and PRONOM header identification.
- Added exFAT nested-directory recovery, allocation-aware fragment searches, and zero filling for uninitialized file data.
- Added FAT32 mirror fallback with conservative allocation checks when FAT copies disagree, and zero filling for uninitialized NTFS file regions.
- Added PNG reconstruction across two gaps, including an independently validated ZIP in a gap, and exportable JSON scan and recovery evidence.
- Added macOS application bundles and native disk smoke tests for Linux and macOS release builds.
- Bundled smartctl 7.5, its drive database, licence, and corresponding source in release packages on all three platforms. SMART detects a packaged or system copy without downloading an installer at startup.
- Added multilingual Help, contextual links, and expandable confidence explanations in recovery results.
- Added pagination across local log files and adjustable page sizes for recovery results. Linked SMART and Help to the smartmontools project.
- Synchronized pause indicators, preserved recoverable results after stopping a scan, and added report location and copy actions to log entries.
- Added read-only previews for images, text, and ZIP contents, available after completed or stopped scans. Preview can browse the filtered results and recover one file or add it to the selection.
- Added search by name, extension, and original path, combined result filters, and selection counts across filtered views.
- Added local scan history and portable evidence sessions. Reopening a local folder or image session verifies the source before allowing reads and recovery. Portable imports can be reviewed independently of the original media.
- Added a reproducible recovery benchmark and compatibility tests for release packages on newer Linux and macOS CI images.
- Added initial ext4 recovery from surviving directory records and extent-based inodes, including files with sparse regions.
- Added restoration of a missing PDF end marker when a supported cross-reference stream and its object offsets validate.

## 1.5.0

Download the Windows installer or the Linux and macOS archives from the [GitHub release](https://github.com/informigados/revivax/releases/tag/v1.5.0). Linux and macOS packages are available for x64 and ARM64. Extract the archive and run `./RevivaX/RevivaX` to open the local dashboard in your browser. The macOS archives are ad hoc signed and are not notarized. Published assets are listed in `SHA256SUMS.txt`.

- Added optional repair after recovery for ZIP and OpenXML archives with complete local entries, including ZIP32 Deflate data descriptors. Simple PDFs can have a classic index rebuilt or a missing end marker restored. JPEG repair removes trailing bytes after a validated end marker. Repair creates a separate copy and a JSON report beside the recovered file.
- Added a diagnostic report for MP4 and MOV files with media data and a missing index.
- Added initial reconstruction across a sector-aligned zero-filled gap in PNG, JPEG, PDF, ZIP, and MP4/MOV. Deep scans report the chosen reconstruction and can save alternative hypotheses on request. On supported volume images, free-space inspection considers confirmed free, unclaimed clusters.
- Deep raw scans retain partial ZIP containers with a measurable local entry sequence so they can be selected for recovery and repair.
- Added browser-based workflows for folders, mounted volumes and disk images on Linux and macOS, with native build and recovery smoke tests in the CI matrix.

## 1.4.0

- Moved built-in signatures to JSON and corrected carving offsets for formats with displaced signatures.
- Added structure-based size detection for AVI, WebP, USTAR, and ISO 9660, and corrected WAV and MOV boundaries.
- Classified DOCX, XLSX, PPTX, OpenDocument, EPUB, APK, and JAR using ZIP directory entries.
- Enabled NTFS metadata recovery from volume images, included uncatalogued formats when filesystem metadata is usable, and rejected incomplete NTFS data runs.
- Added OLE2 subtype detection and opt-in inspection of unclaimed free space in NTFS and FAT32 volume images.
- Organized the catalog into 11 categories, including development, design, disk images, and system files. Added name-based recovery for common formats and CAB signature detection.

## 1.3.0

- Redesigned all five screens with a desktop sidebar, a compact menu on smaller screens, and a footer that stays at the bottom of short pages.
- Added light and dark themes with system preference detection and a saved manual choice.
- Improved the scan setup, progress, result selection, SMART diagnostics, and system logs.
- Fixed deletion of open recovery logs on Windows and refreshed the English overview screenshot.

## 1.2.0

- Added the RevivaX wordmark for light and dark backgrounds and a matching Windows icon and favicon.
- The Windows installer selects the desktop shortcut by default and launches a native window with standard window controls.
- Updated the four interface languages, including navigation labels and scan errors.
- Refreshed the English screenshot with sample drive data.

## 1.1.1

- Validate scan sources and output paths against local Windows volumes and check the resolved location before writing.
- Keep recovered files within the selected destination, including when output subdirectories redirect elsewhere.
- Accept eligible Windows drive letters as sources for disk imaging.

## 1.1.0

- Added raw imaging with resumable checkpoints, SHA-256, and unreadable-block recording.
- Expanded filesystem-aware scanning and structured validation of recovered files.
- Fixed result selection after sorting, scan cancellation, and the packaged Windows folder picker.
- Added an explicit recovery destination and per-file recovery errors.

## 2026-03-20 (1.0.0)

- Initial release.
