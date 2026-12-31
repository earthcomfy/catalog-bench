"""Embedded fonts, ranked measurements and standalone editorial figures."""

from base64 import b64encode
from html import escape
from pathlib import Path

from . import DESIGNS, WORKLOADS

BG = "#121314"
INK = "#f1f1f2"
TEXT = "#dcddde"
MUTED = "#a5a6aa"
CORAL = "#f28a64"
HOT = "#ff9872"
SANS = "DM Sans, Arial, sans-serif"
MONO = "IBM Plex Mono, monospace"
FONTS = (
    ("DM Sans", "dm-sans-latin-wght-normal", "100 900", "normal"),
    ("IBM Plex Mono", "ibm-plex-mono-latin-500-normal", "500", "normal"),
)


def fonts():
    folder = Path(__file__).with_name("type")
    parts = []
    for family, stem, weight, style in FONTS:
        data = b64encode((folder / f"{stem}.woff2").read_bytes()).decode()
        parts.append(
            f"@font-face{{font-family:'{family}';font-weight:{weight};font-style:{style};src:url(data:font/woff2;base64,{data}) format('woff2')}}"
        )
    # Keep the OFL notices with standalone exports, too.
    return "\n".join(parts)


def notices():
    return "\n".join(
        line.rstrip()
        for p in sorted(Path(__file__).with_name("type").glob("*-OFL.txt"))
        for line in p.read_text().splitlines()
    )


def ranks(run, task, trial=None):
    def value(key):
        if trial is None:
            return run["stats"][key, task]["median_us"]
        return run["trial_values"][key, task][trial]

    return sorted(DESIGNS, key=value)


def reversed_order(run, trial=None):
    """Call a reversal only for two strict, opposite orderings."""
    for task in ("point", "selective"):
        values = {
            run["stats"][d, task]["median_us"]
            if trial is None
            else run["trial_values"][d, task][trial]
            for d in DESIGNS
        }
        if len(values) < len(DESIGNS):
            return False
    return ranks(run, "point", trial) == ranks(run, "selective", trial)[::-1]


def reversal_count(runs):
    pairs = [reversed_order(r, i) for r in runs for i in range(r["meta"]["trials"])]
    return sum(pairs), len(pairs)


def median_us(run, d, w):
    return run["stats"][d, w]["median_us"]


def micros(us):
    if not us:
        return "—"
    return (f"{us:,.0f}" if us >= 1000 else f"{us:.1f}") + " µs"


def population(run):
    rows = run["meta"]["rows"]
    return ("1 million" if rows == 1_000_000 else f"{rows:,}") + " synthetic products"


def version(run):
    return " ".join(run["meta"]["version"].split()[:2])


def subtitle(run):
    smoke = "Smoke test · " if run["meta"]["smoke"] else ""
    return f"{smoke}{population(run)}  ·  {len(DESIGNS)} schema designs  ·  {version(run)}"


def relative(run, d, w):
    return min(median_us(run, k, w) for k in DESIGNS) / median_us(run, d, w)


