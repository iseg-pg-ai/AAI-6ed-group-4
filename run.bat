@echo off
set PYTHONUTF8=1
if not defined PYTHONPYCACHEPREFIX set PYTHONPYCACHEPREFIX=.cache\pycache
if not defined HYPOTHESIS_STORAGE_DIRECTORY set HYPOTHESIS_STORAGE_DIRECTORY=.cache\hypothesis
uv run poe %*
