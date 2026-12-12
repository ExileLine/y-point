# Security Policy

## Supported Versions

Security fixes are applied to the latest commit on the `main` branch and the most recent tagged release.

## Reporting a Vulnerability

If you discover a security vulnerability in **Y-Point** (such as authentication bypass, sandbox escape, credential leakage, SSRF, or path traversal):

1. **Please do not open a public GitHub Issue** with exploit details.
2. Instead, use **GitHub Private Vulnerability Reporting** (under the repository's **Security → Advisories** tab) or contact the maintainer privately via GitHub profile email.
3. Include a clear description, reproduction steps, affected component/version, and any suggested mitigation.

We will acknowledge your report promptly and coordinate a fix and disclosure timeline with you.

## Deployment Security Checklist

Before exposing Y-Point beyond localhost:

- Generate strong random values for `SECRET_KEY` and `CREDENTIAL_ENCRYPTION_KEY` (never use placeholders from `.env.docker.example`).
- Change the default admin password and set `DEV_SEED_ENABLED=False`.
- Keep `DEBUG=False` and `DOCS_ENABLE=False` in production.
- Set `AUTH_COOKIE_SECURE=True` behind HTTPS and restrict `ALLOW_ORIGINS` to your actual domain(s).
- Use `SCRIPT_SANDBOX_MODE=opensandbox` with a strict `SANDBOX_ALLOWED_IMAGES` allowlist when executing custom Python/Bash tools or untrusted Skill scripts.
