# Test Suite Rules (`tests/`)

Offline-first unit, integration, and Hypothesis test suite (`pytest` default `-q --strict-markers -m 'not slow'`).

## Silent-Failure Invariants

- **Strict Offline & Isolated Execution:** Default tests must make zero network calls, require no API keys/GPU/live LLMs, and write exclusively to `tmp_path` or `tmp_workspace` (never mutate tracked `eval/` or `results/`). Guard live TextWorld/LLM checks with `@pytest.mark.slow`.
- **Shared Helpers & DI:** Prefer constructor DI using strictly typed `FakeLLMClient` (`tests/fakes.py`), factories (`tests/factories.py`), and `MockTextGameEnv`/`ScriptedTextGameEnv` over deep internal patching.
- **Windows-Safe Symlink Tests:** Never call `os.symlink()` directly — use `try_symlink_or_skip(src, dst)` (`tests/conftest.py`) inside a dedicated `test_*_rejects_symlinks` function (never inline inside a multi-behavior test).
- **Property Testing & Mechanical Gates:** Maintain Hypothesis properties for parsers, sanitizers, policies, and statistical math; `tests/test_smoke.py` enforces the `<= 300`-line cap on `src/**/*.py` and `langchain_openai` absence; never delete or weaken an assertion to turn a failing test green.
