Fixture PDFs and their `.expected.json` are generated together by `data/docgen/fixtures.py`, from the
same values, so they can't disagree. The seed writes them (`python -m data.seed --small`, also
`docker compose up`), or run `uv run python -m data.docgen.fixtures` on its own.

The output is the same bytes every run. To change a fixture, edit its values in `fixtures.py`, rerun,
and commit both the PDF and the JSON. Don't hand-edit either file.
