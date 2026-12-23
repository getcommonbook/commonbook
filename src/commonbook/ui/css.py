# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Front door stylesheet: tokens, base rules and every component, as one constant.

A page carries STYLE inline and its Content-Security-Policy allows exactly that text's sha256, so the stylesheet is
fixed at import time and never holds anything from a request or a repository. Rules that keep it working for
everyone: logical properties only (no left/right), every transition inside prefers-reduced-motion: no-preference,
borders that identify an input at 3:1 or more (tokens.PAIRS), a visible focus ring on everything that takes focus,
forced-colors and print rules. Theme: color-scheme follows the system; :root[data-theme] (set by a page's script from
the person's choice) overrides it, and light-dark() in the tokens does the rest.
"""
from __future__ import annotations

from .tokens import tokens_css

TYPE = """
:root{
  --round:ui-rounded,"Hiragino Maru Gothic ProN",Quicksand,Comfortaa,Manjari,"Arial Rounded MT","Arial Rounded MT Bold",Calibri,sans-serif;
  --sans:Seravek,"Gill Sans Nova",Ubuntu,Calibri,"DejaVu Sans",source-sans-pro,sans-serif;
  --mono:ui-monospace,"Cascadia Code","Source Code Pro",Menlo,Consolas,"DejaVu Sans Mono",monospace;
  --t-s:.9375rem;--t-m:1.0625rem;--t-l:1.25rem;--t-xl:clamp(1.375rem,1.2rem + .7vw,1.625rem);
  --t-2xl:clamp(1.75rem,1.4rem + 1.5vw,2.375rem);--t-3xl:clamp(2.25rem,1.5rem + 3.4vw,3.75rem);
  --s1:.25rem;--s2:.5rem;--s3:.75rem;--s4:1rem;--s5:1.5rem;--s6:2rem;--s7:3rem;--s8:4.5rem;
  --r-pill:999px;--r-btn:12px;--r-card:20px;--r-band:32px;
  --lift:0 1px 0 color-mix(in srgb,var(--ink) 6%,transparent),0 14px 30px -18px color-mix(in srgb,var(--accent) 45%,transparent);
}
"""

BASE = """
*,*::before,*::after{box-sizing:border-box}
:root{color-scheme:light dark}
:root[data-theme=light]{color-scheme:light}
:root[data-theme=dark]{color-scheme:dark}
html{-webkit-text-size-adjust:100%;text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--ink);font:400 var(--t-m)/1.6 var(--sans);overflow-wrap:break-word}
svg{max-inline-size:100%}
[hidden]{display:none!important}
a{color:var(--accent);text-underline-offset:.2em;text-decoration-thickness:.08em}
a:hover{color:var(--accent-2);text-decoration-thickness:.14em}
:focus-visible{outline:3px solid var(--accent);outline-offset:3px;border-radius:6px}
h1,h2,h3,h4,h5,h6{font-family:var(--round);font-weight:700;line-height:1.15;margin:0;text-wrap:balance}
p,ul,ol,dl,pre,blockquote,table{margin-block:0 var(--s4);margin-inline:0}
code,pre{font-family:var(--mono);font-size:.88em}
.symbols{position:absolute;inline-size:0;block-size:0;overflow:hidden}
.mk-left{fill:var(--mark-left)}.mk-right{fill:var(--mark-right)}.mk-shared{fill:var(--mark-shared)}.mk-word{fill:currentColor}
.ico{fill:none;stroke:currentColor;stroke-width:1.7;stroke-linecap:round;stroke-linejoin:round}
.i{inline-size:1.25rem;block-size:1.25rem;flex:none}
.sr-only{position:absolute;inline-size:1px;block-size:1px;margin:-1px;padding:0;overflow:hidden;clip-path:inset(50%);white-space:nowrap;border:0}
.wrap{max-inline-size:72rem;margin-inline:auto;padding-inline:clamp(1rem,4vw,2.5rem)}
.skip{position:absolute;inset-inline-start:.5rem;inset-block-start:-10rem;z-index:20;padding:.6rem 1rem;background:var(--accent);color:var(--on-accent);border-radius:var(--r-btn)}
.skip:focus{inset-block-start:.5rem;color:var(--on-accent)}
.hint{color:var(--ink-2);font-size:var(--t-s)}
.print-only{display:none}
"""

FRAME = """
.top{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:var(--s3) var(--s5);padding-block:var(--s4)}
.brand{display:inline-flex;align-items:center;gap:.55rem;color:var(--ink);text-decoration:none;min-block-size:44px}
.brand:hover{color:var(--ink)}
.mark{inline-size:2.25rem;block-size:2.25rem;flex:none}
.wordmark{inline-size:9rem;block-size:auto;color:var(--ink)}
.who{display:flex;flex-wrap:wrap;gap:var(--s2) var(--s3);align-items:center;min-inline-size:0;overflow-wrap:anywhere}
.who form{margin:0}
.hello{font-weight:600}
@media (max-width:40rem){.hello .lead{position:absolute;inline-size:1px;block-size:1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}}
.headsearch{flex:1 1 16rem;max-inline-size:26rem}
.headsearch form{display:flex;align-items:center;gap:var(--s2);background:var(--surface);border:2px solid var(--field);border-radius:var(--r-pill);padding-block:.15rem;padding-inline:.9rem .15rem}
.headsearch form:focus-within{outline:3px solid var(--accent);outline-offset:3px}
.headsearch input[type=search]{border:0;border-radius:0;background:transparent;min-block-size:40px;padding:0;inline-size:100%;font:inherit;color:var(--ink)}
.headsearch input:focus-visible{outline:none}
.headsearch .ico{color:var(--ink-2)}
.theme{display:flex;flex-wrap:wrap;align-items:center;gap:var(--s2);margin-inline-start:auto}
.theme-l{font-weight:700;color:var(--ink)}
.theme button{display:inline-flex;align-items:center;gap:.35rem;min-block-size:44px;padding:.3rem .8rem;border-radius:var(--r-pill);border:2px solid var(--field);background:var(--surface);color:var(--ink);font:600 var(--t-s)/1.2 var(--sans);cursor:pointer}
.theme button .i{inline-size:1rem;block-size:1rem}
.theme button[aria-pressed=true]{background:var(--accent);border-color:var(--accent);color:var(--on-accent);text-decoration:underline;text-decoration-thickness:2px;text-underline-offset:.25em}
.nav ul{list-style:none;display:flex;flex-wrap:nowrap;gap:var(--s2);margin:0;padding-block:4px var(--s4);padding-inline:4px;
  overflow-x:auto;overscroll-behavior-inline:contain;scroll-snap-type:inline proximity;scroll-padding-inline:var(--s4);scrollbar-width:thin}
