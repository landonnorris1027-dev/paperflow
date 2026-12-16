import sys,time,hashlib,base64,tempfile
from pathlib import Path
sys.path.insert(0,str(Path('tests').resolve()))
import test_stability_four as t
from paperflow.metrics import classify_metric_unit
from paperflow.audit_async import _metric_units_match
def app(p):return t.TestClient(t.create_app(p,offline=True),base_url='http://127.0.0.1:8765')
with tempfile.TemporaryDirectory() as td:
 p=Path(td)
 t.init_workspace(p)
 (p/'prewrite').mkdir(exist_ok=True)
 (p/'prewrite/outline.yaml').write_text('version: 1\nslots: {}\n','utf8')
 with app(p) as c:
  r=c.post('/api/search',json={'query':'test'})
  print('outline only',r.status_code,r.json().get('error_code'))
  assert r.json()['error_code']=='ERR_SLOT_CONTEXT'
with tempfile.TemporaryDirectory() as td:
 p=Path(td)
 t._setup_pure_v2_workspace(p,'<!-- pf:sec=sec-res -->\n# Results\nAlpha Accuracy (mean) 为92%。\n')
 with app(p) as c:
  assert c.post('/api/search',json={'query':'test'}).json()['status_reason']=='no_references'
  t._import_two_refs(p)
  for force in [False,True]:
   if force:
    with t.closing(t.connect_database(t.database_path(p))) as db:
     db.execute("UPDATE system_meta SET value='old' WHERE key='chunk_config_version'")
     db.commit()
    print('before rebuild',c.get('/api/search/status').json()['index']['state'])
   job=c.post('/api/search/index',json={'force':force}).json()['job']['job_id']
   for _ in range(600):
    state=c.get('/api/jobs/'+job).json()['job']['status']
    if state in ('succeeded','failed'):break
    time.sleep(.1)
   after=c.get('/api/search/status').json()['index']['state']
   print('index',force,state,after)
   assert state=='succeeded' and after=='ready'
for unit,kind in [('','missing_unit'),('dimensionless','dimensionless'),('%','percentage'),('decimal','decimal'),('ms','physical_unit')]:
 assert classify_metric_unit(unit)==kind
 print(unit,kind)
assert not _metric_units_match('%','decimal') and not _metric_units_match('','%')
with tempfile.TemporaryDirectory() as td,t._MultimodalMockServer("<<<PAPERFLOW_BODY>>>\n<!-- pf:sec=sec-res -->\n# Results\nImage tested.\n<<<END_PAPERFLOW_BODY>>>") as srv:
 p=Path(td)
 t._setup_pure_v2_workspace(p,'<!-- pf:sec=sec-res -->\n# Results\nImage.\n')
 imgs={}
 for k,color in [('a',(255,0,0,255)),('b',(0,0,255,255))]:
  imgs[k]=t._make_png(8,8,color)
  t.upload_figure(p,filename=k+'.png',data=imgs[k],caption='Same',fig_key='fig:'+k)
 rt=p/'.paperflow/runtime.yaml'
 cfg='version: 1\ndefault_runner: openai_compat\nopenai_compat:\n  base_url: '+srv.base_url+'\n  model: demo\n'
 rt.write_text(cfg,'utf8')
 with app(p) as c:
  req=dict(skill='custom',instruction='/describe-figure compare',runner='openai_compat',model='demo',scope=dict(section_id='sec-res',figure_keys=['fig:a']))
  prev=c.post('/api/tasks/preview',json=req).json()
  req['preview_sha256']=prev['preview_sha256']
  for label,change in [('selection',{'scope':dict(section_id='sec-res',figure_keys=['fig:b'])}),('model',{'model':'demo2'}),('receiver',{})]:
   if label=='receiver':rt.write_text(cfg.replace(srv.base_url,srv.base_url+'/other'),'utf8')
   r=c.post('/api/tasks',json={**req,**change})
   print(label,r.status_code,r.json().get('error_code'))
   assert r.status_code==409 and r.json()['error_code']=='ERR_TASK_PREVIEW_CHANGED'
  assert not srv.requests
  rt.write_text(cfg,'utf8')
  req.pop('preview_sha256')
  req['scope']['figure_keys']=['fig:a','fig:b']
  req['preview_sha256']=c.post('/api/tasks/preview',json=req).json()['preview_sha256']
  task=c.post('/api/tasks',json=req).json()['task']
  detail=t._wait_terminal_task(c,task['task_id'])
  print('two PNG',detail['task']['status'])
  parts=srv.requests[0]['messages'][0]['content']
  received=[base64.b64decode(part['image_url']['url'].split(',')[1]) for part in parts if part['type']=='image_url']
  assert received==list(imgs.values())
  print([hashlib.sha256(raw).hexdigest() for raw in received])
print('PASS')
