import json,sys
r=json.load(open(sys.argv[1],encoding="utf8"))
keys=["totalCards","expectedVisibleCards","actualVisibleCards","fullMountedCards","lightweightPaintedCards","bufferedCards","missingVisibleCards","duplicateVisibleCards"]
for x in r["runs"]:
    c=x["classification"]
    print(x["scenario"],{k:c.get(k) for k in keys},"errors",len(x["errors"]),"loss",x["dataLoss"]["dataLoss"],"subpixel",c.get("subpixelExpectedIds"),"transform",x["dom"]["surface"]["transform"])
