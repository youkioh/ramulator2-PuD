"""Estimate FP ADD latency if case_select / select used a masked RowCopy (H2-style).
Model (hypothetical): LOADMASK = 1 op 61 CK (activate predicate row into per-SA mask latch);
masked copy = 61 CK per bit row. case_select(K cases, w bits) ->
  per case with nonconst values: LOADMASK + per bit masked copy; plus w zero-inits."""
import sys
import _paths  # noqa: F401  (sets sys.path)
import pud_operation_generator.fp8 as fp8
from pud_operation_generator.core import Builder
TCK=0.833
def ck(p):
    if p.op=="RowCopy": return 56+5*(len(p.rows)-1)+1
    return {"TRA":66,"5RA":76,"NOT":99,"NOT_COPY":104}[p.op]+1
RC=62
depth=[0]; calls=[]
oc=fp8.FP8Builder.case_select
def cs(self,cases,width):
    depth[0]+=1
    try: r=oc(self,cases,width)
    finally: depth[0]-=1
    k=sum(1 for p,v in cases if any(x!=self.zero for x in v[:width]))
    nz=sum(1 for p,v in cases for x in v[:width] if x!=self.zero)
    calls.append((k,width,nz)); return r
fp8.FP8Builder.case_select=cs
osel=Builder.select
def sel(self,p,y,n):
    depth[0]+=1
    try: r=osel(self,p,y,n)
    finally: depth[0]-=1
    calls.append((1,1,1+1)); return r   # 1 copy of 'no' + 1 masked copy of 'yes' (+mask load amortized ~0)
Builder.select=sel
oemit=Builder.emit
def emit(self,op,*rows):
    oemit(self,op,*rows); self.trace[-1]=self.trace[-1].__class__(op,tuple(rows),self.stage+("|SEL" if depth[0] else ""))
Builder.emit=emit
for n in ("e5m2","e4m3"):
    calls.clear()
    b=getattr(fp8,f"build_{n}_add")()
    tr=[p for p in b.trace if "output" not in p.stage]
    tot=sum(ck(p) for p in tr); s=sum(ck(p) for p in tr if "|SEL" in p.stage)
    new=sum(k*RC + w*RC + nz*RC for k,w,nz in calls)  # mask loads + zero-init + masked copies
    print(f"{n}: total {tot*TCK/1e3:.1f}us  select-part {s*TCK/1e3:.1f}us ({100*s/tot:.0f}%) "
          f"-> masked {new*TCK/1e3:.1f}us ; ADD {tot*TCK/1e3:.1f} -> {(tot-s+new)*TCK/1e3:.1f}us")
# single 2:1 mux per bit, current primitives
bb=fp8.FP8Builder(["p","a","c"]); bb.trace.clear() if hasattr(bb,'trace') else None
t0=len(bb.trace); osel(bb,"p","a","c"); print("2:1 mux/bit current:",sum(ck(p) for p in bb.trace[t0:]),"CK", [p.op for p in bb.trace[t0:]].count("RowCopy"),"RowCopy of",len(bb.trace)-t0)
