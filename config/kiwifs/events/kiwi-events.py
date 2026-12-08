import base64, hashlib, hmac, json, os, threading, time, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
RUNS='/runs'; SECRET=os.environ['KIWI_WEBHOOK_SECRET']; TOKEN=os.environ['OA_KIWI_ADMIN']
seen=set()
def append(name,obj):
    os.makedirs(RUNS,exist_ok=True)
    with open(os.path.join(RUNS,name),'a',encoding='utf-8') as f:
        f.write(json.dumps(obj,separators=(',',':'))+'\n')
class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        n=int(self.headers.get('content-length','0')); body=self.rfile.read(n)
        wid=self.headers.get('webhook-id',''); ts=self.headers.get('webhook-timestamp','')
        signed=f'{wid}.{ts}.'.encode()+body
        expected=base64.b64encode(hmac.new(SECRET.encode(),signed,hashlib.sha256).digest()).decode()
        ok=hmac.compare_digest(expected,self.headers.get('webhook-signature','').removeprefix('v1,'))
        if not ok: self.send_response(401); self.end_headers(); return
        if wid in seen: self.send_response(200); self.end_headers(); return
        seen.add(wid)
        try: obj=json.loads(body)
        except Exception: obj={'raw':body.decode('utf-8','replace')}
        append('webhook-events.jsonl',{'received_at':time.time(),'id':wid,'event':obj})
        self.send_response(204); self.end_headers()
    def log_message(self,*args): return
def sse():
    while True:
        try:
            req=urllib.request.Request('http://kiwifs:3333/api/kiwi/events',headers={'Authorization':'Bearer '+TOKEN})
            with urllib.request.urlopen(req,timeout=60) as r:
                event=None
                for raw in r:
                    line=raw.decode('utf-8','replace').strip()
                    if line.startswith('event: '): event=line[7:]
                    elif line.startswith('data: '):
                        try: data=json.loads(line[6:])
                        except Exception: data={'raw':line[6:]}
                        append('sse-events.jsonl',{'received_at':time.time(),'event':event,'data':data})
        except Exception as e:
            append('sse-errors.jsonl',{'received_at':time.time(),'error':type(e).__name__})
            time.sleep(5)
threading.Thread(target=sse,daemon=True).start()
ThreadingHTTPServer(('0.0.0.0',8085),Handler).serve_forever()