class Figure:
    def __init__(self, width, height, title):
        self.body = [
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}"><title>{escape(title)}</title>',
            "<!--type-->",
            f'<rect width="100%" height="100%" fill="{BG}"/>',
        ]

    def line(self, x, y, end):
        self.body.append(f'<path d="M{x} {y + 1}H{end}" stroke="#363739" stroke-width="2"/>')

    def text(
        self, x, y, value, size, color=INK, weight=500, anchor="start", family=SANS, tracking=-0.8
    ):
        self.body.append(
            f'<text x="{x}" y="{y}" text-anchor="{anchor}" font-family="{family}" font-size="{size}" fill="{color}" font-weight="{weight}" letter-spacing="{tracking}">{escape(str(value))}</text>'
        )

    def bars(self, run, w, y, title, order=None):
        self.line(56, y, 1144)
        self.text(56, y + 60, title, 45, INK, 630, tracking=-1.55)
        self.text(1143, y + 58, "Median time", 32, MUTED, 500, "end", tracking=-0.45)
        for i, d in enumerate(order or ranks(run, w)):
            cy = y + 109 + i * 50
            ratio = relative(run, d, w)
            best = ratio == 1
            color = CORAL if best else "#84878a"
            self.text(
                56,
                cy + 12,
                DESIGNS[d][0],
                35,
                INK if best else TEXT,
                620 if best else 485,
                tracking=-0.95,
            )
            self.body.append(
                f'<rect x="451" y="{cy - 14}" width="427" height="28" fill="#242527" rx="4"/>'
                f'<rect data-design="{d}" x="451" y="{cy - 14}" width="{427 * ratio:.7f}" height="28" fill="{color}" rx="{4 if 427 * ratio >= 1 else 0}"/>'
            )
            if ratio < 0.001:
                label = f"{ratio * 100:.3f}%" if ratio >= 0.00001 else "<0.001%"
                self.text(464, cy + 9, label + " of fastest", 26, "#c7c9cb", 520, tracking=-0.4)
            time = micros(median_us(run, d, w))
            self.text(
                1143,
                cy + 12,
                time,
                min(36, 402 / len(time)),
                HOT if best else TEXT,
                500,
                "end",
                MONO,
                -1.6,
            )

    def svg(self, standalone=True):
        svg = "\n".join(self.body) + "</svg>\n"
        if standalone:
            return svg.replace(
                "<!--type-->", f"<metadata>{escape(notices())}</metadata><style>{fonts()}</style>"
            )
        return svg


def chart_figure(run, title, height=1500):
    fig = Figure(1200, height, title)
    fig.text(54, 86, title, 72, INK, 660, tracking=-3)
    fig.text(
        56, 145, subtitle(run), 31 if run["meta"]["smoke"] else 35, "#babcbe", 450, tracking=-0.6
    )
    fig.text(
        56,
        194,
        "Longer bars are faster. Speed = fastest median ÷ each median.",
        35,
        "#cbccce",
        480,
        tracking=-0.68,
    )
    return fig


def brand_scope(run):
    counts = run["checks"]["reads"]["rel"]["selective"]
    lo, hi = min(counts), max(counts)
    span = f"{lo:,}–{hi:,}" if lo != hi else f"{lo:,}"
    unit = "match" if hi == 1 else "matches"
    return f"Only {len(counts)} low-frequency brands · {span} {unit} per brand"


def warmed_ids(run):
    return len({p[0] for p in run["trace"]["point"]})


def run_label(run, index):
    return f"Run {index + 1} · {run['meta']['run_id'][:8]}"


def share_chart(run, repeat=None):
    fig = chart_figure(run, "PostgreSQL JSONB vs Relational")
    fig.bars(run, "point", 223, "Full product by ID")
    fig.bars(run, "selective", 718, "Count by brand")
    fig.line(56, 1213, 1144)
    fig.text(
        56,
        1264,
        f"{run_label(run, 0)}  ·  One client  ·  {run['meta']['trials']} trials  ·  {warmed_ids(run):,} warmed product IDs",
        34,
        TEXT,
        560,
    )
    fig.text(56, 1311, brand_scope(run), 34, TEXT)
    fig.text(56, 1367, "By ID, plain JSONB returned a prebuilt document.", 34, "#b7b9bc", 440)
    fig.text(
        56, 1413, "One relational layout rebuilt that product with four joins.", 34, "#b7b9bc", 440
    )
    note = "Brand counts used no joins. Small gaps can reverse."
    if repeat:

        def leaders(data):
            values = {d: median_us(data, d, "selective") for d in DESIGNS}
            return {d for d, x in values.items() if x == min(values.values())}

        if leaders(run) != leaders(repeat):
            note = "No joins for counts. The brand leader changed in Run 2."
    fig.text(56, 1460, note, 34, TEXT)
    return fig.svg()


