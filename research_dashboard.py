"""Render a self-contained offline HTML performance report, without JavaScript."""
import argparse
import html
import json
from pathlib import Path

def render(report):
    esc=lambda v:html.escape(str(v),quote=True)
    e=report.get("evaluation")
    rows=[]
    if e:
        for name,metrics in e["paired"]["metrics"].items():
            rows.append("<tr><td>"+esc(name)+"</td>"+"".join("<td>"+esc(f"{metrics[k]:.6f}")+"</td>" for k in ("accuracy","log_loss","brier"))+"</tr>")
    counts="".join("<p>"+esc(k)+": <b>"+esc(report[k])+"</b></p>" for k in ("training_n","evaluation_n","ties","overlaps") if k in report)
    state=esc(e["status"] if e else "No paired outcomes")
    return """<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>EO v3 research</title><style>body{font:16px system-ui;background:#f4f6fa;color:#17263b;margin:40px auto;padding:20px;max-width:900px}section{background:white;padding:24px;border-radius:12px;margin:20px 0}table{border-collapse:collapse;width:100%}td,th{padding:12px;border-bottom:1px solid #ddd;text-align:left}small{color:#475569}</style><h1>EO Broker v3 — Offline research</h1><p>Exploratory only. No deployment or live execution authorized.</p><section><h2>Coverage</h2>"""+counts+"""</section><section><h2>Paired model metrics</h2><table><thead><tr><th>Model</th><th>Accuracy</th><th>Log loss</th><th>Brier</th></tr></thead><tbody>"""+ "".join(rows)+"""</tbody></table><p>Statistical status: """+state+"""</p></section><small>Historical replay; not independently verified live evidence.</small></html>"""

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("report")
    p.add_argument("output")
    a=p.parse_args()
    with Path(a.output).open("x",encoding="utf-8") as f:
        f.write(render(json.loads(Path(a.report).read_text())))

if __name__=="__main__": main()
