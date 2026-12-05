import os
import tempfile

# Env mock WAJIB diset sebelum modul dispatcher diimpor.
_tmp = tempfile.mkdtemp(prefix="rg-test-")
os.environ.setdefault("RG_RUNPOD_BACKEND", "mock")
os.environ.setdefault("RG_EXECUTOR", "mock")
os.environ["RG_DATA_DIR"] = _tmp
os.environ["RG_DB"] = os.path.join(_tmp, "queue.db")
os.environ["RG_COST_LOG"] = os.path.join(_tmp, "render-log.jsonl")
