# Contributing to paseo-devin-bridge

Thanks for your interest in contributing! This project is a community-maintained ACP bridge between [Paseo](https://github.com/getpaseo/paseo) and the [Devin CLI](https://devin.ai).

## Getting started

1. Fork the repo and clone your fork.
2. Create a branch: `git checkout -b fix/my-fix` or `git checkout -b feature/my-feature`.
3. Make your changes in `src/` or `tests/`.
4. Test locally:
   ```bash
   python3 -m py_compile src/devin_paseo_supervisor.py src/devin_recover_history.py
   python3 tests/test_bridge.py
   ```
5. Commit with a clear message describing what changed and why.
6. Push and open a Pull Request.

## Pull request checklist

- [ ] `python3 -m py_compile` passes for all changed files
- [ ] `python3 tests/test_bridge.py` passes
- [ ] No hardcoded paths, credentials, or machine-specific identifiers
- [ ] Tests added or updated for any behavior changes
- [ ] Code follows existing style conventions (plain Python 3, stdlib only)

## Style guidelines

- **Python 3.9+**, stdlib only — no third-party dependencies.
- Keep the single-file supervisor architecture. Don't split into packages unless there's a compelling reason.
- Every configurable path must use an env var override with a `Path.home()` default.
- Log messages use `UPPER_SNAKE_CASE` tags (e.g. `NATIVE_PROMPT_OK`, `POOL_HEALTH`) for grep-ability.
- Test changes against the fake-native harness in `tests/test_bridge.py` before requesting review.

## Reporting bugs

Open a [bug report issue](https://github.com/thatdaveguy1/paseo-devin-bridge/issues/new?template=bug_report.md). Include:
- What you expected
- What actually happened
- Supervisor log output (with sensitive paths redacted)
- Your Paseo and Devin CLI versions

## Security vulnerabilities

See [SECURITY.md](.github/SECURITY.md). Do not open a public issue for security vulnerabilities.

## Code of conduct

Be respectful and constructive. Harassment or abusive behavior will not be tolerated.
