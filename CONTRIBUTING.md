# Contributing

Issues and pull requests are welcome.

- Run the checks before a pull request, in a virtual environment (CI runs them on Python 3.11, 3.12
  and 3.13, and builds the wheel):
  `python -m pip install -e ".[dev]" && ruff check src tests examples && ruff format --check src tests examples && mypy && pytest`
- Give a fix a test that fails without it, and add a line to `CHANGELOG.md` under "Unreleased". Until a
  new module is in a tagged version, mark it "unreleased" where the README names it.
- Every wait needs a bound that covers the whole operation, not each receive; every number read from
  outside is checked (finite, in range) before it is compared.
- Keep the SDK an integration layer: contract types, reusable adapters and sinks, helpers and test
  kits. Code specific to one application belongs in that application; the engine's behaviour is
  not part of this repository.
- Keep the standard library as the only runtime dependency.
- A change that an adapter or sink within the contract would notice is a contract change: raise
  `CONTRACT_VERSION` and say what to change in `CHANGELOG.md`. Refusing a value that could never be
  right is not one, but list it there too.
- Never put a real token, key, chat id or host name in code, tests or examples.
