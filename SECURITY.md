# Security Policy

## 🔐 Supported Scope

RevivaX is a **local-only Windows application** for read-only scanning, recovery analysis, and selective file carving.

Security-sensitive areas include:

- raw disk access,
- local web API routes,
- recovery output path handling,
- SMART command execution,
- packaged executable behavior,
- any code path that could cause writes to the scanned source device.

## ✅ Supported Versions

Security fixes target the latest release, **1.1.1**, and the `main` branch. If you installed 1.1.0, upgrade to [1.1.1](https://github.com/informigados/revivax/releases/tag/v1.1.1) for the path validation fixes.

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
- [Alex Brito](https://github.com/AlexBritoDEV)

## 🧭 What to Include

Please include as much of the following as possible:

- affected version or commit,
- Windows version,
- whether the issue occurs in source mode or packaged `.exe` mode,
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

RevivaX assumes the Windows account and machine running it are trusted. The dashboard can perform administrative operations when started with elevated privileges.

- The web server binds to `127.0.0.1` and accepts loopback hostnames.
- Scan and imaging operations open source devices for reading.
- Recovery and imaging validate local Windows volumes and check resolved destinations for protected directories and detectable overlap with the source.
- Recovered files are confined to the selected output folder, including its format subdirectories.
- The SMART API validates device identifiers.
- Logs, manifests, and exported results can contain local paths or filenames. Redact those details before sharing.

## ⚠️ Out of Scope

The following are generally out of scope unless they clearly lead to a real security impact:

- cosmetic UI bugs,
- missing hardening for unsupported operating systems,
- local crashes without privilege or data boundary impact,
- issues that require manually modifying the source code before execution.
