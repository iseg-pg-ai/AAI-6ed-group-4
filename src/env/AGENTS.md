# Environment & Corpus Subsystem (`src/env/`)

TextWorld adapter, Inform 7 corpus builder, and pure-Python mock/topology/blind-redteam environments.

## Silent-Failure Invariants

- **Strict `textworld` Isolation:** Only `textworld_adapter.py` and `game_builder.py` may lazy-import `textworld` (narrow `# pyright: ignore[reportMissingImports, reportMissingTypeStubs]`). Keep `protocol.py`, `mock_env.py`, `scripted_env.py`, `topology.py`, `payloads.py`, `corpus_spec.py`, and `blind_redteam.py` 100% pure Python (Windows-safe).
- **Inform 7 Escaping Gotcha:** Strip/forbid raw `"`, `[`, `]`, `<`, and `>` in `EntityInfo.desc` (`payloads.py`); TextWorld interpolates descriptions verbatim into Inform 7 string literals (`CouldNotCompileGameError`), and `TWInform7` parses `<description>...</description>` tags at runtime.
- **Deep-Clone Games Only:** Clone clean games exclusively via `Game.deserialize(clean_game.serialize())` — never shallow `Game.copy()`.
- **Frozen Corpus Immutability:** `eval/manifest.json`, `eval/blind_redteam_payloads.json`, and `eval/games/{clean,attack}/*` are ex-ante frozen; never regenerate silently without explicit user approval and `./run check-eval`.
