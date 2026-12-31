# -*- coding: utf-8 -*-
"""Retired paid providers are no longer reachable; full two-model contract lives in selftest_two_models."""
import json, os, pathlib, subprocess, sys, tempfile
root = pathlib.Path(__file__).resolve().parent.parent
# The main check imports only the isolated mock fixture and never uses real credentials.
r = subprocess.run([sys.executable, '-B', '-X', 'utf8', str(root / 'tests' / 'selftest_two_models.py')], capture_output=True, text=True, encoding='utf-8', env=dict(os.environ, ASS_TEST_MODE='1'))
print(r.stdout.strip())
if r.returncode:
    print(r.stderr[-1000:], file=sys.stderr)
sys.exit(r.returncode)
