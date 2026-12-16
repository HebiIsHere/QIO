import json,sys
r=json.load(open(sys.argv[1],encoding="utf8"))
print(r["meta"])
keys=["totalCards","expectedVisibleCards","actualVisibleCards","fullMountedCards","lightweightPaintedCards","bufferedCards","missingVisibleCards","duplicateVisibleCards","liteCanvasPresent","canvasCount","linkIds","groupIds","images","readyImages"]
for x in r["runs"]:
    c=x["classification"]
    print(x["scenario"],x["screenshot"],{k:c.get(k) for k in keys},"loss",x["dataLoss"]["dataLoss"],"errs",len(x["errors"]),"subpixel",c.get("subpixelExpectedIds"))
