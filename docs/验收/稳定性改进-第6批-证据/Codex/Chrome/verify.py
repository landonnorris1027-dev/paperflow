from pathlib import Path
import sqlite3,json,hashlib,sys,pymupdf
q=Path(__file__).parent
for w in sorted(q.glob('* demo *'))+sorted(q.glob('* git *')):
 db=sqlite3.connect((w/'.paperflow/state.sqlite').as_uri()+'?mode=ro',uri=True)
 db.row_factory=sqlite3.Row
 assert db.execute('pragma integrity_check').fetchone()[0]=='ok'
 pages={}
 for r in db.execute('select * from ref_pages'):
  f=next(w.rglob(r['cite_key']+'.pdf'))
  assert hashlib.sha256(f.read_bytes()).hexdigest()==r['pdf_sha256']
  with pymupdf.open(f) as pdf:
   raw=pdf[r['page_num']-1].get_text()
   assert raw.split()==r['raw_text'].split()
  pages[r['cite_key'],r['page_num'],r['pdf_sha256']]=r['raw_text']
 assert len(pages)==4
 table=json.loads(db.execute('select manifest_json from metrics_manifest_state').fetchone()[0])['tables'][0]
 rows={r['row_id']:r['values'] for r in table['rows']}
 annotations=list(db.execute('select * from audit_annotations'))
 assert sorted((r["kind"],r["status"]) for r in annotations)==[("citation","verified")]*2+[("metric","mismatch"),("metric","verified"),("synthesis_risk","risk")]
 for r in annotations:
  if r['kind']=='citation':
   assert r['matched_pdf_excerpt'] in pages[r['cite_key'],r['physical_page'],r['pdf_sha256']]
  if r['kind']=='metric':
   m=json.loads(r['metric_ref_json'])
   assert m['table_value']==rows[m['row_id']][m['metric_key']]
   assert m['experiment']==rows[m['row_id']]['Method']
   col=next(c for c in table['columns'] if c['key']==m['metric_key'])
   assert col['unit']==m['table_unit']=='%' and col['stat_method']==m['table_stat_method']=='mean'
   assert (r['status']=='verified')==(m['claimed_value']==m['table_value'])
 counts=[db.execute('select count(*) from '+t).fetchone()[0] for t in ('worktree_tasks','agent_tasks')]
 if ' demo ' in w.name:assert counts==[0,0]
 else:assert counts[0]==1
 print(w.name,'4 pages matched',[(r['kind'],r['status']) for r in annotations],counts)
