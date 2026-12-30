import sys
from pathlib import Path

# Permite `import pos` aunque pytest se ejecute desde otra carpeta.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
