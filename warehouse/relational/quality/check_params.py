"""Compare non-default PostgreSQL sample queries with the shared SQLite reference."""
import sqlite3
from contextlib import closing

from bench.catalog import resolve_params
from scripts.config import get_path
from warehouse.relational.adapter import Adapter, REPO_ROOT

CASES = [
    ("B06", {"person_name": "ALFRED HITCHCOCK"}),
    ("B06", {"person_id": "nm0000033", "person_name": None}),
    ("B06", {"person_name": "Charles King"}),
    ("B07", {"person_name": "charles king", "strict": False}),
    ("B07", {"person_id": "nm0454559", "person_name": "ignored"}),
    ("B07", {"person_id": ""}),
    ("B07", {"person_name": None}),
    ("B08", {"genre_id": "", "strict": False}),
    ("B08", {"genre_id": "G_DRAMA"}),
    ("B09", {"genre_id": "G_DRAMA", "strict": False}),
    ("B09", {"genre_id": ""}),
    ("B11", {"min_reviews": 50, "top_n": 10}),
    ("B12", {"year_from": 2010, "year_to": 2024}),
    ("B14", {"keyword": "missing-title-7fff0"}),
]


def main():
    source = get_path("SAMPLE_DB", REPO_ROOT / "data/sample.sqlite")
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as db, closing(Adapter()) as pg:
        db.row_factory = sqlite3.Row
        pg.connect()
        for query, overrides in CASES:
            entry = pg.entries[query]
            sql = (REPO_ROOT / "bench/catalog" / entry["reference"]).read_text(encoding="utf-8")
            expected = [dict(row) for row in db.execute(sql, resolve_params(entry, overrides))]
            if pg.execute(query, overrides) != expected:
                raise ValueError(f"{query} differs from SQLite for {overrides}")
    print(f"{len(CASES)} parameter cases passed")


if __name__ == "__main__":
    main()
