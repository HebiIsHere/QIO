# -*- coding: utf-8 -*-
"""Agent F isolated real backend, production frontend browser, and Tauri CDP helpers.
No QIO imports. No mock API for business data/timing. Fake provider is loopback model only.
"""
import os, sys, json, time, argparse, datetime, hashlib, socket, subprocess, shutil, urllib.request, urllib.error
from pathlib import Path
import http, http.server
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading, statistics, psutil, urllib.parse

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
import phase3b_f_core as CORE
import phase3b_f_fixtures as FX

ROOT=Path(__file__).resolve().parents[4]
EVIDENCE=Path(os.environ.get("QIO_F_EVIDENCE_DIR", str(ROOT/".evidence/phase3b-f")))
DEFAULT_BACKEND_PORT=int(os.environ.get("QIO_F_BACKEND_PORT", os.environ.get("QIO_R6_BACKEND_PORT", "8738")))
def backend_port(default=None):
    """Port isolation (Lead coordination): never default to shared 8734; each agent uses its own port.
    Priority: explicit arg > QIO_F_BACKEND_PORT > QIO_R6_BACKEND_PORT > supplied default > 8738. Set 0 to pick a free port."""
    if default is not None: return int(default)
    return DEFAULT_BACKEND_PORT
BACKEND_PY=Path(os.environ.get("QIO_F_BACKEND_PY",r"D:/qio-dev/qio/backend/.venv/Scripts/python.exe"))
EDGE=r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
DESKTOP_DIR=Path(os.environ.get("QIO_F_DESKTOP_DIR",r"D:/qio-dev/QIO_Phase3B_Acceptance/build/native-B"))
TOKEN_DIR=EVIDENCE/"tokens"
TOKEN_DIR.mkdir(parents=True,exist_ok=True)
_STATIC_ORIGINS=[]  # populated by StaticServer so Backend CORS allows the exact ephemeral static origin

def now_iso(): return datetime.datetime.now().astimezone().isoformat(timespec="milliseconds")
def free_port():
    s=socket.socket(); s.bind(("127.0.0.1",0)); p=s.getsockname()[1]; s.close(); return p

class FakeProvider(BaseHTTPRequestHandler):
    calls=[]; conf={"text":"本地合成 fake provider 回复：已收到，不访问外部网络。","delay":0.001}
    def log_message(self,*a):pass
    def _js(self,obj,status=200):
        b=json.dumps(obj,ensure_ascii=False).encode("utf-8"); self.send_response(status); self.send_header("Content-Type","application/json; charset=utf-8"); self.send_header("Content-Length",str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self): self._js({"object":"list","data":[{"id":"fake-model","object":"model","owned_by":"local"}]})
    def do_POST(self):
        try:
            n=int(self.headers.get("Content-Length",0)); body=json.loads(self.rfile.read(n) or b"{}") if n else {}
        except Exception: body={}
        c={"t":time.time(),"path":self.path,"stream":bool(body.get("stream"))}; FakeProvider.calls.append(c)
        if len(FakeProvider.calls)>500: FakeProvider.calls=FakeProvider.calls[-100:]
        if not body.get("stream"):
            return self._js({"id":"chatcmpl-local","object":"chat.completion","created":int(time.time()),"model":body.get("model") or "fake-model","choices":[{"index":0,"message":{"role":"assistant","content":self.conf["text"]},"finish_reason":"stop"}],"usage":{"prompt_tokens":4,"completion_tokens":6,"total_tokens":10}})
        self.send_response(200); self.send_header("Content-Type","text/event-stream; charset=utf-8"); self.end_headers(); text=self.conf["text"]
        try:
            for i in range(0,len(text),16):
                chunk={"id":"chatcmpl-local","object":"chat.completion.chunk","created":int(time.time()),"model":body.get("model") or "fake-model","choices":[{"index":0,"delta":{"content":text[i:i+16]},"finish_reason":None}]}
                self.wfile.write(("data: "+json.dumps(chunk,ensure_ascii=False)+"\n\n").encode("utf-8")); self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n"); self.wfile.flush()
        except (BrokenPipeError,ConnectionResetError,ConnectionAbortedError): pass

def start_fake_provider():
    srv=ThreadingHTTPServer(("127.0.0.1",0),FakeProvider); t=threading.Thread(target=srv.serve_forever,daemon=True); t.start(); return srv

def _filtered_env(extra):
    env={k:v for k,v in os.environ.items() if not k.startswith(("QIO_","VITE_","WEBVIEW2_")) and not k.lower().endswith("_proxy")}
    env.update(extra); return env

