from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_layout():
    for name in ["docs", "data", "warehouse", "bench", "ui", "governance", "scripts"]:
        assert (ROOT / name).is_dir()
