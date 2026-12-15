"""Read-only routing audit report. Costs use configured rates, not invoices."""
import argparse
import json
import sqlite3
from pathlib import Path


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('run_id'); p.add_argument('--db',default='WorkDatabase/agenthub.sqlite3'); args=p.parse_args()
    db=sqlite3.connect(Path(args.db).resolve().as_uri()+'?mode=ro',uri=True)
    db.row_factory=sqlite3.Row
    try:
        rows=[dict(r) for r in db.execute('SELECT * FROM cost_decisions WHERE run_id=? ORDER BY rowid',(args.run_id,))]
        events=[{'kind':r['kind'],'payload':json.loads(r['payload'])} for r in db.execute("SELECT kind,payload FROM events WHERE run_id=? AND kind IN ('agent_routed','model_routed','model_usage') ORDER BY seq",(args.run_id,))]
        if not rows: raise SystemExit('No routing decisions for this run')
        print(json.dumps({'decisions':rows,'events':events,'known_cost_usd':sum(r['actual'] or 0 for r in rows)/1_000_000,'estimated_unsettled_usd':sum(r['estimate'] for r in rows if r['actual'] is None)/1_000_000,'complete_usage':all(r['actual'] is not None for r in rows)},indent=2,ensure_ascii=False))
    finally: db.close()

if __name__=='__main__': main()
