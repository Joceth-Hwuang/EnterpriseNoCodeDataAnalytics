"""Generate docs/olist-workflow.svg — presentation workflow diagram (1920x1080).

Run:  python docs/make_workflow_svg.py [output.svg]
"""
import sys
from pathlib import Path
from xml.sax.saxutils import escape

OUT = sys.argv[1] if len(sys.argv) > 1 else str(Path(__file__).with_name("olist-workflow.svg"))
W, H = 1920, 1080
FONT = "Segoe UI, Helvetica Neue, Arial, DejaVu Sans, sans-serif"

C = {
    "ink": "#0f172a", "muted": "#475569", "bg": "#f8fafc", "panel": "#ffffff", "panel_stroke": "#cbd5e1",
    "head": "#0f2a4a",
    "ai_f": "#e8f0fe", "ai_s": "#2b6cb0", "ai_t": "#1e3a8a",
    "tool_f": "#e6f7f4", "tool_s": "#0f766e", "tool_t": "#134e4a",
    "data_f": "#f1f5f9", "data_s": "#64748b", "data_t": "#1e293b",
    "out_f": "#ecfdf3", "out_s": "#15803d", "out_t": "#14532d",
    "gate_f": "#fde68a", "gate_s": "#b45309", "gate_t": "#78350f",
    "arrow": "#334155",
}
KIND = {"ai": ("ai_f", "ai_s", "ai_t"), "tool": ("tool_f", "tool_s", "tool_t"),
        "data": ("data_f", "data_s", "data_t"), "out": ("out_f", "out_s", "out_t"),
        "gate": ("gate_f", "gate_s", "gate_t")}

el = []
USED_COLORS = set()


def add(s):
    el.append(s)


def text(x, y, s, size=18, weight="normal", anchor="start", fill=None, italic=False, spacing=None, rotate=None):
    style = ' font-style="italic"' if italic else ""
    ls = f' letter-spacing="{spacing}"' if spacing else ""
    rot = f' transform="rotate({rotate} {x} {y})"' if rotate is not None else ""
    add(f'<text x="{x}" y="{y}" font-size="{size}" font-weight="{weight}" text-anchor="{anchor}" '
        f'fill="{fill or C["ink"]}"{style}{ls}{rot}>{escape(s)}</text>')


def rect(x, y, w, h, fill, stroke, rx=14, sw=2, dash=None, extra=""):
    d = f' stroke-dasharray="{dash}"' if dash else ""
    add(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{rx}" fill="{fill}" stroke="{stroke}" '
        f'stroke-width="{sw}"{d}{extra}/>')


def box(x, y, w, h, kind, title, lines=(), tsize=22, lsize=18, align="middle", pad=22, dash=None, sw=2.5):
    f, s, t = (C[k] for k in KIND[kind])
    rect(x, y, w, h, f, s, sw=sw, dash=dash)
    n = len(lines)
    block = tsize + n * (lsize + 7)
    y0 = y + (h - block) / 2 + tsize * 0.82
    tx = x + w / 2 if align == "middle" else x + pad
    text(tx, y0, title, tsize, "bold", align, t if kind != "data" else C["ink"])
    for i, ln in enumerate(lines):
        w_, col = "normal", C["ink"]
        if isinstance(ln, tuple):
            ln, w_, col = ln
        text(tx, y0 + (i + 1) * (lsize + 7), ln, lsize, w_, align, col)


def arrow(pts, color=None, sw=3, dash=None, head="ah"):
    color = color or C["arrow"]
    d = " ".join(f"{'M' if i == 0 else 'L'}{x},{y}" for i, (x, y) in enumerate(pts))
    da = f' stroke-dasharray="{dash}"' if dash else ""
    USED_COLORS.add(color)
    mk = f' marker-end="url(#{head}_{color[1:]})"' if head else ""
    add(f'<path d="{d}" fill="none" stroke="{color}" stroke-width="{sw}" stroke-linejoin="round"{da}{mk}/>')


