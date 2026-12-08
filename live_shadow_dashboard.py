"""Render a private static HTML dashboard from a live report JSON snapshot."""
import argparse
import html
import json
from pathlib import Path

def render(report):
    esc=lambda x:html.escape(str(x),quote=True)
    parts=["<!doctype html><html lang='en'><meta charset='utf-8'><meta name='viewport' content='width=device-width'><title>EO v3 forward research</title>",
        "<style>body{font:16px system-ui;max-width:960px;margin:32px auto;padding:16px;color:#17263b;background:#f4f6fa}section{background:white;padding:20px;margin:20px 0;border-radius:10px;overflow:auto}td,th{padding:9px;text-align:left;border-bottom:1px solid #ddd}table{width:100%;border-collapse:collapse}code{overflow-wrap:anywhere}</style>",
        "<h1>EO v3 — Forward research</h1><p>No deployment authorized. Sampled prices, not broker settlement. Overlapping descriptive outcomes are not independent.</p>"]
    for pair in report["pairs"]:
        parts.append("<section><h2>"+esc(pair["horizon"]//60)+"-minute horizon</h2>")
        for name,identifier in zip(("First model","Second model"),pair["artifacts"]):
            parts.append("<p>"+name+": <code>"+esc(identifier)+"</code></p>")
        parts.append("<p>"+esc(", ".join(f"{k}: {v}" for k,v in sorted(pair["counts"].items())))+"</p>")
        e=pair.get("evaluation")
        for title,metrics in (("All eligible paired windows (descriptive)",pair.get("descriptive_metrics")),("Non-overlapping windows",e["paired"]["metrics"] if e else None)):
            parts.append("<h3>"+title+"</h3>")
            if not metrics:
                parts.append("<p>No eligible outcomes.</p>")
                continue
            parts.append("<table><tr><th>Model</th><th>Accuracy</th><th>Log loss</th><th>Brier</th></tr>")
            for name,m in metrics.items():
                parts.append("<tr><td>"+esc(name)+"</td>"+"".join("<td>"+esc(f"{m[k]:.6f}")+"</td>" for k in ("accuracy","log_loss","brier"))+"</tr>")
            parts.append("</table>")
        if e:
            parts.append("<p>Statistical status: "+esc(e["status"])+"; UTC blocks: "+esc(e["observed_blocks"])+"</p>")
            for name,v in (e.get("intervals") or {}).items():
                parts.append("<p>"+esc(name)+": "+esc(f"{v['estimate']:.6f} [{v['lower']:.6f}, {v['upper']:.6f}]")+"</p>")
        parts.append("</section>")
    return "".join(parts)+"</html>"

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("report")
    p.add_argument("output")
    a=p.parse_args()
    with Path(a.output).open("x",encoding="utf-8") as f:
        f.write(render(json.loads(Path(a.report).read_text())))

if __name__=="__main__": main()
