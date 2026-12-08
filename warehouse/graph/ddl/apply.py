import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adapter import Adapter, GRAPH

a = Adapter()
a.connect()
try:
    for stmt in (GRAPH / 'ddl/schema.cypher').read_text(encoding='utf-8').split(';'):
        if stmt.strip():
            print(stmt.strip(), flush=True)
            a.session.run(stmt).consume()
    print(a.session.run("SHOW INDEXES YIELD state RETURN state,count(*) AS n").data())
finally:
    a.close()