def selected_chart(runs, w, index):
    compare = len(runs) == 2
    fig = chart_figure(runs[0], WORKLOADS[w][0], 1500 if compare else 1005)
    y = 223
    for i, run in enumerate(runs):
        fig.bars(run, w, y, run_label(run, i if compare else index), ranks(runs[0], w))
        y += 495
    fig.line(56, y, 1144)
    stats = runs[0]["stats"]["rel", w]
    fig.text(
        56,
        y + 56,
        f"One client  ·  {stats['trials']} trials  ·  {stats['n']:,} samples per design per run",
        35,
        TEXT,
    )
    notes = []
    if w == "selective":
        notes.extend(
            f"Run {i + 1} · {brand_scope(r)}" if compare else brand_scope(r)
            for i, r in enumerate(runs)
        )
    elif w == "point":
        notes.extend(
            [
                f"Each run reused {warmed_ids(runs[0])} warmed product IDs.",
                "Plain JSONB stored the product. Four joins rebuilt it on demand.",
            ]
        )
    if compare:
        notes.append("Each run has its own baseline. Rows follow run 1.")
    notes.append("Close rankings can change from trial to trial.")
    for i, note in enumerate(notes):
        fig.text(56, y + 109 + i * 44, note, 33, MUTED)
    return fig.svg(standalone=False)


def matrix_chart(runs):
    fig = Figure(2720, 1330, "PostgreSQL JSONB vs Relational · All workloads")
    fig.text(70, 126, "PostgreSQL JSONB vs Relational", 76, INK, 645, tracking=-3)
    fig.text(72, 200, subtitle(runs[0]) + "  ·  One client", 36, TEXT, 450)
    key = "  /  ".join(run_label(r, i) for i, r in enumerate(runs))
    fig.text(72, 278, f"Median latency  ·  {key}  ·  Lower is faster", 34, MUTED)
    fig.line(72, 319, 2648)
    for i, (name, _) in enumerate(DESIGNS.values()):
        fig.text(630 + 266 * i, 391, name, 24, TEXT, 570, "middle")
    fig.text(72, 391, "Workload", 29, TEXT, 570)
    for row, (w, (label, _)) in enumerate(WORKLOADS.items()):
        y = 416 + 85 * row
        fig.line(72, y, 2648)
        unit, scale = ("ms", 1000) if w in ("selective", "broad", "nested", "range") else ("µs", 1)
        fig.text(72, y + 52, label, 28, TEXT)
        fig.text(475, y + 52, unit, 25, MUTED, 500, "end", MONO)
        for i, d in enumerate(DESIGNS):
            x = 630 + 266 * i
            for j, r in enumerate(runs):
                center = x if len(runs) == 1 else x + 62 * (2 * j - 1)
                best = relative(r, d, w) == 1
                if best:
                    fig.body.append(
                        f'<rect x="{center - 48}" y="{y + 66}" width="96" height="4" fill="{CORAL}"/>'
                    )
                value = f"{median_us(r, d, w) / scale:.3g}"
                fig.text(
                    center,
                    y + 52,
                    value,
                    min(26, 176 / len(value)),
                    HOT if best else TEXT,
                    500,
                    "middle",
                    MONO,
                )
            if len(runs) > 1:
                fig.text(x, y + 52, "/", 24, MUTED, 400, "middle")
    fig.line(72, 1096, 2648)
    fig.text(
        72,
        1165,
        "Underlines mark the lowest unrounded median per run, including ties. Small differences can reverse across trials.",
        32,
        HOT,
        570,
    )
    fig.text(
        72,
        1223,
        f"ID lookups reused {warmed_ids(runs[0])} warmed IDs. Plain JSONB stored the product. The four-join layout rebuilt it. Brand counts cover only {len(runs[0]['checks']['reads']['rel']['selective'])} low-frequency brands per run.",
        29,
        TEXT,
    )
    fig.text(
        72,
        1275,
        "Both updates increment a review count. Large products have long descriptions. Inserts use staged documents.",
        29,
        TEXT,
    )
    return fig.svg()
