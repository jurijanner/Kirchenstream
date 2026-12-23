import sys
from pathlib import Path

# Paket und Test-Hilfen importierbar machen, ohne Installation.
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
