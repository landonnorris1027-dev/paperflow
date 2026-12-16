from pathlib import Path
import subprocess,shutil,time,os,sys
c=Path(__file__).parent
os.environ['FASTEMBED_CACHE_PATH']=r'D:\AppTemp\T3Code\fastembed_cache'
commands=['uv run ruff check src tests','uv run mypy src','uv run pytest -q','npm --prefix web run typecheck','npm --prefix web run test','npm --prefix web run build','npm --prefix desktop run typecheck','npm --prefix desktop run test','node e2e_batch4_cdp.mjs']
for i,cmd in enumerate(commands):
 if i<int(sys.argv[1]): continue
 args=cmd.split()
 args[0]=shutil.which(args[0])
 if i==8:args[1]=str(c/args[1])
 name=c/f'final-{i}.log'
 assert not name.exists()
 t=time.monotonic()
 with name.open('wb') as log:
  rc=subprocess.run(args,stdout=log,stderr=subprocess.STDOUT,shell=False).returncode
 with (c/'final.log').open('a',encoding='utf8') as out: print(cmd,rc,round(time.monotonic()-t,2),file=out)
 if rc:sys.exit(rc)

