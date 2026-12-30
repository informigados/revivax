# Security Policy

## 🔐 Supported Scope

RevivaX is a **local-only application** for read-only scanning, recovery analysis, and selective file carving on Windows, Linux, and macOS.

Security-sensitive areas include:

- raw disk access,
- local web API routes,
- recovery output path handling,
- SMART command execution,
- packaged executable behavior,
- any code path that could cause writes to the scanned source device.

## ✅ Supported Versions

Security fixes target the latest stable release and the `main` branch. Download updates from [GitHub Releases](https://github.com/informigados/revivax/releases).

## 📣 Reporting a Vulnerability

If you believe you found a security issue:

1. Do **not** publish exploit details in a public issue.
2. Use [GitHub private vulnerability reporting](https://github.com/informigados/revivax/security/advisories/new) when available.
3. If private reporting is unavailable, use a private contact method listed by the maintainers and include:
   - a clear description of the issue,
   - affected files or routes,
   - reproduction steps,
   - impact assessment,
   - suggested mitigation if available.

Maintainers:

- [INformigados](https://github.com/informigados)
- [Alex Brito](https://github.com/alexbritodev)

## 🧭 What to Include

Please include as much of the following as possible:

- affected version or commit,
- operating system version and CPU architecture,
- whether the issue occurs when running from source or from a release package,
- whether administrator privileges are required,
- exact request payload or local input used,
- redacted logs or screenshots if relevant,
- whether the issue impacts confidentiality, integrity, or availability.

## 🚫 Please Avoid Public Disclosure For

- path traversal or arbitrary write issues,
- unsafe recovery destination handling,
- localhost exposure or network binding regressions,
- command injection,
- raw device write risks,
- packaged executable privilege escalation concerns.

## 🛡️ Current Security Design

RevivaX assumes the account and machine running it are trusted. On Windows, the dashboard can perform administrative operations when started with elevated privileges.

- The web server binds to `127.0.0.1` and accepts loopback hostnames.
- Scan and imaging operations open sources for reading. Linux and macOS disk adapters verify device nodes and reject write destinations whose physical backing overlaps the source or cannot be established.
- Recovery and imaging check resolved destinations for protected directories and detectable overlap with the source.
- Recovered files are confined to the selected output folder, including its format subdirectories.
- The SMART API validates device identifiers.
- Release builds provision smartctl from a pinned, digest-checked upstream release. The installed app locates the bundled or system utility without fetching or running installers at startup.
- File previews read bounded amounts from the selected source. Text and archive entries are displayed as text, and image thumbnails are re-encoded for display.
- Reopened local sessions check the saved source identity before enabling recovery. Imported sessions are stored separately for review and cannot supply paths or offsets used for extraction.
- Logs, manifests, reports, and session exports can contain local paths or filenames. Redact those details before sharing.

## ⚠️ Out of Scope

The following are generally out of scope unless they clearly lead to a real security impact:

- cosmetic UI bugs,
- missing hardening for unsupported operating systems,
- local crashes without privilege or data boundary impact,
- issues that require manually modifying the source code before execution.
