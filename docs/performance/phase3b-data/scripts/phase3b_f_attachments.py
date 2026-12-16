# -*- coding: utf-8 -*-
"""Deterministic local synthetic attachments for mixed fixtures (no network)."""
from pathlib import Path
from PIL import Image, ImageDraw
import sys, json
sys.path.insert(0,str(Path(__file__).resolve().parent))
import phase3b_f_runtime as R

def ensure_files():
    d=R.EVIDENCE/"fixtures"; d.mkdir(parents=True,exist_ok=True)
    specs=[("tiny.png",8,8,"RGB",(230,230,230)),("square.png",512,512,"RGB",(210,225,240)),("wide.png",800,200,"RGB",(240,220,210)),("tall.png",200,800,"RGB",(220,240,220)),("extreme.png",1024,1024,"RGB",(240,240,210))]
    for name,w,h,mode,color in specs:
        p=d/name
        if not p.exists():
            im=Image.new(mode,(w,h),color); dr=ImageDraw.Draw(im)
            for k in range(0,min(w,h),32): dr.line([(k,0),(w-k,h)],fill=(180,80,120),width=2)
            dr.rectangle([0,0,w-1,h-1],outline=(80,80,120),width=2); im.save(p,"PNG")
    pdf=d/"sample.pdf"
    if not pdf.exists():
        im=Image.new("RGB",(300,200),(245,245,250)); ImageDraw.Draw(im).text((20,20),"QIO synthetic local PDF fixture",fill=(30,30,30)); im.save(pdf,"PDF")
    txt=d/"notes.txt"
    if not txt.exists(): txt.write_text("QIO synthetic local text attachment\n"*20,encoding="utf-8")
    return d

def attachment_specs():
    return {"images":[{"key":"tiny","file":"tiny.png","name":"tiny.png","ok":True},{"key":"square","file":"square.png","name":"square.png","ok":True},{"key":"wide","file":"wide.png","name":"wide.png","ok":True},{"key":"tall","file":"tall.png","name":"tall.png","ok":True},{"key":"extreme","file":"extreme.png","name":"extreme.png","ok":True}],
            "files":[{"key":"pdf","file":"sample.pdf","name":"sample.pdf","ok":True},{"key":"txt","file":"notes.txt","name":"notes.txt","ok":True}]}

def prepare(be):
    ensure_files(); specs=attachment_specs(); res=be.upload_materials(specs); created=res.get("created",{})
    out={"images":[],"files":[]}
    for group in ("images","files"):
        for item in specs[group]:
            c=created.get(item["key"])
            if not c or not c.get("id"): continue
            out[group].append({"key":item["key"],"name":item["name"],"attachmentId":c["id"],"version":c.get("version") or 1,"size":(R.EVIDENCE/"fixtures"/item["file"]).stat().st_size,"ok":True})
    return out,res

if __name__=="__main__":
    print(json.dumps({k:{"count":len(v)} for k,v in attachment_specs().items()},ensure_ascii=False)); print(ensure_files())