def cylinder(x, y, w, h, title, lines=(), tsize=21, lsize=18):
    f, s = C["data_f"], C["data_s"]
    ry = 13
    add(f'<path d="M{x},{y + ry} L{x},{y + h - ry} A{w / 2},{ry} 0 0 0 {x + w},{y + h - ry} L{x + w},{y + ry}" '
        f'fill="{f}" stroke="{s}" stroke-width="2.5"/>')
    add(f'<ellipse cx="{x + w / 2}" cy="{y + ry}" rx="{w / 2}" ry="{ry}" fill="#e2e8f0" stroke="{s}" stroke-width="2.5"/>')
    n = len(lines)
    block = tsize + n * (lsize + 7)
    y0 = y + ry + (h - ry - block) / 2 + tsize * 0.82
    text(x + w / 2, y0, title, tsize, "bold", "middle")
    for i, ln in enumerate(lines):
        text(x + w / 2, y0 + (i + 1) * (lsize + 7), ln, lsize, "normal", "middle")


def panel(x, y, w, h, num, title):
    rect(x, y, w, h, C["panel"], C["panel_stroke"], rx=18, sw=2)
    add(f'<path d="M{x},{y + 18} A18,18 0 0 1 {x + 18},{y} L{x + w - 18},{y} A18,18 0 0 1 {x + w},{y + 18} '
        f'L{x + w},{y + 56} L{x},{y + 56} Z" fill="{C["head"]}"/>')
    add(f'<circle cx="{x + 34}" cy="{y + 28}" r="16" fill="#ffffff"/>')
    text(x + 34, y + 35, str(num), 20, "bold", "middle", C["head"])
    text(x + 62, y + 36, title, 22, "bold", "start", "#ffffff", spacing="1.2")


def file_chip(x, y, w, h, label):
    rect(x, y, w, h, C["data_f"], C["data_s"], rx=10, sw=2)
    ix, iy = x + 14, y + 10
    add(f'<path d="M{ix},{iy} L{ix + 16},{iy} L{ix + 24},{iy + 8} L{ix + 24},{iy + h - 20} L{ix},{iy + h - 20} Z" '
        f'fill="#ffffff" stroke="{C["data_s"]}" stroke-width="1.8"/>')
    text(ix + 12, iy + h - 26, "csv", 9, "bold", "middle", C["data_s"])
    text(x + 48, y + h / 2 + 6, label, 18, "600", "start")


def role(x, y, letter, color, name, desc):
    add(f'<circle cx="{x + 20}" cy="{y + 18}" r="20" fill="{color}"/>')
    text(x + 20, y + 25, letter, 19, "bold", "middle", "#ffffff")
    text(x + 54, y + 14, name, 19, "bold", "start", C["ai_t"])
    text(x + 54, y + 39, desc, 18, "normal", "start", C["ink"])


# ---------------------------------------------------------------- canvas
add(f'<rect width="{W}" height="{H}" fill="{C["bg"]}"/>')
text(60, 66, "From Business Question to Approved Report", 42, "bold", "start", C["ink"])
text(60, 103, "Olist seller-funnel capstone · runs locally: Streamlit · LangGraph · Ollama · FastMCP · SQLite",
     20, "normal", "start", C["muted"])

# legend
lx = 1268
for kind, label in (("ai", "AI agent"), ("tool", "Code / tool"), ("data", "Data"), ("out", "Output"), ("gate", "Approval")):
    f, s, _ = (C[k] for k in KIND[kind])
    rect(lx, 86, 22, 22, s, s, rx=5, sw=1)
    text(lx + 30, 104, label, 18, "normal", "start", C["muted"])
    lx += 30 + len(label) * 9.6 + 22

# panels
LX, LW = 40, 420
CX, CW = 490, 920
RX, RW = 1450, 430
PY, PH = 128, 924
panel(LX, PY, LW, PH, 1, "SET UP ONCE")
panel(CX, PY, CW, PH, 2, "WHAT HAPPENS FOR EACH REQUEST")
panel(RX, PY, RW, PH, 3, "OUTPUTS & CHECKS")

