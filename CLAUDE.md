# CLAUDE.md

This project's agent instructions live in [AGENTS.md](AGENTS.md). Read and follow
them.

@AGENTS.md

Key reminders for this repo:

- No response cache: never store API answers on disk (see AGENTS.md).
- The BEA UserID is a secret that travels in the query string: never log it,
  print it or write it to a file.
- Keep BEA's notice ("This product uses the Bureau of Economic Analysis (BEA)
  Data API but is not endorsed or certified by BEA.") in the README, the docs
  and `bea version`.
- Run the full quality gate before committing (see AGENTS.md).
- Branch, open a PR, squash-merge when CI is green. Commit as the repository
  owner.
- Citation and data terms: keep `CITATION.cff`, the README citation and the README
  "Data and terms" section up to date; commit or ship nothing that BEA's terms forbid redistributing.
