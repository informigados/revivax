# Contributing to RevivaX

## 🤝 Overview

Thank you for contributing to RevivaX.

RevivaX is a local-first recovery system for Windows, Linux, and macOS. Changes should preserve these core assumptions:

- source scanning must remain read-only,
- the dashboard must stay local-only by default,
- recovery writes must go to explicit output targets,
- direct raw-drive access must use the read-only adapter for the host operating system,
- folder, mounted-volume, and disk-image workflows should remain usable on Linux and macOS.

## 🧱 Development Setup

Use Python 3.10 or newer.

```bash
python -m venv venv
```

Activate the environment with `venv\Scripts\activate` on Windows or `source venv/bin/activate` on Linux and macOS. Then run:

```sh
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

To run the app manually:

```bash
python main.py
```

Use `python main.py --debug` to enable verbose application logs. The app continues to run on the local Waitress server.

To run the Windows launcher:

```bat
RevivaX.bat
```

## 📌 Before You Start

Please check whether your change affects:

- raw disk access,
- scan accuracy,
- recovery output safety,
- SMART data collection,
- Windows startup flow,
- local API behavior,
- packaging with PyInstaller.

If it does, keep the change narrow and validate it carefully.

## ✅ What We Welcome

- bug fixes,
- scan/recovery accuracy improvements,
- safer path validation,
- performance improvements with unchanged recovery semantics,
- test coverage,
- documentation improvements,
- frontend UX improvements that preserve the existing product direction.

## 🚫 What to Avoid

- changing the default binding away from localhost,
- introducing writes to scanned source devices,
- weakening path validation,
- bundling unrelated refactors with bug fixes,
- adding heavy infrastructure that does not match the current local-first design.

## 🧪 Testing Expectations

At minimum, run:

```bash
python -m pytest -q
python -m compileall core web tests main.py
```

If your change touches launch/startup behavior, also verify:

- `RevivaX.bat` still launches correctly,
- dependencies are still detected properly,
- the app still starts on the first available local port,
- the dashboard loads without JavaScript errors.

Use synthetic sample files or disk images for recovery tests. For UI changes, check English and the default Brazilian Portuguese on desktop and narrow screens. For packaging changes, smoke-test the generated executable and the native folder picker.

For path changes, test local drives, resolved destinations, protected directories, and output paths outside the selected recovery folder. Check the CodeQL results for the release commit.

## Release builds

The [build workflow](.github/workflows/release.yml) tests and packages Windows x64, Linux x64 and ARM64, and macOS x64 and ARM64. Linux and macOS jobs also test raw reads using disposable read-only disk fixtures and smoke-test the extracted packages through the local API.

Run `python scripts/prepare_smartctl.py` before invoking PyInstaller directly. The preparation script verifies pinned upstream SHA-256 values, extracts the utility from the Windows package, or builds it natively on Linux and macOS. It stages the licence and corresponding source alongside the executable. RevivaX invokes smartctl as a separate program.

Before pushing a release tag, make sure it matches the version in `core/__init__.py`, `installer.iss`, and `CHANGELOG.md`. The tag workflow publishes all five packages and their SHA-256 checksums after the platform builds succeed.

## 📝 Pull Request Guidance

When opening a PR:

1. Keep the scope focused.
2. Explain the problem being solved.
3. Describe the user-visible effect.
4. List validation steps you ran.
5. Mention any limitations or follow-up work.

Good PRs usually include:

- a clear title,
- a concise summary,
- test evidence,
- screenshots for UI changes when relevant.

Review the staged changes for private data before opening a pull request. Keep local configuration, logs, recovered files, disk images, and internal notes outside the commit.

## 🔒 Security-Sensitive Changes

If your contribution affects security-sensitive code, read [SECURITY.md](SECURITY.md) first.

Examples:

- file path validation,
- SMART command execution,
- raw drive access,
- recovery destination logic,
- local server binding behavior.

## 🧹 Style Notes

- Prefer small, explicit changes.
- Keep behavior predictable.
- Save documentation and translations as UTF-8.
- Match existing code style unless there is a strong reason to improve it.
- Add tests when fixing regressions.

## Recovery benchmark

From the project root, run `python -m scripts.benchmark_recovery path/to/new-run`. The command generates five small synthetic disk images, scans them and writes `manifest.json` and `benchmark.json`. It measures byte-identical outputs, other outputs, duplicate matches, matching names, elapsed time and sampled process memory. The overwritten case has no expected full match. A nonmatching output can be a partial extraction and is recorded separately from exact matches.

For manual comparison, generate inputs with `--fixtures-only`, extract each image with the same declared policy, and keep the results in subdirectories named after each fixture. Run the benchmark again with a new output directory and `--compare path/to/extractions --tool "Product version, edition, scan mode"`. Maintain separate time and memory measurements for tools run independently. Use synthetic images for shared reports.

## Package testing

The [release workflow](.github/workflows/release.yml) builds packages on native GitHub-hosted Windows, Linux, and macOS runners. It tests the Windows installer, scanning and recovery from disposable Linux and macOS disks, and archive compatibility on additional OS images. For physical-machine feedback, include the package or commit, OS version, CPU architecture, device type and connection, and the steps used. Use synthetic data in attachments and redact local paths from logs or session files.

## 📄 License

By contributing, you agree that your contributions will be licensed under the repository's [MIT License](LICENSE).
