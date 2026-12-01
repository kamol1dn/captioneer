"""A page for a person to check a shot map against the video.

The shot map and the speaker turns are guesses made from pixels and sound. A
person who knows the show can confirm them in a few minutes, if the page makes
it quick: jump from cut to cut, see what each shot was labelled, see who the
engine thinks is talking, flag what is wrong, type the real names.

The monitor is kept small because the timeline is where the checking happens:
picture, voice and words on one zoomable time axis, so a label that disagrees
with the voice, or a cut that lands mid-word, shows up as a visible mismatch
instead of something to notice while watching. Who is speaking and the line
being spoken sit on the video itself, so the eye does not have to leave it.

Planned clips can be previewed here too, before anything is rendered: the page
plays a clip's sections back to back from the same proxy, cropped to a vertical
frame around the person in shot, with plain captions. That is enough to judge
whether a cut reads, and it costs nothing to change.

One self-contained HTML file written next to the episode's media. It plays the
proxy video by relative path, so it opens from disk with no server. Notes
(names, flagged shots, a corrected body range, a verdict per clip) stay in the
browser and come out through "Copy notes" as JSON to paste back.
"""
import base64
import html
import json
import os
from pathlib import Path
from typing import Optional

from . import shots as shots_mod


def _portrait(video: str, person: dict, size: int = 120) -> str:
    """A small face crop as a data URI, or '' if it cannot be read."""
    import cv2

    if "example_time" not in person:
        return ""
    frame = shots_mod.grab_frame(video, person["example_time"], width=960)
    if frame is None:
        return ""
    h, w = frame.shape[:2]
    x, y, bw, bh = person["example_box"]
    cx, cy = (x + bw / 2) * w, (y + bh / 2) * h
    half = max(bw * w, bh * h) * 0.9
    a, b = int(max(0, cy - half)), int(min(h, cy + half))
    c, d = int(max(0, cx - half)), int(min(w, cx + half))
    crop = cv2.resize(frame[a:b, c:d], (size, size), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, 85])
    return "data:image/jpeg;base64," + base64.b64encode(buf).decode() if ok else ""


def _r(x) -> float:
    return round(float(x), 3)


def _shot(s: dict) -> dict:
    """One shot, compact. ``c`` is where a vertical crop should centre: the one
    person in shot, else the middle of the frame; ``pc`` keeps each person's
    centre when several are in shot, so the page can follow whoever speaks."""
    out = {"i": s["i"], "s": _r(s["start"]), "e": _r(s["end"]), "k": s["kind"],
           "l": s.get("label", s.get("angle", "")), "z": s.get("zone", "body"),
           "a": s.get("angle", ""), "c": 0.5}
    xs = {p["id"]: _r(p["box"][0] + p["box"][2] / 2)
          for p in s.get("people", []) if p.get("box")}
    if len(xs) == 1:
        out["c"] = next(iter(xs.values()))
    elif xs:
        out["pc"] = xs
    return out


def _words(words) -> list:
    if isinstance(words, dict):
        words = words.get("words", [])
    out = [{"s": _r(w["start"]), "e": _r(w["end"]), "w": str(w.get("text", "")).strip(),
            "p": w.get("speaker") or ""}
           for w in (words or []) if str(w.get("text", "")).strip()]
    return sorted(out, key=lambda w: w["s"])


def _clips(clips) -> list:
    if isinstance(clips, dict):
        clips = clips.get("clips", [])
    out = []
    for n, c in enumerate(clips or []):
        segs = [[_r(g["start"]), _r(g["end"])] for g in c.get("segments", [])
                if float(g["end"]) > float(g["start"])]
        if segs:
            out.append({"id": str(c.get("id") or n + 1),
                        "t": c.get("title") or c.get("name") or str(c.get("id") or n + 1),
                        "n": c.get("note", ""), "g": segs})
    return out


def _overlaps(overlaps) -> list:
    """Stretches where two people speak at once, as [start, end, separated]."""
    if isinstance(overlaps, dict):
        overlaps = overlaps.get("overlaps", [])
    out = []
    for o in overlaps or []:
        if isinstance(o, dict):
            s, e, sep = o["start"], o["end"], bool(o.get("separated"))
        else:
            s, e, sep = o[0], o[1], bool(o[2]) if len(o) > 2 else False
        if float(e) > float(s):
            out.append([_r(s), _r(e), int(sep)])
    return sorted(out)


def build(shot_map: dict, out_path: str, video: str, turns: Optional[dict] = None,
          title: str = "", words=None, clips=None, overlaps=None) -> str:
    """Write the review page; ``video`` is the file the page should play.

    ``words`` is a list of {text, start, end, speaker}; ``clips`` a list of
    {id, title, note, segments: [{start, end}]} with segments in play order;
    ``overlaps`` a list of [start, end] or {start, end, separated}, where
    separated means the two voices were pulled apart and transcribed apart."""
    out = Path(out_path)
    people = [dict(p, portrait=_portrait(shot_map.get("faces_from") or video, p))
              for p in shot_map.get("people", [])]
    data = {
        "title": title or Path(video).stem,
        "video": os.path.relpath(video, out.parent).replace("\\", "/"),
        "body": shot_map.get("body"),
        # ``name`` is what the project already knows a person as; the page
        # starts from it and anything typed on the page wins.
        "people": [{k: p.get(k) for k in ("id", "name", "solo_seconds", "shots", "portrait")}
                   for p in people],
        "shots": [_shot(s) for s in shot_map["shots"]],
        "turns": [{"s": _r(t["start"]), "e": _r(t["end"]), "p": t["speaker"],
                   "m": t.get("mixed", 0)}
                  for t in (turns or {}).get("turns", [])],
        "words": _words(words),
        "clips": _clips(clips),
        "overlaps": _overlaps(overlaps),
    }
    blob = json.dumps(data, separators=(",", ":"), ensure_ascii=False).replace("</", "<\\/")
    page = _PAGE.replace("__TITLE__", html.escape(data["title"])).replace("__DATA__", blob)
    out.write_text(page, encoding="utf-8")
    return str(out)


def main(argv=None) -> None:
    import argparse
    ap = argparse.ArgumentParser(description="review page for a shot map")
    ap.add_argument("shots")
    ap.add_argument("video", help="the video the page plays (a small proxy with sound)")
    ap.add_argument("--turns", default="")
    ap.add_argument("--words", default="", help="JSON list of {text, start, end, speaker}")
    ap.add_argument("--clips", default="",
                    help="JSON list of {id, title, note, segments: [{start, end}]}")
    ap.add_argument("--overlaps", default="",
                    help="JSON list of [start, end] or {start, end, separated}")
    ap.add_argument("--out", default="")
    ap.add_argument("--title", default="")
    args = ap.parse_args(argv)

    def load(p):
        return json.loads(Path(p).read_text(encoding="utf-8")) if p else None

    shot_map = load(args.shots)
    out = args.out or str(Path(args.shots).with_name("review.html"))
    print(build(shot_map, out, args.video, load(args.turns), args.title,
                load(args.words), load(args.clips), load(args.overlaps)))


_PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__ review</title>
<style>
:root{--bg:#121418;--panel:#1b1e24;--panel2:#22262e;--line:#2e333c;--text:#e8eaee;--dim:#959cab;--accent:#ffcf4a;--flag:#ff5d5d;
--p1:#5aa9ff;--p2:#ff8a5c;--p3:#6fd08c;--p4:#c58cff;--p5:#ff6fa8;--multi:#b9a25a;--wide:#8d96a5;--none:#4a4f59;--other:#a88080}
*{box-sizing:border-box}[hidden]{display:none!important}
html,body{background:var(--bg)}
body{margin:0;color:var(--text);font:13px/1.45 system-ui,"Segoe UI",sans-serif}
header{padding:8px 16px;border-bottom:1px solid var(--line);display:flex;gap:4px 16px;align-items:baseline;flex-wrap:wrap}
h1{font-size:15px;margin:0}.dim{color:var(--dim)}
.wrap{padding:12px 16px;display:flex;flex-direction:column;gap:12px}
.top{display:grid;grid-template-columns:minmax(0,500px) minmax(0,1fr);gap:12px;align-items:start}
.side{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(230px,100%),1fr));gap:12px;align-items:start}
@media(max-width:1000px){.top{grid-template-columns:minmax(0,1fr)}.mcol{max-width:520px;width:100%;margin:0 auto}}
.card{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:10px;min-width:0}
.card h2{font-size:12px;margin:0 0 8px;color:var(--dim);font-weight:600;text-transform:uppercase;letter-spacing:.05em}
.mon{position:relative;background:#000;border-radius:6px;overflow:hidden}
.mon video{width:100%;display:block;aspect-ratio:16/9;background:#000}
.mon.vert{width:min(100%,260px);aspect-ratio:9/16;margin:0 auto}
.mon.vert video{position:absolute;top:0;left:0;height:100%;width:auto;max-width:none;aspect-ratio:auto}
.ov{position:absolute;left:8px;right:8px;top:8px;pointer-events:none;display:flex;flex-direction:column;align-items:flex-start;gap:6px}
.spk{display:inline-flex;align-items:center;gap:6px;padding:2px 9px 2px 7px;border-radius:999px;background:rgba(0,0,0,.72);font-weight:600;font-size:12px}
.spk i{width:9px;height:9px;border-radius:50%;display:inline-block}
.chips{display:flex;flex-wrap:wrap;gap:6px}
.ang{font-weight:500;padding-left:9px}.ang small{font-size:10px;color:var(--dim);text-transform:uppercase;letter-spacing:.04em}
.spk em{font-style:normal;font-weight:500;color:var(--accent)}
.spk .ovl{font-weight:500;font-size:11px;color:#111;background:#d9dde5;border-radius:999px;padding:0 6px}
.cap{align-self:stretch;text-align:center;background:rgba(0,0,0,.72);border-radius:6px;border-left:3px solid transparent;padding:3px 8px;font-size:15px;line-height:1.4;font-weight:500}
.cap span{color:rgba(255,255,255,.5)}.cap span.done{color:#fff}.cap span.on{color:#111;background:var(--accent);border-radius:3px;box-shadow:0 0 0 2px var(--accent)}
.ccap{position:absolute;left:5%;right:5%;bottom:22%;text-align:center;pointer-events:none;color:#fff;font:800 23px/1.15 system-ui,"Segoe UI",sans-serif;
text-shadow:2px 2px 0 #000,-2px -2px 0 #000,2px -2px 0 #000,-2px 2px 0 #000,0 2px 0 #000,0 -2px 0 #000,2px 0 0 #000,-2px 0 0 #000,0 4px 10px rgba(0,0,0,.6)}
.mon:not(.vert) .ccap{font-size:22px;bottom:14%}
.ccap span.on{color:var(--accent)}
.now{display:flex;gap:6px;align-items:center;margin-top:8px;flex-wrap:wrap}
.chip{padding:2px 8px;border-radius:999px;background:var(--panel);border:1px solid var(--line);font-variant-numeric:tabular-nums;white-space:nowrap}
.chip b{font-weight:600}
button{background:var(--panel2);color:var(--text);border:1px solid var(--line);border-radius:6px;padding:4px 9px;font:inherit;cursor:pointer;white-space:nowrap}
button:hover{border-color:var(--accent)}button.on{border-color:var(--accent);color:var(--accent)}
kbd{background:#000;border:1px solid var(--line);border-radius:4px;padding:0 5px;font-size:11px}
label{display:inline-flex;gap:5px;align-items:center;cursor:pointer;white-space:nowrap}
.person{display:flex;gap:10px;align-items:center;margin-bottom:8px}
.person img{width:46px;height:46px;border-radius:6px;object-fit:cover;border:2px solid var(--line);flex:none;background:var(--bg)}
.person input{width:100%;background:var(--bg);color:var(--text);border:1px solid var(--line);border-radius:5px;padding:4px 7px;font:inherit}
.person .dim{font-size:12px}
.sw{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:5px;vertical-align:-1px}
.legend{font-size:12px;color:var(--dim);display:flex;flex-wrap:wrap;gap:2px 12px}
textarea{width:100%;background:var(--bg);color:var(--text);border:1px solid var(--line);border-radius:5px;font:12px ui-monospace,Consolas,monospace;padding:5px;resize:vertical}
#notes{height:64px}
.btns{display:flex;gap:6px;flex-wrap:wrap;margin-top:8px;align-items:center}
.tl .bar{display:flex;gap:6px;flex-wrap:wrap;align-items:center;margin-bottom:8px}
.tl .sep{width:1px;align-self:stretch;background:var(--line);margin:0 4px}
#ovw{width:100%;height:26px;display:block;cursor:pointer;margin-bottom:4px}
.tlw{position:relative}
#tlc{width:100%;display:block;touch-action:none}
#tip{position:absolute;pointer-events:none;background:rgba(10,11,14,.95);border:1px solid var(--line);border-radius:6px;padding:5px 8px;font-size:12px;line-height:1.4;white-space:nowrap;z-index:2;font-variant-numeric:tabular-nums}
.tl .legend{margin-top:6px}
.bot{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:12px}
@media(max-width:900px){.bot{grid-template-columns:minmax(0,1fr)}}
.scroll{max-height:420px;overflow:auto}
table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}
td{padding:3px 6px;border-bottom:1px solid var(--line);white-space:nowrap}
td.lb{white-space:normal}
tr{cursor:pointer}tr:hover{background:#262a32}tr.cur{background:#333844}
tr.flag td:first-child{color:var(--flag);font-weight:700}tr.out{opacity:.45}
#tx{font-size:14px;line-height:1.6}
#tx .g{margin-bottom:8px}
#tx .gh{font-size:12px}
#tx .gh a{color:var(--dim);cursor:pointer;margin-left:4px;font-variant-numeric:tabular-nums}
#tx p{margin:0}
#tx span{cursor:pointer;border-radius:3px}
#tx span:hover{background:#30343d}
#tx span.on{background:var(--accent);color:#111}
.clip{padding:6px 8px;border:1px solid var(--line);border-radius:6px;margin-bottom:6px;cursor:pointer}
.clip:hover{border-color:#4a505c}.clip.sel{border-color:var(--accent);cursor:default}
.clip .ct{font-weight:600}.clip .cm{font-size:12px;color:var(--dim)}
.clip .vd{font-size:11px;font-weight:600;margin-left:6px;padding:0 6px;border-radius:999px;border:1px solid currentColor}
.vd.approve{color:var(--p3)}.vd.change{color:var(--p2)}
.clip textarea{height:48px;margin-top:6px}
.clipbar{margin-top:8px;display:flex;flex-direction:column;gap:6px}
.cbrow{display:flex;gap:6px;align-items:center;flex-wrap:wrap}
.ctime{font-variant-numeric:tabular-nums;font-weight:600}
.ctitle{color:var(--dim);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0;flex:1}
.strip{position:relative;display:flex;height:22px;border-radius:4px;overflow:hidden;cursor:pointer;background:var(--panel2)}
.strip div.sg{height:100%;border-right:2px solid var(--bg);display:flex;align-items:center;justify-content:center;font-size:11px;color:#111;font-weight:600;overflow:hidden;min-width:2px}
.strip .sh{position:absolute;top:0;bottom:0;width:2px;background:#fff;pointer-events:none;box-shadow:0 0 0 1px rgba(0,0,0,.5)}
</style></head><body>
<header><h1>__TITLE__</h1><span class="dim" id="stats"></span>
<span class="dim"><kbd>K</kbd>/<kbd>J</kbd> next/previous cut &nbsp; <kbd>X</kbd> flag shot &nbsp; <kbd>Space</kbd> play &nbsp; <kbd>+</kbd>/<kbd>-</kbd> zoom</span></header>
<div class="wrap">
<div class="top">
 <div class="mcol">
  <div class="mon" id="mon"><video id="v" controls preload="metadata" playsinline></video>
   <div class="ov"><div class="chips"><span class="spk" id="spk" hidden><i></i><span></span><em></em><b class="ovl" hidden>+ overlap</b></span><span class="spk ang" id="ang" hidden><small>camera</small><span></span></span></div><div class="cap" id="cap" hidden></div></div>
   <div class="ccap" id="ccap" hidden></div></div>
  <div class="clipbar" id="clipbar" hidden>
   <div class="cbrow"><button id="cPlay">Play</button><span class="ctime" id="cTime"></span><span class="ctitle" id="cTitle"></span></div>
   <div class="strip" id="strip"></div>
   <div class="cbrow"><button id="cPrev">Previous section</button><button id="cNext">Next section</button>
    <label><input type="checkbox" id="cLoop"> Loop</label><button id="cCrop">Full frame</button><button id="cExit">Back to review</button></div>
  </div>
  <div class="now"><span class="chip">shot <b id="nShot">-</b></span><span class="chip" id="nLabel">-</span>
   <span class="chip dim" id="nZone"></span><span class="chip dim" id="nTime"></span></div>
 </div>
 <div class="side">
  <div class="card"><h2>People</h2><div id="people"></div></div>
  <div class="card" id="clipsCard" hidden><h2>Clips</h2><div id="clips" class="scroll" style="max-height:340px"></div></div>
  <div class="card"><h2>Notes</h2><div class="dim" id="saved" style="margin-bottom:6px"></div><textarea id="notes" readonly></textarea>
   <div class="btns"><button id="copy">Copy notes</button><button id="clear">Clear flags</button></div></div>
 </div>
</div>
<section class="card tl">
 <div class="bar">
  <button id="zOut" title="Zoom out">-</button><button id="zIn" title="Zoom in">+</button><button id="zFit">Fit</button>
  <label><input type="checkbox" id="follow" checked> Follow</label><span class="dim" id="span"></span>
  <span class="sep"></span>
  <button id="prev">Previous cut (J)</button><button id="next">Next cut (K)</button><button id="flag">Flag shot (X)</button>
  <span class="sep"></span>
  <button id="bStart">Body starts here</button><button id="bEnd">Body ends here</button>
 </div>
 <canvas id="ovw"></canvas>
 <div class="tlw" id="tlw"><canvas id="tlc"></canvas><div id="tip" hidden></div></div>
 <div class="legend" id="legend"></div>
</section>
<div class="bot">
 <section class="card"><h2>Shots</h2><div id="list" class="scroll"><table id="tbl"></table></div></section>
 <section class="card"><h2>Transcript</h2><div id="tx" class="scroll"></div></section>
</div>
</div>
<script>
"use strict";
const D=__DATA__;
const $=id=>document.getElementById(id);
const v=$('v');v.src=D.video;
const S=D.shots||[],T=D.turns||[],W=D.words||[],CLIPS=D.clips||[],O=(D.overlaps||[]).map(o=>({s:o[0],e:o[1],x:o[2]}));
const OCOL=['#d9dde5','#2fdcc4'];
const KEY='review:'+D.title;
let N={};try{N=JSON.parse(localStorage.getItem(KEY)||'{}')||{}}catch(e){N={}}
N.names=N.names||{};N.flags=N.flags||{};N.body=N.body||D.body||null;N.clips=N.clips||{};
for(const p of D.people)if(p.name&&!N.names[p.id])N.names[p.id]=p.name;
const RS=getComputedStyle(document.documentElement),C={};
['bg','panel','panel2','line','text','dim','accent','flag','multi','wide','none','other','p1','p2','p3','p4','p5'].forEach(k=>C[k]=RS.getPropertyValue('--'+k).trim());
const pcol=p=>/^p[1-5]$/.test(p)?C[p]:(p?C.other:C.none);
const clamp=(x,a,b)=>Math.max(a,Math.min(b,x));
const esc=s=>String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const fmt=t=>{t=Math.max(0,t);const h=Math.floor(t/3600),m=Math.floor(t%3600/60),s=(t%60).toFixed(1).padStart(4,'0');return (h?h+':':'')+String(m).padStart(h?2:1,'0')+':'+s};
const fmtS=t=>{t=Math.max(0,Math.floor(t));const h=Math.floor(t/3600),m=Math.floor(t%3600/60),s=t%60;return (h?h+':'+String(m).padStart(2,'0'):m)+':'+String(s).padStart(2,'0')};
const name=id=>id?(N.names[id]||id):'unknown';
for(const s of S){const[k,w]=(s.l||'none').split(':');s.kk=k;s.ps=w?w.split('+'):[]}
function nice(s){if(s.k!=='shot')return 'transition';const n=s.ps.map(name);
 return s.kk==='single'?(n[0]||'?'):s.kk==='multi'?n.join(' + '):s.kk==='wide'?'wide: '+n.join(', '):s.kk==='none'?'no one':s.l}
function angle(s){if(s.k!=='shot')return 'transition';const n=s.ps.map(name);
 const what=s.kk==='single'?'close-up: '+(n[0]||'?'):s.kk==='multi'?'split screen: '+n.join(' + '):s.kk==='wide'?'wide: '+n.join(', '):s.kk==='other'?'someone else':s.kk==='none'?'no one on screen':s.l;
 return what+(s.z&&s.z!=='body'?' ('+s.z+')':'')}
function short(s){return s.k!=='shot'||s.kk==='none'?'':s.kk==='single'?name(s.ps[0]):s.kk}
let total=Math.max(S.length?S[S.length-1].e:0,T.length?T[T.length-1].e:0,W.length?W[W.length-1].e:0,1);

/* searches on arrays sorted by start */
function findIn(a,t){let lo=0,hi=a.length-1;while(lo<=hi){const m=(lo+hi)>>1;if(t<a[m].s)hi=m-1;else if(t>=a[m].e)lo=m+1;else return m}return -1}
function lastStart(a,t){let lo=0,hi=a.length-1,r=-1;while(lo<=hi){const m=(lo+hi)>>1;if(a[m].s<=t){r=m;lo=m+1}else hi=m-1}return r}
function firstEnd(a,t){let lo=0,hi=a.length;while(lo<hi){const m=(lo+hi)>>1;if(a[m].e<=t)lo=m+1;else hi=m}return lo}

/* on-monitor lines: a run of one speaker, at most 11 words */
const lineOf=new Int32Array(W.length),lines=[];
{let st=0,ch=0;for(let i=0;i<W.length;i++){if(i>st){const pw=W[i-1];
 if(W[i].p!==pw.p||W[i].s-pw.e>1||i-st>=11||ch+W[i].w.length>66||(i-st>=6&&/[.?!]$/.test(pw.w))){lines.push([st,i-1]);st=i;ch=0}}
 ch+=W[i].w.length+1;lineOf[i]=lines.length}if(W.length)lines.push([st,W.length-1])}

/* clips */
for(const c of CLIPS){let acc=0;c.cum=c.g.map(x=>{const a=acc;acc+=x[1]-x[0];return a});c.dur=acc}
const SEGS=[];CLIPS.forEach((c,ci)=>c.g.forEach((x,k)=>SEGS.push({s:x[0],e:x[1],ci,k})));SEGS.sort((a,b)=>a.s-b.s);

function save(){try{localStorage.setItem(KEY,JSON.stringify(N))}catch(e){}
 const flags=Object.keys(N.flags).map(Number).sort((a,b)=>a-b).map(i=>({shot:i,at:fmt(S[i].s),label:S[i].l,note:N.flags[i]}));
 const o={names:N.names,body:N.body,flags};
 if(CLIPS.length)o.clips=CLIPS.filter(c=>N.clips[c.id]).map(c=>({id:c.id,verdict:N.clips[c.id].verdict||'',note:N.clips[c.id].note||''}));
 const j=JSON.stringify(o);$('notes').value=j;push(j)}
/* ---------- notes kept in the project ----------
   Served over http, the page posts its notes to review.notes.json beside it and
   reads that file when it opens: the project's copy wins over this browser's.
   Opened from disk there is nowhere to post, so the notes stay in the browser. */
const HTTP=location.protocol.indexOf('http')===0;let synced=!HTTP,pushT=0,lastPush='';
function said(t,bad){const el=$('saved');el.textContent=t;el.style.color=bad?'#ff8a8a':''}
function push(j){if(!HTTP){said('Opened from disk: notes stay in this browser. Use Copy notes to send them.');return}
 if(!synced||j===lastPush)return;clearTimeout(pushT);said('Saving...');
 pushT=setTimeout(()=>{fetch('review.notes.json',{method:'POST',headers:{'Content-Type':'application/json'},body:j})
  .then(r=>{if(!r.ok)throw 0;lastPush=j;said('Saved to the project')}).catch(()=>said('Could not save to the project. Use Copy notes.',1))},350)}
function pull(){if(!HTTP)return;fetch('review.notes.json',{cache:'no-store'}).then(r=>r.ok?r.json():null).catch(()=>null).then(o=>{
 if(o&&typeof o==='object'){N.names=o.names||{};N.body=o.body||D.body||null;N.flags={};(o.flags||[]).forEach(f=>{if(S[f.shot])N.flags[f.shot]=f.note||'wrong'});
  N.clips={};(o.clips||[]).forEach(c=>{N.clips[c.id]={verdict:c.verdict||'',note:c.note||''}});
  for(const p of D.people)if(p.name&&!N.names[p.id])N.names[p.id]=p.name;lastPush=JSON.stringify(o)}
 synced=true;if(o)said('Saved to the project');people();clipsList();namesChanged();dirty=ovDirty=true})}

/* ---------- timeline ---------- */
const tlc=$('tlc'),ovw=$('ovw'),tlw=$('tlw'),tip=$('tip'),spanEl=$('span');
const G=60,RH=22,GAP=3,OH=26,LANES=[{id:'pic',name:'Picture',h:34},{id:'voice',name:'Voice',h:22}];
if(O.length)LANES.push({id:'ovl',name:'Overlap',h:10});
if(W.length)LANES.push({id:'words',name:'Words',h:22});
if(CLIPS.length)LANES.push({id:'clip',name:'Clip',h:14});
let TH=RH+GAP;for(const L of LANES){L.y=TH;TH+=L.h+GAP}
const LN={};LANES.forEach(L=>LN[L.id]=L);
tlc.style.height=TH+'px';
const WMAX=90,MINSPAN=2;
let view={a:0,b:total},dpr=1,cw=0,dirty=true,ovDirty=true,hover=null,drag=null,lastUser=-1e9;
const ovS=document.createElement('canvas');
const g=tlc.getContext('2d'),og=ovw.getContext('2d');
function pat(fg,bg){const c=document.createElement('canvas');c.width=c.height=8;const x=c.getContext('2d');if(bg){x.fillStyle=bg;x.fillRect(0,0,8,8)}
 x.strokeStyle=fg;x.lineWidth=2;x.beginPath();x.moveTo(-2,10);x.lineTo(10,-2);x.moveTo(-2,2);x.lineTo(2,-2);x.moveTo(6,10);x.lineTo(10,6);x.stroke();return g.createPattern(c,'repeat')}
const HATCH=pat('rgba(0,0,0,.6)'),STRIPE=pat('rgba(255,255,255,.7)','#3a3f48');
function size(){dpr=window.devicePixelRatio||1;cw=tlw.clientWidth;if(!cw)return;
 tlc.width=Math.round(cw*dpr);tlc.height=Math.round(TH*dpr);ovw.width=ovS.width=Math.round(cw*dpr);ovw.height=ovS.height=Math.round(OH*dpr);ovDirty=dirty=true}
const X=t=>G+(t-view.a)/(view.b-view.a)*(cw-G);
const tOf=x=>view.a+(x-G)/(cw-G)*(view.b-view.a);
function setView(a,b){let sp=clamp(b-a,Math.min(MINSPAN,total),total);a=clamp(a,0,total-sp);view={a,b:a+sp};dirty=true}
function zoomAt(t,f){const sp=view.b-view.a,ns=clamp(sp*f,Math.min(MINSPAN,total),total);setView(t-(t-view.a)*ns/sp,t-(t-view.a)*ns/sp+ns)}
function reveal(t){const sp=view.b-view.a;if(t<view.a||t>view.b)setView(t-sp/2,t+sp/2)}
function fillShot(c,s,x,y,w,h){
 if(s.k!=='shot'){const ww=Math.max(w,3);c.fillStyle=STRIPE;c.fillRect(x+w/2-ww/2,y,ww,h);return}
 if(s.kk==='single'){c.fillStyle=pcol(s.ps[0]);c.fillRect(x,y,w,h)}
 else if(s.kk==='multi'&&s.ps.length){const bh=h/s.ps.length;s.ps.forEach((p,j)=>{c.fillStyle=pcol(p);c.fillRect(x,y+j*bh,w,bh+.5)})}
 else if(s.kk==='wide'){c.fillStyle=C.wide;c.fillRect(x,y,w,h);const n=s.ps.length,bh=Math.min(4,h*.3/Math.max(1,n));s.ps.forEach((p,j)=>{c.fillStyle=pcol(p);c.fillRect(x,y+h-(n-j)*bh,w,bh)})}
 else{c.fillStyle=C.none;c.fillRect(x,y,w,h)}}
function pill(c,txt,x,y,maxw,dark){c.font='600 11px system-ui,"Segoe UI",sans-serif';let tw=c.measureText(txt).width;if(tw+10>maxw)return false;
 if(dark){c.fillStyle='rgba(0,0,0,.55)';c.fillRect(x,y-8,tw+8,16);c.fillStyle='#fff'}else c.fillStyle='#0e1014';
 c.fillText(txt,x+4,y);return true}
const STEPS=[.1,.2,.5,1,2,5,10,15,30,60,120,300,600,900,1800,3600],DIV={.1:5,.2:4,.5:5,1:5,2:4,5:5,10:5,15:3,30:3,60:4,120:4,300:5,600:5,900:3,1800:3,3600:4};
function ruler(a,b,k){g.fillStyle=C.panel;g.fillRect(G,0,cw-G,RH);
 const st=STEPS.find(s=>s*k>=78)||3600,div=DIV[st],mn=st/div;
 g.font='11px system-ui,"Segoe UI",sans-serif';g.textAlign='left';g.textBaseline='top';
 for(let n=Math.ceil(a/mn),e=Math.floor(b/mn);n<=e;n++){const t=n*mn,x=Math.round(G+(t-a)*k)+.5,maj=n%div===0;
  g.fillStyle=maj?'#7a8190':'#474c57';g.fillRect(x-.5,maj?RH-10:RH-4,1,maj?10:4);
  if(maj){g.fillStyle=C.dim;g.fillText(st<1?fmt(t):fmtS(t),x+3,3)}}}
function draw(){if(!cw)return;g.setTransform(dpr,0,0,dpr,0,0);g.clearRect(0,0,cw,TH);
 const a=view.a,b=view.b,k=(cw-G)/(b-a),pw=cw-G,now=v.currentTime;
 g.textBaseline='middle';g.font='11px system-ui,"Segoe UI",sans-serif';g.textAlign='left';
 const spn=fmtS(b-a)+' in view';if(spanEl.textContent!==spn)spanEl.textContent=spn;
 for(const L of LANES){g.fillStyle=C.panel2;g.fillRect(G,L.y,pw,L.h);g.fillStyle=C.dim;g.font='11px system-ui,"Segoe UI",sans-serif';g.fillText(L.name,4,L.y+L.h/2)}
 g.save();g.beginPath();g.rect(G,0,pw,TH);g.clip();
 ruler(a,b,k);g.textBaseline='middle';
 // picture
 const P=LN.pic;
 for(let i=firstEnd(S,a);i<S.length&&S[i].s<b;i++){const s=S[i],x1=X(s.s),x2=X(s.e),w=x2-x1;
  fillShot(g,s,x1,P.y,w,P.h);
  if(w>4&&s.k==='shot'){g.fillStyle=C.bg;g.fillRect(x1,P.y,1,P.h)}
  if(N.flags[s.i]!==undefined){g.strokeStyle=C.flag;g.lineWidth=2;g.strokeRect(x1+1,P.y+1,Math.max(1,w-2),P.h-2);
   g.fillStyle=C.flag;g.beginPath();g.moveTo(x1,P.y);g.lineTo(x1+8,P.y);g.lineTo(x1,P.y+8);g.fill()}
  if(w>26&&s.k==='shot'){const x=Math.max(x1,G)+3,mw=x2-x-2,dark=s.kk!=='single';if(!pill(g,nice(s),x,P.y+P.h/2,mw,dark))pill(g,short(s),x,P.y+P.h/2,mw,dark)}}
 // voice
 const V=LN.voice;
 for(let i=firstEnd(T,a);i<T.length&&T[i].s<b;i++){const t=T[i],x1=X(t.s),x2=X(t.e),w=x2-x1;
  g.fillStyle=pcol(t.p);g.fillRect(x1,V.y,w,V.h);
  if(t.m>.5){g.fillStyle=HATCH;g.fillRect(x1,V.y,w,V.h);g.strokeStyle='#fff';g.lineWidth=1;g.setLineDash([3,2]);g.strokeRect(x1+.5,V.y+.5,w-1,V.h-1);g.setLineDash([])}
  if(w>4){g.fillStyle=C.bg;g.fillRect(x1,V.y,1,V.h)}
  if(w>36){const x=Math.max(x1,G)+3;pill(g,name(t.p)+(t.m>.5?' (mixed)':''),x,V.y+V.h/2,x2-x-2,t.m>.5)}}
 // overlaps: at least 1 px each, so a dense stretch reads as density
 if(LN.ovl){const L=LN.ovl;
  for(let i=firstEnd(O,a);i<O.length&&O[i].s<b;i++){const o=O[i],x1=X(o.s);g.fillStyle=OCOL[o.x];g.fillRect(Math.floor(x1),L.y,Math.max(1,X(o.e)-x1),L.h)}}
 // words
 if(LN.words){const L=LN.words;
  if(b-a>WMAX){g.fillStyle=C.dim;g.fillText('zoom in to see words',G+6,L.y+L.h/2)}
  else{const cwi=findIn(W,now);g.font='11px system-ui,"Segoe UI",sans-serif';
   for(let i=firstEnd(W,a);i<W.length&&W[i].s<b;i++){const w=W[i],x1=X(w.s),x2=X(w.e),ww=Math.max(1,x2-x1-1);
    g.globalAlpha=.38;g.fillStyle=pcol(w.p);g.fillRect(x1,L.y,ww,L.h);g.globalAlpha=1;
    g.fillStyle=pcol(w.p);g.fillRect(x1,L.y+L.h-3,ww,3);
    if(i===cwi){g.strokeStyle=C.accent;g.lineWidth=2;g.strokeRect(x1+1,L.y+1,ww-2,L.h-2)}
    if(ww>14){g.fillStyle='#fff';const tw=g.measureText(w.w).width;if(tw<ww-4)g.fillText(w.w,x1+3,L.y+L.h/2-1)}}}}
 // clips
 if(LN.clip){const L=LN.clip;
  for(const sg of SEGS){if(sg.e<a||sg.s>b)continue;const x1=X(sg.s),w=Math.max(2,X(sg.e)-x1);
   if(CL&&sg.ci===CL.i){g.fillStyle=C.accent;g.fillRect(x1,L.y,w,L.h);if(w>14){g.fillStyle='#111';g.font='600 10px system-ui,sans-serif';g.fillText(String(sg.k+1),x1+3,L.y+L.h/2)}}
   else{g.fillStyle=CL?'rgba(255,255,255,.08)':'rgba(255,255,255,.22)';g.fillRect(x1,L.y,w,L.h)}}
  if(CL)for(const[s,e]of CL.c.g){if(e<a||s>b)continue;g.strokeStyle=C.accent;g.lineWidth=1;g.strokeRect(X(s)+.5,LN.pic.y-1.5,X(e)-X(s)-1,LN.voice.y+LN.voice.h-LN.pic.y+3)}}
 // outside the body
 if(N.body){const s=X(N.body[0]),e=X(N.body[1]);g.fillStyle='rgba(8,9,12,.62)';
  if(s>G)g.fillRect(G,RH,s-G,TH-RH);if(e<cw)g.fillRect(e,RH,cw-e,TH-RH);
  g.font='600 10px system-ui,sans-serif';
  for(const[x,lab,dir]of[[s,'body start',1],[e,'body end',-1]]){g.fillStyle=C.accent;g.fillRect(x-1,0,2,TH);
   const tw=g.measureText(lab).width+8,bx=dir>0?x:x-tw;g.fillRect(bx,0,tw,13);g.fillStyle='#111';g.fillText(lab,bx+4,7)}}
 // hover line
 if(hover&&!drag){g.fillStyle='rgba(255,255,255,.35)';g.fillRect(Math.round(hover.x),RH,1,TH-RH)}
 // playhead
 const px=X(now);g.fillStyle='#fff';g.fillRect(px-.75,RH-6,1.5,TH-RH+6);
 g.beginPath();g.moveTo(px-6,RH-14);g.lineTo(px+6,RH-14);g.lineTo(px+6,RH-7);g.lineTo(px,RH-1);g.lineTo(px-6,RH-7);g.closePath();g.fill();
 g.restore()}
function drawOvStatic(){const c=ovS.getContext('2d');c.setTransform(dpr,0,0,dpr,0,0);c.clearRect(0,0,cw,OH);
 const k=(cw-G)/total,Xo=t=>G+t*k;
 c.fillStyle=C.dim;c.font='11px system-ui,"Segoe UI",sans-serif';c.textBaseline='middle';c.fillText('Whole',4,OH/2);
 c.fillStyle=C.panel2;c.fillRect(G,0,cw-G,OH);
 for(const s of S){if(s.k!=='shot')continue;fillShot(c,s,Xo(s.s),0,Math.max(1,Xo(s.e)-Xo(s.s)),16)}
 for(const t of T){c.fillStyle=pcol(t.p);c.fillRect(Xo(t.s),18,Math.max(1,Xo(t.e)-Xo(t.s)),6)}
 if(N.body){c.fillStyle='rgba(8,9,12,.62)';c.fillRect(G,0,Xo(N.body[0])-G,OH);c.fillRect(Xo(N.body[1]),0,cw-Xo(N.body[1]),OH);
  c.fillStyle=C.accent;c.fillRect(Xo(N.body[0])-.5,0,1,OH);c.fillRect(Xo(N.body[1])-.5,0,1,OH)}
 if(CL){c.fillStyle=C.accent;for(const[s,e]of CL.c.g)c.fillRect(Xo(s),0,Math.max(2,Xo(e)-Xo(s)),3)}
 ovDirty=false}
function drawOv(){if(!cw)return;if(ovDirty)drawOvStatic();og.setTransform(1,0,0,1,0,0);og.clearRect(0,0,ovw.width,ovw.height);og.drawImage(ovS,0,0);
 og.setTransform(dpr,0,0,dpr,0,0);const k=(cw-G)/total,x1=G+view.a*k,w=Math.max(4,(view.b-view.a)*k);
 og.fillStyle='rgba(255,255,255,.12)';og.fillRect(x1,0,w,OH);og.strokeStyle='#fff';og.lineWidth=1;og.strokeRect(x1+.5,.5,w-1,OH-1);
 og.fillStyle='#fff';og.fillRect(G+v.currentTime*k-.75,0,1.5,OH)}

function seek(t){v.currentTime=clamp(t,0,total);dirty=true}
function bodyHit(x){if(!N.body)return -1;for(const w of[0,1])if(Math.abs(x-X(N.body[w]))<=6)return w;return -1}
function clipHit(x,y){const L=LN.clip;if(!L||y<L.y||y>L.y+L.h)return null;const t=tOf(x);
 for(const sg of SEGS)if(t>=sg.s&&t<sg.e)return sg;return null}
function pos(e,el){const r=el.getBoundingClientRect();return{x:e.clientX-r.left,y:e.clientY-r.top}}
tlc.addEventListener('mousedown',e=>{if(e.button===1)e.preventDefault()});
tlc.addEventListener('pointerdown',e=>{const{x,y}=pos(e,tlc);lastUser=performance.now();
 if(e.button===1){e.preventDefault();drag={m:'pan',x0:x,a0:view.a,b0:view.b}}
 else if(e.button===0){if(x<G)return;const bh=bodyHit(x);
  if(bh>=0)drag={m:'body',w:bh};
  else{const sg=clipHit(x,y);if(sg&&(!CL||CL.i!==sg.ci)){enterClip(sg.ci,sg.k);return}drag={m:'seek'};seek(tOf(x))}}
 else return;
 tlc.setPointerCapture(e.pointerId);dirty=true});
tlc.addEventListener('pointermove',e=>{const{x,y}=pos(e,tlc);hover={x,y};
 if(drag){lastUser=performance.now();
  if(drag.m==='pan'){const dt=(x-drag.x0)/(cw-G)*(drag.b0-drag.a0);setView(drag.a0-dt,drag.b0-dt)}
  else if(drag.m==='seek')seek(tOf(x));
  else if(drag.m==='body'){const t=clamp(tOf(x),0,total);if(drag.w===0)N.body=[+Math.min(t,N.body[1]-1).toFixed(2),N.body[1]];else N.body=[N.body[0],+Math.max(t,N.body[0]+1).toFixed(2)];ovDirty=true}}
 tlc.style.cursor=x<G?'default':bodyHit(x)>=0||(drag&&drag.m==='body')?'ew-resize':drag&&drag.m==='pan'?'grabbing':clipHit(x,y)?'pointer':'crosshair';
 showTip(x,y);dirty=true});
function endDrag(){if(drag&&drag.m==='body'){save();rows()}drag=null;dirty=true}
tlc.addEventListener('pointerup',endDrag);tlc.addEventListener('pointercancel',endDrag);
tlc.addEventListener('pointerleave',()=>{hover=null;tip.hidden=true;dirty=true});
tlc.addEventListener('wheel',e=>{e.preventDefault();lastUser=performance.now();const{x}=pos(e,tlc),m=e.deltaMode===1?16:e.deltaMode===2?400:1;
 const sp=view.b-view.a;
 if(e.shiftKey||Math.abs(e.deltaX)>Math.abs(e.deltaY)){const d=(Math.abs(e.deltaX)>Math.abs(e.deltaY)?e.deltaX:e.deltaY)*m;setView(view.a+d/(cw-G)*sp,view.b+d/(cw-G)*sp)}
 else zoomAt(x<G?view.a:tOf(x),Math.exp(e.deltaY*m*.0015));showTip(x,pos(e,tlc).y)},{passive:false});
ovw.addEventListener('pointerdown',e=>{if(e.button!==0)return;const{x}=pos(e,ovw);if(x<G)return;lastUser=performance.now();
 const t=clamp((x-G)/(cw-G)*total,0,total),sp=view.b-view.a;
 if(t>=view.a-sp*.05&&t<=view.b+sp*.05)drag={m:'win',off:t-view.a};else{setView(t-sp/2,t+sp/2);seek(t);drag={m:'win',off:t-view.a}}
 ovw.setPointerCapture(e.pointerId)});
ovw.addEventListener('pointermove',e=>{if(!drag||drag.m!=='win')return;lastUser=performance.now();const{x}=pos(e,ovw),t=(x-G)/(cw-G)*total,sp=view.b-view.a;setView(t-drag.off,t-drag.off+sp)});
ovw.addEventListener('pointerup',()=>{drag=null});ovw.addEventListener('pointercancel',()=>{drag=null});
function showTip(x,y){if(x<G||drag&&drag.m!=='seek'){tip.hidden=true;return}const t=tOf(x);let h=`<b>${fmt(t)}</b>`;
 const i=findIn(S,t);if(i>=0){const s=S[i];h+=`<br>shot ${s.i}: ${esc(nice(s))}, ${(s.e-s.s).toFixed(1)} s${s.z!=='body'?' ('+s.z+')':''}${N.flags[s.i]!==undefined?', flagged':''}`}
 const j=findIn(T,t);h+='<br>voice: '+(j>=0?esc(name(T[j].p))+(T[j].m>.3?` (mixed ${Math.round(T[j].m*100)}%)`:''):'nobody');
 const oi=findIn(O,t);if(oi>=0)h+=`<br>two voices, ${(O[oi].e-O[oi].s).toFixed(1)} s${O[oi].x?', separated':''}`;
 if(W.length){const wi=findIn(W,t);if(wi>=0)h+=`<br>word: "${esc(W[wi].w)}"`}
 const sg=clipHit(x,y);if(sg)h+=`<br>clip: ${esc(CLIPS[sg.ci].t)}, section ${sg.k+1}`;
 tip.innerHTML=h;tip.hidden=false;const tw=tip.offsetWidth;tip.style.left=clamp(x+12,0,cw-tw)+'px';tip.style.top=(y+16)+'px'}
$('zIn').onclick=()=>zoomAt(midT(),1/1.6);$('zOut').onclick=()=>zoomAt(midT(),1.6);$('zFit').onclick=()=>setView(0,total);
function midT(){const t=v.currentTime;return t>=view.a&&t<=view.b?t:(view.a+view.b)/2}

/* ---------- monitor overlay ---------- */
const spk=$('spk'),cap=$('cap'),ccap=$('ccap');let spkKey='',curLine=-2,capKey='';
function updSpk(t){let p='',m=0;if(T.length){const j=findIn(T,t);if(j>=0){p=T[j].p;m=T[j].m}}else if(W.length){const i=findIn(W,t);if(i>=0)p=W[i].p}
 const ov=O.length&&findIn(O,t)>=0,key=p+(m>.5)+ov;if(key===spkKey)return;spkKey=key;if(!p&&!ov){spk.hidden=true;return}
 spk.hidden=false;spk.children[0].style.background=pcol(p);spk.children[1].textContent=p?name(p):'';spk.children[2].textContent=m>.5?'mixed':'';
 spk.children[3].hidden=!ov}
const ang=$('ang');let angKey='';
function updAng(t){const i=findIn(S,t),key=i+'|'+spkKey;if(key===angKey)return;angKey=key;if(i<0){ang.hidden=true;return}
 ang.hidden=false;ang.children[1].textContent=angle(S[i])}
function updCap(t){if(!W.length||CL){if(!cap.hidden)cap.hidden=true;curLine=-2;return}
 const wi=lastStart(W,t);let li=-1;if(wi>=0){li=lineOf[wi];if(t>W[lines[li][1]].e+1.2)li=-1}
 if(li!==curLine){curLine=li;capKey='';if(li<0)cap.hidden=true;else{const[a,b]=lines[li];let h='';for(let i=a;i<=b;i++)h+=`<span>${esc(W[i].w)}</span> `;
  cap.innerHTML=h;cap.style.borderLeftColor=pcol(W[a].p);cap.hidden=false}}
 if(li<0)return;const on=wi>=0&&t<W[wi].e,key=wi+':'+on;if(key===capKey)return;capKey=key;
 const[a,b]=lines[li],sp=cap.children;for(let i=a;i<=b;i++)sp[i-a].className=i<wi?'done':i===wi?(on?'on':'done'):''}

/* ---------- transcript ---------- */
const tx=$('tx');let wEls=[],txOn=-1;const boxUser=new WeakMap();
function buildTx(){if(!W.length){tx.innerHTML='<p class="dim">Transcript is not ready yet.</p>';return}
 let h='';for(let i=0;i<W.length;i++){const w=W[i];
  if(i===0||w.p!==W[i-1].p||w.s-W[i-1].e>3){if(i)h+='</p></div>';h+=`<div class="g"><div class="gh"><b class="nm" data-p="${esc(w.p)}" style="color:${pcol(w.p)}">${esc(name(w.p))}</b><a data-t="${w.s}">${fmt(w.s)}</a></div><p>`}
  h+=`<span data-i="${i}">${esc(w.w)}</span> `}
 tx.innerHTML=h+'</p></div>';wEls=tx.querySelectorAll('span[data-i]')}
tx.onclick=e=>{const el=e.target;if(el.dataset.i!==undefined)seek(W[+el.dataset.i].s);else if(el.dataset.t!==undefined)seek(+el.dataset.t);reveal(v.currentTime)};
for(const b of[tx,$('list')]){const f=()=>boxUser.set(b,performance.now());b.addEventListener('wheel',f,{passive:true});b.addEventListener('pointerdown',f);b.addEventListener('touchstart',f,{passive:true})}
function keepIn(box,el){if(performance.now()-(boxUser.get(box)||-1e9)<3000)return;const br=box.getBoundingClientRect(),er=el.getBoundingClientRect();
 if(er.top<br.top+4||er.bottom>br.bottom-4)box.scrollTop+=er.top-br.top-box.clientHeight/3}
function updTx(t){if(!W.length)return;const i=findIn(W,t);if(i===txOn)return;if(txOn>=0&&wEls[txOn])wEls[txOn].classList.remove('on');txOn=i;
 if(i>=0){wEls[i].classList.add('on');keepIn(tx,wEls[i])}}

/* ---------- shots table, people ---------- */
const tbl=$('tbl');let curShot=-2;
function rows(){tbl.innerHTML=S.filter(s=>s.k==='shot').map(s=>{const out=N.body?(s.e<=N.body[0]||s.s>=N.body[1]):s.z!=='body';
 return `<tr id="r${s.i}" class="${N.flags[s.i]!==undefined?'flag':''} ${out?'out':''}" data-i="${s.i}"><td>${s.i}</td><td>${fmt(s.s)}</td><td>${(s.e-s.s).toFixed(1)}s</td><td class="lb"><span class="sw" style="background:${s.kk==='single'?pcol(s.ps[0]):s.kk==='multi'?C.multi:s.kk==='wide'?C.wide:C.none}"></span>${esc(nice(s))}${N.flags[s.i]&&N.flags[s.i]!=='wrong'?' <span class="dim">('+esc(N.flags[s.i])+')</span>':''}</td><td class="dim">${s.z!=='body'?s.z:''}</td></tr>`}).join('');curShot=-2}
tbl.onclick=e=>{const tr=e.target.closest('tr');if(tr)go(+tr.dataset.i)};
function people(){$('people').innerHTML=D.people.map(p=>`<div class="person"><img alt="" src="${p.portrait||''}" style="border-color:${pcol(p.id)}"><div style="flex:1;min-width:0"><input data-id="${esc(p.id)}" placeholder="${esc(p.id)}: type the name" value="${esc(N.names[p.id]||'')}"><div class="dim"><span class="sw" style="background:${pcol(p.id)}"></span>${esc(p.id)}, alone on screen ${Math.round((p.solo_seconds||0)/60)} min, in ${p.shots||0} shots</div></div></div>`).join('');
 document.querySelectorAll('.person input').forEach(el=>el.oninput=()=>{const n=el.value.trim();if(n)N.names[el.dataset.id]=n;else delete N.names[el.dataset.id];namesChanged()})}
function namesChanged(){save();rows();spkKey='';angKey='';ovDirty=dirty=true;tx.querySelectorAll('.nm').forEach(b=>b.textContent=name(b.dataset.p))}
$('legend').innerHTML=[['single','one color: one person'],['multi','bands: several people close'],['wide','gray with bands: whole table'],['none','dark: no one'],['tr','stripes: transition'],['mix','hatched voice: mixed turn'],['flag','red: flagged']].concat(O.length?[['o0','overlap: two voices'],['o1','overlap: voices separated']]:[])
 .map(([k,t])=>`<span><span class="sw" style="background:${k==='single'?C.p1:k==='multi'?`linear-gradient(${C.p1} 50%,${C.p2} 50%)`:k==='wide'?C.wide:k==='none'?C.none:k==='tr'?'repeating-linear-gradient(45deg,#3a3f48 0 3px,#ccc 3px 5px)':k==='mix'?`repeating-linear-gradient(45deg,${C.p2} 0 3px,#000 3px 5px)`:k==='o0'?OCOL[0]:k==='o1'?OCOL[1]:C.flag}"></span>${t}</span>`).join('');

/* ---------- cut stepping, flags, body ---------- */
function go(i){if(i<0||i>=S.length)return;if(CL)exitClip();v.currentTime=Math.max(0,S[i].s-1);reveal(S[i].s);v.play()}
function step(d){if(CL){secStep(d);return}const t=v.currentTime+(d>0?1.05:-0.2);let i=findIn(S,t);if(i<0)i=d>0?lastStart(S,t):0;if(i<0)i=0;
 i+=d>0?1:(v.currentTime-S[i].s>1.6?0:-1);while(S[i]&&S[i].k!=='shot')i+=d;go(i)}
function flag(){const i=findIn(S,v.currentTime);if(i<0)return;if(N.flags[i]!==undefined)delete N.flags[i];
 else{const r=prompt('What is wrong with shot '+i+' ('+nice(S[i])+')? Leave empty for "wrong label".','');if(r===null)return;N.flags[i]=r.trim()||'wrong'}
 rows();save();dirty=true}
$('prev').onclick=()=>step(-1);$('next').onclick=()=>step(1);$('flag').onclick=flag;
$('bStart').onclick=()=>{N.body=[+v.currentTime.toFixed(2),(N.body||[0,total])[1]];save();rows();ovDirty=dirty=true};
$('bEnd').onclick=()=>{N.body=[(N.body||[0,total])[0],+v.currentTime.toFixed(2)];save();rows();ovDirty=dirty=true};
$('copy').onclick=async()=>{const n=$('notes');try{await navigator.clipboard.writeText(n.value)}catch(e){n.select();document.execCommand('copy')}$('copy').textContent='Copied';setTimeout(()=>$('copy').textContent='Copy notes',1200)};
$('clear').onclick=()=>{if(confirm('Remove all flags?')){N.flags={};rows();save();dirty=true}};

/* ---------- clips ---------- */
const mon=$('mon');let CL=null,vert=true,switching=false;
function clipsList(){$('clipsCard').hidden=!CLIPS.length;$('clips').innerHTML=CLIPS.map((c,i)=>{const n=N.clips[c.id]||{},sel=CL&&CL.i===i;
 return `<div class="clip${sel?' sel':''}" data-i="${i}"><div><span class="ct">${esc(c.t)}</span>${n.verdict?`<span class="vd ${n.verdict}">${n.verdict==='approve'?'approved':'change'}</span>`:''}</div>
 <div class="cm">${fmtS(c.dur)}, ${c.g.length} section${c.g.length>1?'s':''}${c.n?', '+esc(c.n):''}</div>
 ${sel?`<div class="btns"><button data-v="approve" class="${n.verdict==='approve'?'on':''}">Approve</button><button data-v="change" class="${n.verdict==='change'?'on':''}">Change</button><button data-x="1">Back to review</button></div><textarea placeholder="Note for this clip" data-c="${i}">${esc(n.note||'')}</textarea>`:''}</div>`}).join('')}
$('clips').onclick=e=>{const el=e.target.closest('.clip');if(!el)return;const i=+el.dataset.i,c=CLIPS[i];
 if(e.target.dataset.x){exitClip();return}
 if(e.target.dataset.v){const n=N.clips[c.id]=N.clips[c.id]||{};n.verdict=n.verdict===e.target.dataset.v?'':e.target.dataset.v;if(!n.verdict&&!n.note)delete N.clips[c.id];save();clipsList();return}
 if(e.target.tagName==='TEXTAREA')return;if(!CL||CL.i!==i)enterClip(i,0)};
$('clips').oninput=e=>{if(e.target.dataset.c===undefined)return;const c=CLIPS[+e.target.dataset.c],n=N.clips[c.id]=N.clips[c.id]||{};n.note=e.target.value;if(!n.verdict&&!n.note)delete N.clips[c.id];save()};
$('clips').onfocusout=e=>{if(e.target.tagName==='TEXTAREA'&&CL)clipsList()};
function chunks(c){return c.g.map(([s,e])=>{const ws=[];for(let i=Math.max(0,firstEnd(W,s)-1);i<W.length&&W[i].s<e;i++){const m=(W[i].s+W[i].e)/2;if(m>=s&&m<e)ws.push(i)}
 const out=[];let cur=[];for(const i of ws){const p=cur.length?W[cur[cur.length-1]]:null;
  if(cur.length&&(cur.length>=3||W[i].p!==p.p||W[i].s-p.e>.5||/[.?!,]$/.test(p.w)||cur.reduce((n,j)=>n+W[j].w.length+1,0)+W[i].w.length>16)){out.push(cur);cur=[]}cur.push(i)}
 if(cur.length)out.push(cur);return out.map(ws=>({s:W[ws[0]].s,e:W[ws[ws.length-1]].e,ws}))})}
function enterClip(i,k){const c=CLIPS[i];CL={i,c,k:k||0,done:false,ch:W.length?chunks(c):null,ck:'',cx:null};
 v.controls=false;mon.classList.toggle('vert',vert);$('clipbar').hidden=false;$('cTitle').textContent=c.t;
 $('strip').innerHTML=c.g.map((x,j)=>`<div class="sg" style="flex:${x[1]-x[0]} 1 0;background:${j%2?'#d9b23c':C.accent}">${j+1}</div>`).join('')+'<div class="sh" id="sHead"></div>';
 clipsList();ovDirty=dirty=true;curLine=-2;spkKey='';angKey='';
 const[s,e]=c.g.reduce((r,x)=>[Math.min(r[0],x[0]),Math.max(r[1],x[1])],[1e9,0]);const pad=(e-s)*.08+2;setView(s-pad,e+pad);
 jumpSeg(CL.k,0);v.play()}
function exitClip(){if(!CL)return;CL=null;v.controls=true;mon.classList.remove('vert');v.style.width='';v.style.transform='';$('clipbar').hidden=true;ccap.hidden=true;clipsList();ovDirty=dirty=true;curLine=-2;spkKey=''}
function jumpSeg(k,off){CL.k=k;CL.done=false;switching=true;v.currentTime=CL.c.g[k][0]+(off||0);dirty=true}
v.addEventListener('seeked',()=>{switching=false});
function nextSeg(){const n=CL.c.g.length;if(CL.k+1<n)jumpSeg(CL.k+1);else if($('cLoop').checked)jumpSeg(0);else{v.pause();CL.done=true}}
function secStep(d){const k=CL.k+d;if(k<0)jumpSeg(0);else if(k>=CL.c.g.length)return;else jumpSeg(k);if(v.paused)v.play()}
function clipCheck(t,lead){if(!CL||switching||CL.done)return;const g=CL.c.g;let k=CL.k;
 if(!(t>=g[k][0]-.1&&t<g[k][1]+.3)){const j=g.findIndex(x=>t>=x[0]&&t<x[1]);if(j<0)return;CL.k=k=j}
 if(!v.paused&&t>=g[k][1]-lead)nextSeg()}
if('requestVideoFrameCallback' in HTMLVideoElement.prototype){const f=(now,m)=>{clipCheck(m.mediaTime,.045);v.requestVideoFrameCallback(f)};v.requestVideoFrameCallback(f)}
v.addEventListener('play',()=>{if(CL&&CL.done)jumpSeg(0)});
function clipTime(t){const g=CL.c.g[CL.k];return CL.c.cum[CL.k]+clamp(t-g[0],0,g[1]-g[0])}
function cropAt(t){const i=findIn(S,t);if(i<0||S[i].k!=='shot')return null;const s=S[i];
 if(s.pc){const j=findIn(T,t);if(j>=0&&s.pc[T[j].p]!=null)return s.pc[T[j].p]}return s.c}
function updClip(t){if(!CL)return;const c=CL.c,ct=CL.done?c.dur:clipTime(t);
 $('cTime').textContent=fmtS(ct)+' / '+fmtS(c.dur);$('cPlay').textContent=v.paused?'Play':'Pause';
 const sh=$('sHead');if(sh)sh.style.left=(ct/c.dur*100)+'%';
 // crop
 if(vert){const cx=cropAt(t),use=cx==null?(CL.cx==null?.5:CL.cx):cx;const H=mon.clientHeight,ar=v.videoWidth&&v.videoHeight?v.videoWidth/v.videoHeight:16/9,vw=H*ar,mw=mon.clientWidth;
  const key=use+':'+H+':'+mw;if(key!==CL.cxk){CL.cxk=key;CL.cx=use;v.style.width=vw+'px';v.style.transform=`translateX(${clamp(mw/2-use*vw,mw-vw,0)}px)`}}
 // captions
 if(CL.ch){const L=CL.ch[CL.k];let h='';const j=lastStart(L,t);
  if(j>=0&&t<=L[j].e+.35){const ch=L[j];const wi=lastStart(W,t);h=ch.ws.map(i=>`<span class="${i===wi?'on':''}">${esc(W[i].w)}</span>`).join(' ')}
  if(h!==CL.ck){CL.ck=h;ccap.innerHTML=h;ccap.hidden=!h}}}
$('cPlay').onclick=()=>{v.paused?v.play():v.pause()};$('cExit').onclick=exitClip;
$('cPrev').onclick=()=>secStep(-1);$('cNext').onclick=()=>secStep(1);
$('cCrop').onclick=()=>{vert=!vert;$('cCrop').textContent=vert?'Full frame':'Vertical';mon.classList.toggle('vert',vert);if(!vert){v.style.width='';v.style.transform=''}CL&&(CL.cxk='')};
$('strip').onclick=e=>{const r=e.currentTarget.getBoundingClientRect(),ct=clamp((e.clientX-r.left)/r.width,0,.9999)*CL.c.dur;
 let k=CL.c.cum.length-1;while(k>0&&CL.c.cum[k]>ct)k--;jumpSeg(k,ct-CL.c.cum[k])};

/* ---------- keys, loop ---------- */
document.addEventListener('keydown',e=>{const tg=e.target.tagName;if(tg==='INPUT'||tg==='TEXTAREA'||e.ctrlKey||e.metaKey||e.altKey)return;const k=e.key.toLowerCase();
 if(k==='k')step(1);else if(k==='j')step(-1);else if(k==='x')flag();
 else if(k===' '){e.preventDefault();v.paused?v.play():v.pause()}
 else if(k==='+'||k==='=')zoomAt(midT(),1/1.6);else if(k==='-')zoomAt(midT(),1.6);
 else if(k==='escape'&&CL)exitClip()});
let lastT=-1;
function tick(){const t=v.currentTime;
 if(CL)clipCheck(t,.03);
 if(t!==lastT||dirty){
  if($('follow').checked&&!v.paused&&!drag&&performance.now()-lastUser>2500){const sp=view.b-view.a;if(t<view.a||t>view.b-sp*.06)setView(t-sp*.1,t+sp*.9)}
  const i=findIn(S,t);
  if(i!==curShot){curShot=i;const old=tbl.querySelector('tr.cur');if(old)old.classList.remove('cur');const r=document.getElementById('r'+i);if(r){r.classList.add('cur');keepIn($('list'),r)}
   if(i>=0){const s=S[i];$('nShot').textContent=s.i+' ('+(s.e-s.s).toFixed(1)+' s)';$('nLabel').textContent=nice(s);$('nZone').textContent=s.z}}
  $('nTime').textContent=fmt(t);updSpk(t);updAng(t);updCap(t);updTx(t);updClip(t);
  if(hover&&!drag)showTip(hover.x,hover.y);
  draw();drawOv();lastT=t;dirty=false}
 else if(CL)updClip(t);
 requestAnimationFrame(tick)}
v.addEventListener('loadedmetadata',()=>{if(v.duration&&isFinite(v.duration)&&v.duration>total){total=v.duration;setView(view.a,view.b);ovDirty=true}dirty=true;if(CL)CL.cxk=''});
v.addEventListener('play',()=>dirty=true);v.addEventListener('pause',()=>dirty=true);
new ResizeObserver(()=>{size();if(CL)CL.cxk=''}).observe(tlw);
new ResizeObserver(()=>{if(CL)CL.cxk=''}).observe(mon);
$('stats').textContent=S.filter(s=>s.k==='shot').length+' shots, '+T.length+' speaker turns'+(W.length?', '+W.length+' words':'')+(CLIPS.length?', '+CLIPS.length+' clips':'')+', '+fmt(total);
people();rows();buildTx();clipsList();save();size();requestAnimationFrame(tick);pull();
</script></body></html>
"""


if __name__ == "__main__":
    main()
