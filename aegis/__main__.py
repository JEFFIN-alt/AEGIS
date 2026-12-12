"""Run the fully offline demo without FastAPI or a model."""
import json
from pathlib import Path
from .funding import run_offline_demo

if __name__ == '__main__':
    root = Path(__file__).resolve().parents[1]
    result = run_offline_demo(root / 'workspace', root / 'fixtures' / 'synthetic_funders.json')
    print(json.dumps(result, indent=2, ensure_ascii=False))