# ---------------------------------------------------------------- LEFT: set up once
text(62, 214, "Four Olist CSVs", 20, "bold", "start", C["muted"])
for i, lab in enumerate(("Leads (MQL)", "Closed deals", "Order items", "Orders")):
    file_chip(62 + (i % 2) * 192, 228 + (i // 2) * 60, 182, 50, lab)
arrow([(250, 340), (250, 368)])
cylinder(85, 372, 330, 100, "SQLite reporting layer", ["read-only · one trusted funnel view"], tsize=21, lsize=17)

# definitions
rect(62, 494, 376, 230, "#ffffff", C["data_s"], rx=14, sw=2)
text(82, 528, "Agreed definitions", 21, "bold")
text(82, 566, "Signup rate", 19, "bold", fill=C["ai_t"])
text(82, 592, "lead won within 0–60 days", 18)
text(82, 616, "÷ all qualified leads", 18, fill=C["muted"])
text(82, 654, "Activation rate", 19, "bold", fill=C["out_t"])
text(82, 680, "delivered first order ≤ 30 days", 18)
text(82, 704, "after signing ÷ all signed sellers", 17, fill=C["muted"])

# agent roles
rect(62, 744, 376, 292, "#ffffff", C["ai_s"], rx=14, sw=2)
text(82, 778, "Three agent roles", 21, "bold")
role(80, 796, "C", C["ai_s"], "Coordinator · qwen3:8b", "clarifies, plans, follow-up call")
role(80, 856, "S", C["ai_s"], "SQL agent · qwen3:8b", "drafts one SQLite SELECT")
role(80, 916, "R", C["ai_s"], "Report agent · qwen3:8b", "picks charts, writes findings")
rect(80, 976, 340, 46, "#fffbeb", C["gate_s"], rx=10, sw=2, dash="7 5")
rect(90, 986, 92, 26, C["gate_f"], C["gate_s"], rx=13, sw=1.5)
text(136, 1005, "PLANNED", 14, "bold", "middle", C["gate_t"], spacing="1")
text(192, 1006, "qwen3:4b speed fallback", 17, "normal", "start", C["gate_t"])

# ---------------------------------------------------------------- CENTRE: per request
BX0, BX1 = 610, 1390          # main box span
BW = BX1 - BX0
MID = (BX0 + BX1) / 2

# user + speech bubble
ux, uy = 650, 238
add(f'<circle cx="{ux}" cy="{uy - 14}" r="15" fill="{C["head"]}"/>')
add(f'<path d="M{ux - 26},{uy + 36} Q{ux - 26},{uy + 4} {ux},{uy + 4} Q{ux + 26},{uy + 4} {ux + 26},{uy + 36} Z" fill="{C["head"]}"/>')
text(ux, uy + 62, "Business user", 16, "bold", "middle", C["head"])
bx, by, bw, bh = 712, 192, 678, 92
rect(bx, by, bw, bh, "#ffffff", C["head"], rx=16, sw=2.5)
add(f'<path d="M{bx + 1},{by + 38} L{bx - 16},{by + 50} L{bx + 1},{by + 58}" fill="#ffffff" stroke="{C["head"]}" stroke-width="2.5" stroke-linejoin="round"/>')
add(f'<rect x="{bx + 3}" y="{by + 37}" width="4" height="22" fill="#ffffff"/>')
text(bx + 24, by + 34, "Asks for a report in plain English", 21, "bold", "start", C["head"])
text(bx + 24, by + 68, "“Pull the Q1 seller numbers by channel — who did well?”", 19, "normal", "start",
     C["muted"], italic=True)

# Q&A double arrow
add(f'<path d="M{MID},{290} L{MID},{316}" stroke="{C["arrow"]}" stroke-width="3" marker-start="url(#ahs)" marker-end="url(#ah_{C['arrow'][1:]})"/>')
text(MID + 22, 309, "questions & answers until nothing is guessed", 16, "normal", "start", C["muted"], italic=True)

box(BX0, 320, BW, 72, "ai", "Coordinator clarifies missing requirements",
    ["which year?  ·  what does “did well” mean?  ·  what goes in the download?"], tsize=22, lsize=18)
arrow([(MID, 392), (MID, 412)])
box(BX0, 416, BW, 72, "ai", "Coordinator presents a plain-English plan",
    ["dates · metrics & denominators · channels · downloads · follow-up rule"], tsize=22, lsize=18)
arrow([(MID, 488), (MID, 508)])

# APPROVAL GATE (prominent)
gy, gh = 512, 100
add(f'<path d="M{BX0 + 34},{gy} L{BX1 - 34},{gy} L{BX1},{gy + gh / 2} L{BX1 - 34},{gy + gh} L{BX0 + 34},{gy + gh} '
    f'L{BX0},{gy + gh / 2} Z" fill="{C["gate_f"]}" stroke="{C["gate_s"]}" stroke-width="4"/>')
lkx, lky = BX0 + 72, gy + 28
add(f'<path d="M{lkx - 12},{lky + 16} L{lkx - 12},{lky + 4} A12,12 0 0 1 {lkx + 12},{lky + 4} L{lkx + 12},{lky + 16}" '
    f'fill="none" stroke="{C["gate_t"]}" stroke-width="5"/>')
rect(lkx - 21, lky + 14, 42, 34, C["gate_t"], C["gate_t"], rx=6, sw=1)
add(f'<circle cx="{lkx}" cy="{lky + 29}" r="5" fill="{C["gate_f"]}"/>')
text(MID + 40, gy + 44, "APPROVAL GATE", 31, "bold", "middle", C["gate_t"], spacing="2")
text(MID + 52, gy + 79, "User clicks Run report — no report query runs before this", 19, "600", "middle", C["gate_t"])

# revise loop (left gutter) back to the user
GX = 548
arrow([(BX0, gy + gh / 2), (GX, gy + gh / 2), (GX, 238), (ux - 34, 238)], color=C["gate_s"], sw=3.5)
rect(GX - 17, 330, 34, 196, C["panel"], C["panel"], rx=6, sw=0)
text(GX + 7, 428, "Revise → new plan", 18, "bold", "middle", C["gate_t"], rotate=-90)

# approved
arrow([(MID, gy + gh), (MID, 648)], color=C["out_s"], sw=4)
text(MID + 16, 638, "Approved", 19, "bold", "start", C["out_t"])

# query row
qy, qh = 652, 96
box(BX0, qy, 236, qh, "ai", "SQL agent", ["drafts one SELECT", "over approved fields"], tsize=22, lsize=18)
arrow([(BX0 + 236, qy + qh / 2), (BX0 + 268, qy + qh / 2)])
box(BX0 + 272, qy, 290, qh, "tool", "FastMCP", ["validates SELECT-only,", "then executes"], tsize=22, lsize=18)
arrow([(BX0 + 562, qy + qh / 2), (BX0 + 594, qy + qh / 2)])
cylinder(BX0 + 598, qy, 182, qh, "SQLite", ["read-only"], tsize=21, lsize=18)

arrow([(BX0 + 417, qy + qh), (BX0 + 417, 776)])
text(BX0 + 432, 770, "results", 17, "normal", "start", C["muted"], italic=True)

# inspect
iy, ih = 780, 124
box(BX0, iy, BW, ih, "ai", "Coordinator inspects the results",
    ["Optional loop back to the SQL agent — at most once,",
     "only if the results warrant it and the approved plan covers it.",
     ("A different investigation starts a new request.", "bold", C["gate_t"])], tsize=22, lsize=18)
# conditional loop (dashed) back to the SQL agent
arrow([(BX0, iy + ih / 2), (GX, iy + ih / 2), (GX, qy + qh / 2), (BX0 - 4, qy + qh / 2)],
      color=C["gate_s"], sw=3.5, dash="10 7")
add(f'<circle cx="{GX}" cy="{(iy + ih / 2 + qy + qh / 2) / 2}" r="19" fill="{C["gate_f"]}" stroke="{C["gate_s"]}" stroke-width="2.5"/>')
text(GX, (iy + ih / 2 + qy + qh / 2) / 2 + 7, "≤1", 17, "bold", "middle", C["gate_t"])

arrow([(MID, iy + ih), (MID, 930)])

# report row
ry, rh = 934, 90
box(BX0, ry, 380, rh, "ai", "Report agent", ["chooses charts · writes findings"], tsize=22, lsize=18)
arrow([(BX0 + 380, ry + rh / 2), (BX0 + 412, ry + rh / 2)])
box(BX0 + 416, ry, BW - 416, rh, "tool", "Python renders the report", ["rates · charts · PDF · data files"],
    tsize=22, lsize=18)

# ---------------------------------------------------------------- RIGHT: outputs & checks
# connector from Python to saved results (through the gutter)
GX2 = 1430
arrow([(BX1, ry + rh / 2), (GX2, ry + rh / 2), (GX2, 247), (1466, 247)], color=C["out_s"], sw=4)

sx, sw_ = 1470, 390
box(sx, 200, sw_, 94, "data", "Saved report results", ["one bundle per approved run"], tsize=22, lsize=18)

BUS = 1496
cards = [(322, "Localhost dashboard", ["Streamlit Report view:", "KPIs · charts · findings"], "dash"),
         (460, "Download PDF", ["built on click from", "the saved results"], "pdf"),
         (598, "Download Data", ["one CSV, or a ZIP of CSVs", "(filtered extract labelled)"], "csv")]
arrow([(BUS, 294), (BUS, cards[-1][0] + 60)], color=C["out_s"], sw=3.5, head=None)
for cy, title, lines, icon in cards:
    cx0, cw, ch = 1524, 336, 120
    arrow([(BUS, cy + ch / 2), (cx0 - 4, cy + ch / 2)], color=C["out_s"], sw=3.5)
    rect(cx0, cy, cw, ch, C["out_f"], C["out_s"], sw=2.5)
    ix, iyc = cx0 + 36, cy + ch / 2
    if icon == "dash":
        rect(ix - 22, iyc - 20, 44, 30, "#ffffff", C["out_s"], rx=4, sw=2.5)
        add(f'<path d="M{ix - 13},{iyc + 2} L{ix - 4},{iyc - 8} L{ix + 3},{iyc - 1} L{ix + 13},{iyc - 12}" fill="none" stroke="{C["out_s"]}" stroke-width="2.5"/>')
        add(f'<path d="M{ix},{iyc + 10} L{ix},{iyc + 18} M{ix - 12},{iyc + 19} L{ix + 12},{iyc + 19}" stroke="{C["out_s"]}" stroke-width="2.5"/>')
    else:
        add(f'<path d="M{ix - 16},{iyc - 24} L{ix + 8},{iyc - 24} L{ix + 18},{iyc - 14} L{ix + 18},{iyc + 24} L{ix - 16},{iyc + 24} Z" fill="#ffffff" stroke="{C["out_s"]}" stroke-width="2.5"/>')
        text(ix + 1, iyc + 10, "PDF" if icon == "pdf" else "CSV", 11, "bold", "middle", C["out_t"])
    text(cx0 + 74, cy + 40, title, 21, "bold", "start", C["out_t"])
    for i, ln in enumerate(lines):
        text(cx0 + 74, cy + 70 + i * 25, ln, 18, "normal", "start")

text(1665, 752, "All three use the same query results —", 18, "600", "middle", C["out_t"])
text(1665, 776, "no new query or model call on click", 18, "600", "middle", C["out_t"])

# checks note
rect(1470, 806, 390, 228, "#ffffff", C["muted"], rx=14, sw=2, dash="8 6")
add(f'<circle cx="1500" cy="836" r="15" fill="{C["out_s"]}"/>')
add('<path d="M1492,836 L1498,843 L1509,829" fill="none" stroke="#ffffff" stroke-width="3.5" stroke-linecap="round" stroke-linejoin="round"/>')
text(1526, 843, "Numbers checked", 21, "bold")
for i, (ln, w) in enumerate((("Every agent query is checked against", "normal"),
                             ("a trusted reference query", "normal"),
                             ("Q1 2018 baseline: 3,343 leads,", "normal"),
                             ("373 signups, 60 of 373 activated", "normal"),
                             ("Demo rehearsal: 28/28 checks pass", "600"))):
    text(1490, 880 + i * 30, ln, 18, w, "start", C["ink"] if i < 4 else C["out_t"])

# ---------------------------------------------------------------- write
USED_COLORS.add(C["arrow"])
markers = "".join(
    f'<marker id="ah_{c[1:]}" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="5" markerHeight="5" '
    f'orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="{c}"/></marker>\n' for c in sorted(USED_COLORS))
defs = f"""<defs>
{markers}
<marker id="ahs" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="5" markerHeight="5" orient="auto-start-reverse">
<path d="M0,0 L10,5 L0,10 z" fill="{C["arrow"]}"/></marker>
</defs>"""
svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" '
       f'font-family="{FONT}" role="img" aria-labelledby="t d">\n'
       f'<title id="t">From Business Question to Approved Report</title>\n'
       f'<desc id="d">Olist capstone workflow: set up once (CSVs, SQLite reporting layer, definitions, agent roles); '
       f'per request (plain-English request, clarification, plan, approval gate, SQL agent, FastMCP, read-only SQLite, '
       f'result inspection with at most one follow-up, report agent, Python rendering); outputs (dashboard, PDF and '
       f'data downloads from the same saved results, numbers checked against reference queries).</desc>\n'
       + defs + "\n" + "\n".join(el) + "\n</svg>\n")
open(OUT, "w").write(svg)
print("wrote", OUT, len(svg), "bytes")