.nav li{flex:none;scroll-snap-align:start}
.nav a{white-space:nowrap}
@media (max-width:64rem){
  .nav ul{-webkit-mask-image:linear-gradient(to right,#000 calc(100% - 2.5rem),transparent);mask-image:linear-gradient(to right,#000 calc(100% - 2.5rem),transparent);padding-inline-end:2.5rem}
  .nav ul:dir(rtl){-webkit-mask-image:linear-gradient(to left,#000 calc(100% - 2.5rem),transparent);mask-image:linear-gradient(to left,#000 calc(100% - 2.5rem),transparent)}
}
.nav a{display:inline-flex;align-items:center;gap:.4rem;padding:.5rem 1rem;border-radius:var(--r-pill);color:var(--ink);text-decoration:none;
  background:var(--surface);border:1px solid var(--line);min-block-size:44px;font-weight:600;font-size:var(--t-s)}
.nav a:hover{border-color:var(--accent);color:var(--ink)}
.nav a[aria-current=page],.nav a[aria-current=true]{background:var(--ink);border-color:var(--ink);color:var(--bg);text-decoration:underline;text-decoration-thickness:2px;text-underline-offset:.3em}
.nav .i{inline-size:1.1rem;block-size:1.1rem}
.nav .count{display:inline-grid;place-items:center;min-inline-size:1.4rem;block-size:1.4rem;border-radius:var(--r-pill);background:var(--sun);color:var(--sun-ink);font-size:.8rem;font-weight:700;padding-inline:.3rem}
main{display:block;padding-block:var(--s5) var(--s8);container-type:inline-size}
footer{border-block-start:1px solid var(--line);color:var(--ink-2);font-size:var(--t-s)}
footer .wrap{padding-block:var(--s5) var(--s7);display:flex;flex-wrap:wrap;align-items:center;gap:var(--s3) var(--s5)}
footer p{margin:0}
footer .help{font-weight:700}
"""

CONTROLS = """
.btn{display:inline-flex;gap:.5rem;align-items:center;justify-content:center;min-block-size:48px;padding:.6rem 1.25rem;border-radius:var(--r-btn);
  border:2px solid var(--accent);background:var(--accent);color:var(--on-accent);font:700 var(--t-m)/1.2 var(--sans);text-decoration:none;cursor:pointer;text-align:center}
.btn:hover{background:var(--accent-2);border-color:var(--accent-2);color:var(--on-accent)}
.btn.soft{background:var(--surface);color:var(--accent);border-color:var(--accent)}
.btn.soft:hover{background:var(--teal-tint);color:var(--accent-2)}
.btn.danger{background:var(--surface);color:var(--danger);border-color:var(--danger)}
.btn.sm{min-block-size:40px;padding:.35rem .9rem;font-size:var(--t-s);border-radius:10px}
.btn .i{inline-size:1.15rem;block-size:1.15rem}
.btn[aria-disabled=true]{cursor:progress}
.chip{display:inline-flex;gap:.35rem;align-items:center;padding:.2rem .7rem;border-radius:var(--r-pill);background:var(--teal-tint);color:var(--ink);font-size:var(--t-s);font-weight:600}
.chip .i{inline-size:1rem;block-size:1rem;color:var(--accent)}
.chip.sun{background:var(--sun);color:var(--sun-ink)}.chip.sun .i{color:var(--sun-ink)}
.chip.ok{background:var(--surface);color:var(--ok);border:1px solid currentColor}.chip.ok .i{color:var(--ok)}
.chip.line{background:var(--surface);border:1px solid var(--line)}
p.chip{margin:0}
input[type=search],input[type=text]{font:inherit;color:var(--ink);background:var(--surface);border:2px solid var(--field);border-radius:var(--r-btn);
  min-block-size:52px;padding:.6rem 1rem;inline-size:100%}
.lab{display:block;font-weight:700;margin-block-end:var(--s2)}
.bigsearch{display:flex;gap:var(--s2);align-items:center;background:var(--surface);border:2px solid var(--field);border-radius:var(--r-pill);padding-block:.35rem;padding-inline:1.1rem .35rem;max-inline-size:44rem}
.bigsearch:focus-within{outline:3px solid var(--accent);outline-offset:3px}
.bigsearch .ico{color:var(--ink-2)}
.bigsearch input{border:0;min-block-size:48px;padding-inline:.25rem;background:transparent;font-size:var(--t-l);min-inline-size:0}
.bigsearch input:focus-visible{outline:none}
.bigsearch .btn{border-radius:var(--r-pill)}
.filters ul{list-style:none;display:flex;flex-wrap:wrap;gap:var(--s2);margin:var(--s4) 0 0;padding:0}
.filters a{display:inline-flex;gap:.4rem;align-items:center;padding:.45rem 1rem;border-radius:var(--r-pill);border:2px solid var(--line);background:var(--surface);min-block-size:44px;font-weight:600;color:var(--ink);text-decoration:none}
.filters a:hover{border-color:var(--accent);color:var(--ink)}
.filters a[aria-current=true]{border-color:var(--accent);background:var(--teal-tint)}
.filters .i{inline-size:1.1rem;block-size:1.1rem;color:var(--accent)}
.copyrow{display:flex;flex-wrap:wrap;gap:var(--s2);align-items:center;margin-block:var(--s2) var(--s4)}
.copyrow input{flex:1 1 16rem;font-family:var(--mono);font-size:var(--t-s);inline-size:auto;min-inline-size:0}
.copied{font-size:var(--t-s);color:var(--ink-2);min-block-size:1.5em}
.status{min-block-size:1.5em;margin:0}
.status.error,.error{color:var(--danger);font-weight:600}
"""

HOME = """
.hero{display:grid;gap:var(--s6);align-items:start;margin-block:var(--s4) var(--s7)}
@container (min-width:60rem){.hero{grid-template-columns:minmax(0,1.35fr) minmax(0,1fr)}}
.hero h1{font-size:var(--t-3xl);letter-spacing:-.015em;margin-block-end:var(--s4)}
.hero .lede{font-size:var(--t-l);color:var(--ink-2);max-inline-size:36rem;text-wrap:pretty;margin-block-end:var(--s5)}
.hero .lede>*:last-child{margin-block-end:0}
.week{background:var(--sun);border-radius:var(--r-card);padding:var(--s5)}
.week h2{font-size:var(--t-l);margin-block-end:var(--s1)}
.trail{list-style:none;margin:var(--s4) 0;padding:0;display:grid;grid-template-columns:repeat(auto-fit,minmax(3.75rem,1fr));gap:var(--s3) 0;position:relative}
.trail li{display:grid;justify-items:center;align-content:start;gap:.35rem;text-align:center;font-size:.8125rem;line-height:1.25;position:relative}
.trail li+li::before{content:"";position:absolute;inset-inline:-50% 50%;inset-block-start:1.05rem;border-block-start:3px dashed var(--sun-mark);z-index:0}
.trail a{color:var(--ink);text-decoration:none;display:grid;justify-items:center;gap:.35rem;position:relative;z-index:1}
.trail a:hover{text-decoration:underline;color:var(--ink)}
.trail .dot{display:grid;place-items:center;inline-size:2.25rem;block-size:2.25rem;border-radius:50%;background:var(--surface);border:3px solid var(--sun-mark);color:var(--sun-ink);font-weight:700}
.trail .done .dot{background:var(--accent);border-color:var(--accent);color:var(--on-accent)}
.trail .here .dot{box-shadow:0 0 0 5px color-mix(in srgb,var(--sun-mark) 35%,transparent)}
.trail .i{inline-size:1.1rem;block-size:1.1rem}
h2.ask{font-size:var(--t-2xl);margin-block-end:var(--s5)}
.doors{list-style:none;padding:0;display:grid;gap:var(--s4);grid-template-columns:repeat(auto-fit,minmax(min(100%,15.5rem),1fr));margin-block:0 var(--s7)}
.door{position:relative;display:grid;grid-template-rows:auto auto 1fr auto;gap:var(--s2);padding:var(--s5);border-radius:var(--r-card) var(--r-card) var(--r-card) 6px;
  background:var(--surface);border:1px solid var(--line);min-block-size:12rem}
.door:hover{box-shadow:var(--lift);border-color:var(--accent)}
.door:focus-within{outline:3px solid var(--accent);outline-offset:3px}
.door .ill{display:grid;place-items:center;inline-size:3.5rem;block-size:3.5rem;border-radius:50% 50% 50% 14px;background:var(--teal-tint);color:var(--accent)}
.door .ill .i{inline-size:1.75rem;block-size:1.75rem}
.door:nth-child(even) .ill{background:var(--sun);color:var(--sun-ink)}
.door h3{font-size:var(--t-xl)}
.door h3 a{color:var(--ink);text-decoration:none}
.door h3 a::after{content:"";position:absolute;inset:0;border-radius:inherit}
.door h3 a:focus-visible{outline:none}
.door p{margin:0;color:var(--ink-2)}
.door .go{align-self:end;font-weight:700;color:var(--accent)}
.door:hover .go{text-decoration:underline}
.band{background:var(--teal-tint);border-radius:var(--r-band);padding:clamp(var(--s5),4vw,var(--s7));margin-block-end:var(--s6)}
.band.sun{background:var(--sun)}
.band a:not(.btn){color:var(--accent-2)}
.band h2{font-size:var(--t-xl);margin-block-end:var(--s2)}
.band .row{display:flex;flex-wrap:wrap;gap:var(--s4);align-items:center;justify-content:space-between}
.band .row>div{flex:1 1 20rem}
.band p,.band ul{margin-block-end:0}
.feed{list-style:none;margin:0 0 var(--s4);padding:0;display:grid;gap:var(--s3)}
.feed>li{display:grid;grid-template-columns:auto minmax(0,1fr);gap:var(--s1) var(--s4);align-items:start;background:var(--surface);border-radius:16px;padding:var(--s4) var(--s5);border:1px solid var(--line)}
.feed .ic{display:grid;place-items:center;inline-size:2.75rem;block-size:2.75rem;border-radius:50%;background:var(--teal-tint);color:var(--accent);grid-row:span 4}
.feed :is(h2,h3){font-size:var(--t-l);font-family:var(--sans)}
.feed p{margin:0;color:var(--ink-2)}
.feed .md{color:var(--ink)}
.feed .when{font-size:var(--t-s);color:var(--ink-2)}
h2.day{font-size:var(--t-l);margin-block:var(--s6) var(--s3)}
h2.sec{font-size:var(--t-2xl);margin-block:var(--s7) var(--s4)}
.pagehead{margin-block:var(--s4) var(--s6);max-inline-size:46rem}
.pagehead h1{font-size:var(--t-3xl);margin-block-end:var(--s3)}
.pagehead p{font-size:var(--t-l);color:var(--ink-2);margin:0 0 var(--s2)}
.crumbs ol{list-style:none;display:flex;flex-wrap:wrap;gap:var(--s2);padding:0;margin:0 0 var(--s3);font-size:var(--t-s)}
.crumbs li+li::before{content:"\\203A";margin-inline-end:var(--s2);color:var(--ink-2)}
"""

CATALOG = """
.results{list-style:none;margin:var(--s5) 0 0;padding:0;display:grid;gap:var(--s3);max-inline-size:52rem}
.result{position:relative;display:grid;gap:var(--s2);align-content:start;background:var(--surface);border:1px solid var(--line);border-radius:var(--r-card);padding:var(--s5)}
.result:hover{border-color:var(--accent)}
.result:focus-within{outline:3px solid var(--accent);outline-offset:3px}
.result h3{font-size:var(--t-l);font-family:var(--sans);font-weight:700;overflow-wrap:anywhere}
.result h3 a{color:var(--ink);text-decoration:none}
.result h3 a::after{content:"";position:absolute;inset:0;border-radius:inherit}
.result h3 a:focus-visible{outline:none}
.result p{margin:0;color:var(--ink-2);overflow-wrap:anywhere}
.result .owner{display:flex;gap:var(--s2);align-items:center;font-size:var(--t-s);color:var(--ink)}
.result .top-line{display:flex;flex-wrap:wrap;gap:var(--s2);align-items:center}
.initials{display:grid;place-items:center;inline-size:2rem;block-size:2rem;border-radius:50%;background:var(--sun);color:var(--sun-ink);font-weight:700;font-size:.8rem;flex:none}
.initials.none{background:var(--bg);color:var(--ink-2);border:1px dashed var(--field)}
.pager{display:flex;flex-wrap:wrap;gap:var(--s3);align-items:center;margin-block:var(--s6) 0}
.pager .hint{margin:0}
.itemhero{background:var(--teal-tint);border-radius:var(--r-band);padding:clamp(var(--s5),4vw,var(--s7));margin-block:var(--s4) var(--s6);display:grid;gap:var(--s4)}
@container (min-width:56rem){.itemhero{grid-template-columns:minmax(0,1fr) minmax(15rem,auto);align-items:end}}
.itemhero h1{font-size:var(--t-3xl);overflow-wrap:anywhere;margin-block:var(--s2)}
.itemhero .lede{font-size:var(--t-l);margin:0;max-inline-size:40rem}
.itemhero a:not(.btn){color:var(--accent-2)}
.askowner{background:var(--surface);border-radius:var(--r-card);padding:var(--s4) var(--s5);display:grid;gap:var(--s2);min-inline-size:0}
.askowner p{margin:0}
.actions{display:flex;flex-wrap:wrap;gap:var(--s2);align-items:center;margin-block:var(--s4)}
.facts{display:grid;grid-template-columns:max-content minmax(0,1fr);gap:var(--s2) var(--s5);margin:0}
.facts dt{font-weight:700}
.facts dd{margin:0;min-inline-size:0;overflow-wrap:anywhere}
.facts ul{margin:0;padding-inline-start:1.2em}
@container (max-width:30rem){.facts{grid-template-columns:minmax(0,1fr)}.facts dd{margin-block-end:var(--s2)}}
.reader{max-inline-size:50rem}
.card{background:var(--surface);border:1px solid var(--line);border-radius:var(--r-card);padding:clamp(var(--s4),3.5vw,var(--s6));margin-block-end:var(--s5)}
.card>h2{font-size:var(--t-xl);margin-block-end:var(--s3)}
.quote-note{display:flex;gap:var(--s2);align-items:flex-start;background:var(--bg);border-radius:12px;padding:var(--s3) var(--s4);font-size:var(--t-s);color:var(--ink-2)}
.quote-note .i{color:var(--accent);margin-block-start:.1rem}
details.raw summary{cursor:pointer;font-weight:700;color:var(--accent);min-block-size:44px;display:flex;align-items:center}
"""

MARKDOWN = """
.md{overflow-wrap:anywhere}
.md>*:last-child{margin-block-end:0}
.md :is(h2,h3,h4,h5,h6){margin-block:var(--s6) var(--s3)}
.md>:is(h2,h3,h4,h5,h6):first-child{margin-block-start:0}
.md h2{font-size:var(--t-xl)}.md h3{font-size:var(--t-l)}.md h4{font-size:var(--t-m)}.md h5,.md h6{font-size:var(--t-m);font-family:var(--sans)}
.md ul,.md ol{padding-inline-start:1.35em}
.md li{margin-block-end:var(--s2)}
.md li>:is(ul,ol){margin-block:var(--s2) 0}
.md li::marker{color:var(--accent)}
.md :not(pre)>code{background:var(--teal-tint);padding:.1em .4em;border-radius:6px}
.md pre,pre.exact{background:var(--ink);color:var(--bg);border-radius:14px;padding:var(--s4) var(--s5);overflow-x:auto;white-space:pre;overflow-wrap:normal;line-height:1.55;margin:0}
.md blockquote{margin-inline:0;padding:var(--s3) var(--s5);background:var(--sun);border-radius:4px 16px 16px 16px}
.md blockquote>:last-child{margin:0}
.md blockquote a{color:var(--accent-2)}
.md hr{border:0;block-size:6px;inline-size:4rem;border-radius:3px;background:var(--line);margin:var(--s6) 0}
.table-wrap{overflow-x:auto;max-inline-size:100%;margin-block-end:var(--s4);border-radius:12px;border:1px solid var(--line)}
.table-wrap.code{border:0;border-radius:14px}
.md table,table.list{border-collapse:collapse;min-inline-size:100%;margin:0}
.md th,.md td,table.list th,table.list td{text-align:start;vertical-align:top;padding:var(--s2) var(--s4);border-block-end:1px solid var(--line);overflow-wrap:normal;min-inline-size:8ch}
.md thead th,table.list thead th{background:var(--bg);font-weight:700}
.md tbody tr:last-child td,table.list tbody tr:last-child td{border-block-end:0}
table.list caption{text-align:start;font-weight:700;padding:var(--s3) var(--s4)}
.img-alt{font-style:italic;color:var(--ink-2)}
.copybar{display:flex;flex-wrap:wrap;gap:var(--s2);align-items:center;margin-block:var(--s2) var(--s4)}
"""

FLOWS = """
.progress{display:flex;flex-wrap:wrap;gap:var(--s3);align-items:center;margin-block:0 var(--s6)}
.path{list-style:none;margin:0;padding:0;counter-reset:step;max-inline-size:52rem}
.path>li{counter-increment:step;display:grid;grid-template-columns:3rem minmax(0,1fr);gap:0 var(--s4);position:relative;padding-block-end:var(--s5)}
.path>li::before{content:"";position:absolute;inset-inline-start:calc(1.5rem - 1.5px);inset-block:3rem 0;border-inline-start:3px dashed var(--sun-mark)}
.path>li:last-child::before{display:none}
.path .bead{display:grid;place-items:center;inline-size:3rem;block-size:3rem;border-radius:50%;border:3px solid var(--sun-mark);background:var(--surface);color:var(--sun-ink);font:700 var(--t-l)/1 var(--round);position:relative;z-index:1}
.path .bead::before{content:counter(step)}
.path li.done .bead{background:var(--accent);border-color:var(--accent);color:var(--on-accent)}
.path li.done .bead::before{content:"\\2713"}
.path li.here .bead{box-shadow:0 0 0 6px color-mix(in srgb,var(--sun-mark) 30%,transparent)}
.path .card{margin:0}
.path li.here .card{border:2px solid var(--sun-mark)}
.path h2{font-size:var(--t-xl);margin-block-end:var(--s2)}
.path .meta{display:flex;flex-wrap:wrap;gap:var(--s2);align-items:center;margin-block-end:var(--s3)}
.path .donewhen{color:var(--ink-2);font-size:var(--t-s);margin-block-end:var(--s3)}
.did{display:inline-flex;gap:.6rem;align-items:center;padding-block:.4rem;padding-inline:.7rem 1rem;border-radius:var(--r-pill);border:2px solid var(--line);cursor:pointer;min-block-size:44px;font-weight:600;margin-block-start:var(--s3)}
.did:has(input:checked){border-color:var(--accent);background:var(--teal-tint)}
.did:has(input:focus-visible){outline:3px solid var(--accent);outline-offset:2px}
.did input{inline-size:1.25rem;block-size:1.25rem;accent-color:var(--accent);margin:0}
.choose ul{list-style:none;display:flex;flex-wrap:wrap;gap:var(--s2);padding:0;margin:0 0 var(--s6)}
.tool{scroll-margin-block-start:var(--s4)}
.tool>header{display:grid;grid-template-columns:auto minmax(0,1fr);gap:var(--s4);align-items:center;margin-block-end:var(--s4)}
.tool .ill{display:grid;place-items:center;inline-size:3rem;block-size:3rem;border-radius:50%;background:var(--teal-tint);color:var(--accent)}
.tool h2{font-size:var(--t-xl)}
.promises{list-style:none;padding:0;display:grid;gap:var(--s4);grid-template-columns:repeat(auto-fit,minmax(min(100%,20rem),1fr))}
.promise{display:grid;gap:var(--s3);align-content:start;justify-items:start;background:var(--surface);border:1px solid var(--line);border-radius:var(--r-card);padding:var(--s5)}
.promise.open{border:2px solid var(--sun-mark)}
.promise h2{font-size:var(--t-xl)}
.promise p{margin:0;color:var(--ink-2)}
.statusline{display:flex;flex-wrap:wrap;gap:var(--s2) var(--s4);align-items:center;margin-block:0 var(--s3)}
.version{display:flex;gap:.4rem;align-items:center;color:var(--ink-2);font-size:var(--t-s);margin-block-end:var(--s4)}
.changed{background:var(--sun);border-radius:16px;padding:var(--s3) var(--s5);margin-block-end:var(--s5)}
.changed p{margin:0}
.confirm{background:var(--sun);border-radius:var(--r-band);padding:clamp(var(--s5),4vw,var(--s6));display:grid;gap:var(--s3);justify-items:start;margin-block:var(--s6) 0;scroll-margin-block-start:var(--s4)}
.confirm h2{font-size:var(--t-xl)}
.confirm p{margin:0}
.confirmed{background:var(--teal-tint);border-radius:var(--r-band);padding:clamp(var(--s5),4vw,var(--s6));display:grid;grid-template-columns:auto minmax(0,1fr);gap:var(--s4);align-items:center;margin-block:var(--s4) var(--s6)}
.confirmed.end{margin-block:var(--s6) 0}
.confirmed>div{min-inline-size:0;overflow-wrap:anywhere}
.confirmed>.next{grid-column:1/-1}
.confirmed .big{display:grid;place-items:center;inline-size:4rem;block-size:4rem;border-radius:50%;background:var(--accent);color:var(--on-accent)}
.confirmed .big .i{inline-size:2rem;block-size:2rem}
.confirmed p{margin:0}
.confirmed .title{font:700 var(--t-xl)/1.2 var(--round)}
.confirmed a:not(.btn){color:var(--accent-2)}
.prevnext{display:flex;flex-wrap:wrap;justify-content:space-between;gap:var(--s3);margin-block-start:var(--s6)}
.qa{display:grid;gap:var(--s3);max-inline-size:52rem;margin-block-end:var(--s6)}
.qa details{background:var(--surface);border:1px solid var(--line);border-radius:16px;scroll-margin-block-start:var(--s4)}
.qa summary{cursor:pointer;list-style:none;display:grid;grid-template-columns:auto minmax(0,1fr) auto;gap:var(--s3);align-items:center;padding:var(--s4) var(--s5);min-block-size:44px;border-radius:16px}
.qa summary::-webkit-details-marker{display:none}
.qa summary h2,.qa summary h3{font:700 var(--t-l)/1.3 var(--sans)}
.qa summary .ico{color:var(--accent)}
.qa summary::after{content:"+";font:700 1.5rem/1 var(--round);color:var(--accent)}
.qa details[open] summary::after{content:"\\2212"}
.qa .answer{padding-block:0 var(--s4);padding-inline:calc(var(--s5) + 1.25rem + var(--s3)) var(--s5)}
.qa h2.topic{font-size:var(--t-xl);margin-block:var(--s5) 0}
.toc ul{columns:18rem;padding-inline-start:1.2em}
.state{display:grid;justify-items:center;text-align:center;gap:var(--s3);padding:var(--s7) var(--s4);max-inline-size:40rem;margin-inline:auto}
.state .halo{display:grid;place-items:center;inline-size:6rem;block-size:6rem;border-radius:50%;background:var(--teal-tint);color:var(--accent)}
.state .halo .i{inline-size:2.75rem;block-size:2.75rem}
.state.err .halo{background:var(--sun);color:var(--danger)}
.state h1,.state h2{font-size:var(--t-2xl)}
.state p{margin:0;color:var(--ink-2)}
.state ul{text-align:start;color:var(--ink-2)}
.state .next{display:flex;flex-wrap:wrap;gap:var(--s2);justify-content:center;margin-block-start:var(--s3)}
.signin{display:grid;gap:var(--s6);align-items:center;padding-block:var(--s4)}
@container (min-width:56rem){.signin{grid-template-columns:1fr 1fr}}
.signin .scene{background:var(--surface);border:1px solid var(--line);border-radius:var(--r-band);aspect-ratio:4/3;display:grid;place-items:center;position:relative;overflow:hidden}
.signin .scene .mark{inline-size:min(14rem,45%);block-size:auto;position:relative;z-index:1}
.signin .scene::after{content:"";position:absolute;inset-block-end:-42%;inset-inline:10%;block-size:60%;border-radius:50%;background:var(--sun);z-index:0}
.signin h1{font-size:var(--t-3xl);margin-block-end:var(--s3)}
.signin p{margin-block-end:var(--s4)}
.hub{list-style:none;padding:0;display:grid;gap:var(--s4);grid-template-columns:repeat(auto-fit,minmax(min(100%,20rem),1fr))}
.summary{list-style:none;padding:0;display:grid;gap:var(--s4);grid-template-columns:repeat(auto-fit,minmax(min(100%,18rem),1fr));margin-block-end:var(--s6)}
.summary .card{margin:0;display:grid;gap:var(--s2);align-content:start}
.summary .card h2{font-size:var(--t-l);font-family:var(--sans)}
.summary p{margin:0}
.big-n{font:700 var(--t-2xl)/1 var(--round)}
.state h3{font-size:var(--t-l);margin-block:var(--s5) var(--s2)}
.find{display:block;margin-block:var(--s4) var(--s5);max-inline-size:44rem}
.find label{display:block;font-weight:700;margin-block-end:var(--s2)}
.tags{display:flex;flex-wrap:wrap;gap:var(--s2);align-items:center;margin-block:0 var(--s3)}
.mono{font-family:var(--mono)}
.intro,.step{min-inline-size:0}
.mine{margin-block-start:var(--s7)}
.stuck{max-inline-size:52rem}
.qa .answer>.meta{margin-block-start:var(--s3)}
p>.ico.i:first-child{vertical-align:-.25em;margin-inline-end:.4rem}
.headsearch input[type=search],.bigsearch input[type=search]{flex:1 1 0;inline-size:0;min-inline-size:0}
.headsearch{min-inline-size:0}
.headsearch .btn,.bigsearch .btn{flex:none;border-radius:var(--r-pill)}
.headsearch form{padding:.2rem;padding-inline-start:.9rem}
p.ask{display:flex;gap:var(--s2);align-items:center;margin:0;font-weight:600}
@media (max-width:48rem){.headsearch{display:none}}
.trail .dot .ico{display:none;inline-size:1.1rem;block-size:1.1rem}
.trail .done .dot .n{display:none}
.trail .done .dot .ico{display:block}
.prevnext p{margin:0;max-inline-size:24rem}
.prevnext .next{margin-inline-start:auto;text-align:end}
.prevnext .meta{display:block;color:var(--ink-2);font-size:var(--t-s)}
.band ul+p{margin-block-start:var(--s4)}
.band ul{padding-inline-start:1.25rem}
.changed,.reader~.confirm,.reader~.confirmed,.reader~.prevnext{max-inline-size:50rem}
.result{padding:var(--s4) var(--s5);gap:var(--s1)}
.result .tags{display:flex;flex-wrap:wrap;gap:var(--s2);margin-block:var(--s1)}
.result .meta{font-size:var(--t-s)}
.result .meta strong{color:var(--ink);font-weight:600}
.result.best{border:2px solid var(--accent)}
:is(td,th) .code{display:block;font-size:var(--t-s);color:var(--ink-2)}
.result{grid-template-columns:auto minmax(0,1fr);align-items:center;column-gap:var(--s3)}
.result>p:not(.tags){grid-column:1/-1}
.result>.tags{margin:0}
.week{container-type:inline-size}
@container (max-width:26rem){
  .trail{grid-template-columns:minmax(0,1fr);gap:var(--s2)}
  .trail li{justify-items:start;text-align:start}
  .trail a{grid-auto-flow:column;justify-content:start;align-items:center;gap:var(--s3)}
  .trail li+li::before{inset-inline:calc(1.125rem - 1.5px) auto;inset-block:calc(-1 * var(--s2)) auto;block-size:var(--s2);border-block-start:0;border-inline-start:3px dashed var(--sun-mark)}
}
.itemhero~section>h2{font-size:var(--t-xl);margin-block:var(--s6) var(--s3)}
.copyrow label{flex-basis:100%;font-weight:700}
.copyrow+h2{margin-block-start:var(--s6)}
.itemhero~section{max-inline-size:46rem}
.say{background:var(--surface);border:2px solid var(--field);border-radius:var(--r-btn);padding:var(--s3) var(--s4);margin-block:0 var(--s2);overflow-wrap:anywhere;-webkit-user-select:all;user-select:all}
.pagehead p.meta{font-size:var(--t-s)}
.changed{display:flex;gap:var(--s3);align-items:flex-start}
.changed>.i{color:var(--sun-ink);margin-block-start:.2rem}
"""

ADMIN = """
.adminnav{display:flex;flex-wrap:wrap;gap:var(--s2);margin-block-end:var(--s6)}
.section{background:var(--surface);border:1px solid var(--line);border-radius:var(--r-band);padding:clamp(var(--s4),3.5vw,var(--s6));margin-block-end:var(--s6)}
.section>h2{display:flex;gap:var(--s3);align-items:center;font-size:var(--t-2xl);margin-block-end:var(--s2)}
.section>h2 .i{inline-size:1.75rem;block-size:1.75rem;color:var(--accent)}
.proposal{border:1px solid var(--line);border-radius:var(--r-card);padding:var(--s5);margin-block-start:var(--s4)}
.proposal h3{font-size:var(--t-xl);font-family:var(--sans)}
.proposal .verdictline{display:flex;flex-wrap:wrap;gap:var(--s2);align-items:center;margin-block:var(--s2)}
.proposal h4{font-size:var(--t-m);font-family:var(--sans);margin-block:var(--s4) var(--s2)}
.proposal pre.exact{max-block-size:15rem}
.asking{background:var(--sun);border-radius:var(--r-btn);padding:var(--s3) var(--s4)}
.asking strong{flex-basis:100%}
.once{background:var(--sun);border-radius:var(--r-card);padding:var(--s5);margin-block:var(--s4);display:grid;gap:var(--s3)}
.once p{margin:0;font-weight:700;color:var(--sun-ink);display:flex;gap:var(--s2);align-items:center}
.ro{color:var(--ink-2);font-style:italic;font-size:var(--t-s)}
table.cards{border-collapse:collapse;inline-size:100%;margin-block-start:var(--s4)}
table.cards caption{text-align:start;font-weight:700;padding-block-end:var(--s2)}
table.cards th,table.cards td{text-align:start;padding:var(--s3);border-block-end:1px solid var(--line);vertical-align:middle}
table.cards thead th{font-size:var(--t-s);color:var(--ink-2)}
@container (max-width:44rem){
  table.cards thead{position:absolute;inline-size:1px;block-size:1px;overflow:hidden;clip-path:inset(50%)}
  table.cards,table.cards tbody,table.cards tr,table.cards td{display:block}
  table.cards tr{border:1px solid var(--line);border-radius:16px;padding:var(--s3) var(--s4);margin-block-end:var(--s3)}
  table.cards td{border:0;padding:.2rem 0;display:grid;grid-template-columns:8rem minmax(0,1fr);gap:var(--s3)}
  table.cards td::before{content:attr(data-label);color:var(--ink-2);font-size:var(--t-s)}
}
"""

MEDIA = """
@media (prefers-reduced-motion:no-preference){
  .door{transition:box-shadow .2s cubic-bezier(.16,1,.3,1),border-color .2s}
  .confirmed .big{transition:transform .35s cubic-bezier(.16,1,.3,1),opacity .35s}
  @starting-style{.confirmed .big{transform:scale(.6);opacity:0}}
}
@media (forced-colors:active){
  .btn,.door,.result,.chip,.nav a,.filters a,.card,.promise,.qa details,.theme button{border:2px solid CanvasText}
  .nav a[aria-current=page],.nav a[aria-current=true],.filters a[aria-current=true],.theme button[aria-pressed=true]{border-width:4px}
  .path .bead,.trail .dot{border-color:CanvasText}
}
@media print{
  :root,:root[data-theme]{color-scheme:light}
  header,footer,.skip,.headsearch,.theme,.btn,.copybar,.copied,.prevnext,.did,form.confirm,.crumbs{display:none!important}
  body{background:#fff;color:#000;font-size:11pt}
  .print-only{display:block}
  .card,.band,.confirmed,.changed,.promise,.qa details{border:1px solid #000;background:#fff;break-inside:avoid}
  .md pre,pre.exact{background:#fff;color:#000;border:1px solid #000;white-space:pre-wrap}
  .md a[href^="http"]::after{content:" (" attr(href) ")";font-size:.85em}
  main{padding:0}
}
"""


def stylesheet() -> str:
    """The whole stylesheet: tokens, type, base, frame, controls and every component."""
    parts = (tokens_css(), TYPE, BASE, FRAME, CONTROLS, HOME, CATALOG, MARKDOWN, FLOWS, ADMIN, MEDIA)
    return "".join(part.strip() + "\n" for part in parts)


STYLE = stylesheet()
