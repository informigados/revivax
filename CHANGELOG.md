# Changelog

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
