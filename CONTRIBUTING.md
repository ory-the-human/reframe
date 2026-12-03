# Contributing

Thanks for helping. Bug reports, fixes and new sources or frame types are welcome.

- To run reframe from source, run the tests, or add a source or frame type, see
  [docs/development.md](docs/development.md). Tests:

  ```sh
  PYTHONPATH=src .venv/bin/python -m unittest discover -s tests
  ```
- For a larger change, open an issue first so we can agree on the approach.
- Keep pull requests small, with tests for what they change.
- Don't commit anything from your own setup: addresses, serials, share links,
  tokens or the `data/` folder.
- To report a security problem, see [SECURITY.md](SECURITY.md) instead of
  opening an issue.

By contributing, you agree that your contribution is licensed under the
[MIT license](LICENSE).