class Backend:
    """Real uvicorn backend from fixed logical source; per-run SQLite in own ignored evidence dir."""
    def __init__(self, data_dir=None, port=None, allowed_origins=None):
        self.data=Path(data_dir) if data_dir is not None else EVIDENCE/"runtime"/"backend-data"; self.data.mkdir(parents=True,exist_ok=True)
        # Explicit port wins; None/0 => pick a free port (never silently share another agent's 8734 backend).
        requested=int(port) if port is not None else (DEFAULT_BACKEND_PORT or 0)
        if requested == 0 and port is None: requested=free_port()
        self.port=requested if requested>0 else free_port()
        self.requested_port=port
        env_origins=os.environ.get("QIO_R6_ALLOWED_ORIGINS") or os.environ.get("QIO_F_ALLOWED_ORIGINS") or ""
        parts=[x.strip() for x in (str(allowed_origins) if allowed_origins else env_origins).split(",") if x.strip()]
        defaults=list(dict.fromkeys(["http://127.0.0.1:5199"] + list(_STATIC_ORIGINS)))
        self.allowed_origins=",".join(list(dict.fromkeys(parts + defaults)))
        tok="f-local-"+hashlib.sha256(str(self.data).encode()).hexdigest()[:30]
        tp=TOKEN_DIR/"browser-token.txt"; tp.write_text(tok,encoding="utf-8"); self.token=tok
        self.proc=None; self.health=None
    def start(self,logical_backend_src,inspect_only=False):
        if self.proc is not None: raise RuntimeError("backend already running")
        # Port exclusivity preflight: refuse to reuse a port already LISTENing (e.g. another agent's backend).
        psock=socket.socket(); psock.settimeout(0.4)
        try:
            if psock.connect_ex(("127.0.0.1", int(self.port))) == 0:
                raise RuntimeError("port %s already LISTENing on 127.0.0.1; refusing to share/cross-talk (choose a free --port via QIO_R6_BACKEND_PORT/QIO_F_BACKEND_PORT)" % self.port)
        finally:
            psock.close()
        src=Path(logical_backend_src).resolve()
        if not (src/"agent"/"main.py").is_file(): raise RuntimeError("backend src not found "+str(src))
        env=_filtered_env({"QIO_DATA_DIR":str(self.data),"PYTHONPATH":str(src),"QIO_PORT":str(self.port),"QIO_LOG":"WARNING","NO_PROXY":"127.0.0.1,localhost","PYTHONIOENCODING":"utf-8","QIO_ALLOWED_ORIGINS":self.allowed_origins,"QIO_DEV_INSECURE":"1"})
        self.log=open(EVIDENCE/"runtime"/"backend.log","wb"); self.started=now_iso()
        self.proc=subprocess.Popen([str(BACKEND_PY),"-m","uvicorn","agent.main:create_app","--factory","--host","127.0.0.1","--port",str(self.port),"--log-level","warning"],cwd=str(src),env=env,stdin=subprocess.DEVNULL,stdout=self.log,stderr=subprocess.STDOUT,creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        deadline=time.time()+55
        while time.time()<deadline:
            if self.proc.poll() is not None: raise RuntimeError("isolated backend exited %s; see runtime/backend.log"%self.proc.returncode)
            try:
                r=self.req("/api/health")
                if isinstance(r,dict): self.health=r; return self
            except Exception: time.sleep(.3)
        raise RuntimeError("isolated backend health timeout")
    def stop(self):
        if self.proc is None: return
        try:
            p=psutil.Process(self.proc.pid); kids=p.children(recursive=True)
            for x in [p]+kids:
                try:x.terminate()
                except Exception:pass
            psutil.wait_procs([p],timeout=4); p.kill(); self.proc.wait(timeout=4)
        except Exception: pass
        self.proc=None
    def req(self,path,data=None,method=None,raw=None):
        h={"Authorization":"Bearer "+self.token}
        payload=None
        if raw is not None: payload=raw
        elif data is not None: h["Content-Type"]="application/json"; payload=json.dumps(data,ensure_ascii=False).encode("utf-8")
        req=urllib.request.Request("http://127.0.0.1:%d%s"%(self.port,path),headers=h,data=payload,method=method or ("POST" if payload is not None else "GET"))
        try:
            with urllib.request.urlopen(req,timeout=60) as r:
                b=r.read() or b"{}"; return json.loads(b)
        except urllib.error.HTTPError as ex:
            raise RuntimeError("HTTP %s %s: %s"%(ex.code,path,ex.read().decode("utf-8","ignore")[:900]))
    def seed_fake(self,provider_port):
        cr=self.req("/api/credentials")
        if not cr.get("credentials"):
            created=self.req("/api/credentials",{"provider":"custom","kind":"openai","endpoint":"http://127.0.0.1:%d/v1"%provider_port,"secret":"sk-qio-synthetic-fake-local-provider","default_model":"fake-model","tags":["main-loop"]},method="POST")
        st=self.req("/api/onboarding/status"); print("onboarding",st.get("done"),st.get("show_wizard"),st.get("hint_dismissed"),flush=True)
        if not st.get("wizard_seen"): self.req("/api/onboarding/seen",{})
        if not st.get("done"): self.req("/api/onboarding/complete",{})
        if not st.get("hint_dismissed"): self.req("/api/onboarding/hint",{"dismissed":True})
        assert self.req("/api/onboarding/status").get("done") is True
        return {"fakeProviderOnly":True,"noNetworkAPI":True}
    def reset_board(self,ds,bid,view=None):
        cur=self.req("/api/interactive/boards/%s/state"%bid); seq=int(cur.get("seq") or 0)
        payload=FX.state_payload(ds,bid,seq)
        # Preserve normalized view separately in browser localStorage. Never mutate world card positions for zoom.
        res=self.req("/api/interactive/boards/%s/state"%bid,{"state":payload,"reason":"agent-f-independent-phase3b-fixture"},method="PUT")
        st=self.req("/api/interactive/boards/%s/state"%bid); d=FX.semantic_digest(st["state"]); exp=FX.semantic_digest(payload)
        if d["counts"] != exp["counts"]: raise RuntimeError("business count mismatch after PUT %r vs %r" % (d["counts"], exp["counts"]))
        return {"digest":d,"requestDigest":exp,"sameSemantic":d["semanticSha256"]==exp["semanticSha256"],"seqBefore":seq,"seqAfter":st.get("seq"),"storedKeys":sorted(st["state"].keys()),"sample":{k:(st["state"]["cards"][0].get(k) if k=="cards" else str(st["state"].get(k))[:250]) for k in st["state"].keys()} if d["semanticSha256"]!=exp["semanticSha256"] else None}
    def upload_materials(self,fixture_attachments):
        """Upload synthetic deterministic bytes through the real attachment endpoint (only once per server)."""
        out={"created":{}, "failed":{}}
        if (self.data/"f-materials-upload.json").exists(): return json.loads((self.data/"f-materials-upload.json").read_text(encoding="utf-8"))
        for group in ("images","files"):
            for item in fixture_attachments.get(group,[]):
                try:
                    raw=(EVIDENCE/"fixtures"/item["file"]).read_bytes()
                    headers={"X-QIO-Name":urllib.parse.quote(item["name"]),"X-QIO-Source-Kind":"browser_upload"}
                    req=urllib.request.Request("http://127.0.0.1:%d/api/attachments/upload"%self.port,data=raw,headers={"Authorization":"Bearer "+self.token,"Content-Type":"application/octet-stream",**headers},method="POST")
                    with urllib.request.urlopen(req,timeout=40) as r: res=json.loads(r.read())
                    att=res.get("attachment") or res.get("att") or res; out["created"][item["key"]]={"id":att.get("id"),"version":att.get("version") or item.get("version") or 1,"state":att.get("state"),"kind":att.get("kind"),"name":item["name"]}
                except Exception as ex: out["failed"][item["key"]]=str(ex)[:350]
        (self.data/"f-materials-upload.json").write_text(json.dumps(out,ensure_ascii=False,indent=2),encoding="utf-8"); return out
import urllib.parse

class StaticServer:
    def __init__(self,dist,port=None):
        # R6 isolation: default to an ephemeral loopback port (or QIO_R6_STATIC_PORT); never share fixed 5199 by default.
        if port is None:
            envp=int(os.environ.get("QIO_R6_STATIC_PORT", "0") or "0"); port=envp if envp>0 else 0
        self.dist=Path(dist).resolve()
        root=str(self.dist)
        class Handler(http.server.SimpleHTTPRequestHandler):
            extensions_map={**http.server.SimpleHTTPRequestHandler.extensions_map,".js":"application/javascript",".mjs":"application/javascript",".css":"text/css",".wasm":"application/wasm"}
            def __init__(self,*a,**kw): super().__init__(*a,directory=root,**kw)
            def log_message(self,*a):pass
            def do_GET(self):
                if self.path.startswith("/api/"): self.send_error(404,"not found in production static dist")
                else: super().do_GET()
            def do_PUT(self): self.send_error(404,"not found in production static dist")
        self.srv=http.server.ThreadingHTTPServer(("127.0.0.1",int(port)),Handler); self.url="http://127.0.0.1:%d"%self.srv.server_port
        if self.url not in _STATIC_ORIGINS: _STATIC_ORIGINS.append(self.url)
        self.thread=threading.Thread(target=self.srv.serve_forever,daemon=True); self.thread.start()
    def stop(self): self.srv.shutdown(); self.srv.server_close()
