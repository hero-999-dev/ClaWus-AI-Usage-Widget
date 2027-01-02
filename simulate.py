"""Show the popup with 0 to 12 subscriptions: writes simulation/index.html and its pictures.

Uses made-up readings and services; settings, tray and network are not touched. Run: python simulate.py
"""
import datetime
import json
import sys
import time
from pathlib import Path

import tkinter as tk
from PIL import ImageGrab

import widget

OUT = Path(__file__).parent / 'simulation'
CURSOR = dict(h5='Auto', week='API', month='Total')          # its three rows are all monthly
COPILOT = dict(h5='Premium', week='Chat', month='Code')      # so are these; only the first has a limit
# The rows of the newer services, as their own answers give them: slot -> (percent, hours to the reset, what its name needs)
NEWER = dict(
    opencode=dict(h5=(44, 2, {}), week=(63, 90, {}), month=(31, 400, {})),
    hermes=dict(h5=(17, 9, dict(label='Day', period='day')), week=(52, 60, {}), month=(36, 300, {})),
    grok=dict(month=(20, 500, {})),
    glm=dict(h5=(67, 1, {}), week=(48, 100, {}), month=(9, 450, dict(label='MCP', period='month'))),
    kimi=dict(h5=(26, 4, {}), week=(83, 30, {})),
    minimax=dict(h5=(5, 4, {}), week=(14, 120, {})))
USED = [(38, 59, 29), (12, 92, 10), (22, 71, 45), (8, 34, 74), (55, 18, 91)]


def fake(key, _s, _nu, now_l, remote=None):
    if key in NEWER:
        return {w: dict(pct=NEWER[key][w][0], reset_l=now_l + datetime.timedelta(hours=NEWER[key][w][1]), used=None, limit=1)
                if w in NEWER[key] else dict(na=True, pct=None, note=None) for w, _ in widget.WINDOWS}
    values = USED[list(widget.SERVICES).index(key) % len(USED)]
    hours = dict(h5=3, week=77, month=210) if key not in ('cursor', 'copilot') else dict.fromkeys(CURSOR, 210)
    if key == 'copilot':
        none = dict(na=True, pct=None, note='unlimited')
        return dict(h5=dict(pct=29, count=(58, 200), reset_l=now_l + datetime.timedelta(hours=210)), week=none, month=none)
    return {w: dict(pct=p, reset_l=now_l + datetime.timedelta(hours=hours[w]), used=None, limit=1)
            for (w, _), p in zip(widget.WINDOWS, values)}


def main(counts=range(0, 13)):
    app_class = widget.App
    app_class._start_tray = app_class._start_loops = lambda self: None
    app_class._rescan = lambda self, force=False: None
    widget.save_cfg = lambda _s: True
    widget.compute_service = fake
    tk.Tk.mainloop = lambda self, n=0: None
    app = app_class()
    app._remote = {k: {} for k in widget.SERVICES}
    for key, rows in (('cursor', CURSOR), ('copilot', COPILOT)):
        app._remote[key] = {w: dict(label=name, period='month') for w, name in rows.items()}
    app._remote['copilot']['h5']['pct'] = 29             # a row that is not weekly or 5-hourly needs a reading
    for key, rows in NEWER.items():
        app._remote[key] = {w: dict(rows[w][2], pct=rows[w][0]) if w in rows else {'na': True} for w, _ in widget.WINDOWS}
    app._show()
    OUT.mkdir(exist_ok=True)
    sizes = {}
    for n in counts:
        for i, key in enumerate(widget.SERVICES):
            app.S['services'][key].update(enabled=i < n, mode='auto')
        app._relayout()
        app._recompute()
        for style in widget.STYLES:
            for show in ('used', 'left'):
                app._sv.set(style)
                app._on_style()
                app._lv.set(show == 'left')
                app._on_show()
                app._root.update()
                time.sleep(.25)
                app._root.update()
                p = app._pop
                x, y, w, h = p.winfo_rootx(), p.winfo_rooty(), p.winfo_width(), p.winfo_height()
                ImageGrab.grab((x, y, x + w, y + h)).save(OUT / f'{n}-{style}-{show}.png')
                sizes.setdefault(n, {})[style] = (w, h, app._panel.winfo_reqwidth())
    app._root.destroy()
    (OUT / 'index.html').write_text(PAGE.replace('MAX', str(max(counts))), encoding='utf-8')
    print(json.dumps(sizes))


PAGE = """<!doctype html><html lang="tr"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>ClaWus simülasyonu</title>
<style>
body{margin:0;background:#0b1020;color:#e8edf5;font:16px 'Segoe UI',sans-serif;height:100vh;display:flex;flex-direction:column}
form{display:flex;flex-wrap:wrap;gap:24px;align-items:center;padding:16px 24px;background:#1e293b}
input[type=range]{width:min(420px,60vw);accent-color:#fa520f}
output{font-weight:700;font-size:22px;display:inline-block;min-width:2ch}
main{flex:1;display:flex;align-items:flex-end;justify-content:flex-end;overflow:auto}
img{display:block;max-width:100%}
</style>
<form>
<label>Abonelik sayısı <input id="n" type="range" min="0" max="MAX" value="5"> <output id="o">5</output></label>
<label>Stil <select id="s"><option>Classic<option>Pixel</select></label>
<label>Limit <select id="l"><option value="used">Harcanan<option value="left">Kalan</select></label>
</form>
<main id="m"></main>
<script>
const $=id=>document.getElementById(id)
const pics={}   // every picture is loaded and decoded up front, so a change only swaps it in
function pic(name){
  if(!pics[name]){const i=pics[name]=new Image();i.decoding='sync';i.alt='ClaWus penceresi';i.src=name+'.png';i.decode().catch(()=>{})}
  return pics[name]
}
function draw(){$('o').value=$('n').value;$('m').replaceChildren(pic($('n').value+'-'+$('s').value+'-'+$('l').value))}
for(let n=0;n<=MAX;n++)for(const s of ['Classic','Pixel'])for(const l of ['used','left'])pic(n+'-'+s+'-'+l)
document.querySelector('form').addEventListener('input',draw);draw()
</script></html>
"""

if __name__ == '__main__':
    main()
