import subprocess, sys
from pathlib import Path
SCRIPT = Path(__file__).parent.parent / "scripts" / "quark_remote_upload.py"
def test_help():
    out = subprocess.run([sys.executable, str(SCRIPT), "--help"], capture_output=True, text=True)
    assert out.returncode == 0 and "fetch" in out.stdout
def test_no_login(tmp_path):
    out = subprocess.run([sys.executable, str(SCRIPT), "--state-dir", str(tmp_path), "list"], capture_output=True, text=True)
    assert out.returncode == 2
