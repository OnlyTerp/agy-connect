# Contributing

```bash
git clone https://github.com/OnlyTerp/agy-connect && cd agy-connect
python -m unittest discover -s tests
```

- Standard library only. No runtime dependencies.
- The tests run against `tests/fake_ls.py`, a stand-in language server, so they need no Antigravity install. If you change how agy-connect talks to the app, teach the fake the same behaviour and add a test.
- Anything that touches the CSRF token needs a test showing it cannot reach output (see `SecretTests`).
- Antigravity's local interface is internal and changes between versions. When you fix a break, say which app version you tested (`agy-connect doctor` prints it).

The most useful contribution right now is a `doctor` report from macOS or Linux.
