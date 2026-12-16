from pathlib import Path
import os,shutil,subprocess,time,sys
out=Path(__file__).resolve().parent
os.environ["FASTEMBED_CACHE_PATH"]=r"D:\AppTemp\T3Code\fastembed_cache"
cmds=["uv run ruff check src tests","uv run mypy src","uv run pytest -q","npm.cmd --prefix web run typecheck","npm.cmd --prefix web run test","npm.cmd --prefix web run build","npm.cmd --prefix desktop run typecheck","npm.cmd --prefix desktop run test","node verify_e2e_cdp.mjs"]
for n,cmd in enumerate(cmds,1):
 if n<int(sys.argv[1]):continue
 a=cmd.split();a[0]=shutil.which(a[0]);assert a[0]
 if n==9:a[1]=str(out/a[1])
 t=time.time()
 with (out/f"dod{n}.log").open('wb') as log:
  r=subprocess.run(a,stdout=log,stderr=subprocess.STDOUT,shell=False)
 with (out/"summary.log").open("a",encoding="utf8") as log:
  print(time.strftime("%Y-%m-%d %H:%M:%S"),cmd,r.returncode,round(time.time()-t,2),file=log)
 if r.returncode:sys.exit(r.returncode)
