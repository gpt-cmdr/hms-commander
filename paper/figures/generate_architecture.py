"""Generate the hms-commander architecture figure for the JOSS paper.

Usage::

    python -B paper/figures/generate_architecture.py          # writes architecture.png
    python -B paper/figures/generate_architecture.py --check  # render in memory and verify layout

The figure shows the four layers described in ``paper/paper.md``. Every class
name drawn here is exported by ``hms_commander`` (``tests/test_joss_paper.py``
checks this). ``--check`` renders the figure without writing it and fails if
any two text labels overlap, if a label extends outside its box, or if the
committed PNG is missing or has unexpected dimensions. Raster bytes are not
compared, because they differ between operating systems and Matplotlib
releases.
"""

from __future__ import annotations

import argparse
import io
import struct
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch  # noqa: E402

HERE = Path(__file__).resolve().parent
OUTPUT = HERE / "architecture.png"
DPI = 200
FIG_W, FIG_H = 12.0, 6.0  # inches
EXPECTED_PX = (round(FIG_W * DPI), round(FIG_H * DPI))

# Layer title, fill colour, edge colour, and boxes (label, optional note).
LAYERS = [
    (
        "Project and\nparser layer",
        "#e8f0fb", "#3b6ea8",
        [
            ("HmsPrj", "init_hms_project()"),
            ("HmsBasin", ".basin"),
            ("HmsMet", ".met"),
            ("HmsControl", ".control"),
            ("HmsGage", ".gage"),
            ("HmsRun", ".run"),
            ("HmsSqlite", "4.x geometry"),
            ("schemas.py", "DataFrame contracts"),
        ],
    ),
    (
        "Storm, ARF, and\nwatershed layer",
        "#eaf5ec", "#3c8a4f",
        [
            ("Atlas14Storm", "NOAA Atlas 14"),
            ("FrequencyStorm", "TP-40"),
            ("ScsTypeStorm", "NRCS I, IA, II, III"),
            ("HmsArf", "depth-area reduction"),
            ("HmsTauDEM", "DEM delineation"),
            ("HmsBasinBuilder", "experimental scaffold"),
        ],
    ),
    (
        "Execution and\nresults layer",
        "#fdf1e4", "#b7712a",
        [
            ("HmsCmdr", "single / parallel"),
            ("HmsJython", "HMS 3.3-3.5, 4.4.1+"),
            ("HmsOutput", "compute logs"),
            ("HmsDss", "read / catalog"),
            ("HmsResults", "peaks, volumes"),
            ("HmsRoundTripValidator", "open-save-close"),
        ],
    ),
    (
        "Reproducible\nartifacts",
        "#f1ecf7", "#6d4f96",
        [
            ("HmsExamples", "HEC, USGS, FEMA"),
            ("HmsM3Model", "42 public 3.x projects"),
            ("Example notebooks", "public projects"),
            ("pytest + CI", "offline test suite"),
        ],
    ),
]

TITLE_SIZE = 10.0
LABEL_SIZE = 8.6
NOTE_SIZE = 7.2
LAYER_SIZE = 10.0


def build_figure():
    fig = plt.figure(figsize=(FIG_W, FIG_H), dpi=DPI)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, FIG_W)
    ax.set_ylim(0, FIG_H)
    ax.axis("off")

    containers = []  # (text artist, bbox patch it must stay inside)
    texts = []

    def add_text(x, y, s, patch, **kw):
        t = ax.text(x, y, s, ha="center", va="center", **kw)
        texts.append(t)
        containers.append((t, patch))
        return t

    left, label_w, gap = 0.2, 1.45, 0.1
    record_w = 1.95
    boxes_x0 = left + label_w + gap
    boxes_x1 = FIG_W - 0.2 - record_w - 0.4
    top, bottom = FIG_H - 0.62, 0.22
    band_gap = 0.2
    band_h = (top - bottom - band_gap * (len(LAYERS) - 1)) / len(LAYERS)

    title = ax.text(FIG_W / 2, FIG_H - 0.32,
                    "hms-commander architecture (version 0.6.1)",
                    ha="center", va="center", fontsize=TITLE_SIZE + 2, weight="bold")
    texts.append(title)

    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    px_per_in = fig.dpi

    def text_width_in(s, **kw):
        probe = ax.text(0, 0, s, **kw)
        w = probe.get_window_extent(renderer).width / px_per_in
        probe.remove()
        return w

    band_centres = []
    for i, (name, fill, edge, boxes) in enumerate(LAYERS):
        y0 = top - (i + 1) * band_h - i * band_gap
        band = FancyBboxPatch((left, y0), boxes_x1 - left, band_h,
                              boxstyle="round,pad=0,rounding_size=0.08",
                              fc=fill, ec=edge, lw=1.2)
        ax.add_patch(band)
        band_centres.append(y0 + band_h / 2)
        label_patch = FancyBboxPatch((left, y0), label_w, band_h,
                                     boxstyle="square,pad=0", fc="none", ec="none")
        ax.add_patch(label_patch)
        add_text(left + label_w / 2, y0 + band_h / 2, name, label_patch,
                 fontsize=LAYER_SIZE, weight="bold", color=edge, linespacing=1.15)

        # Box widths follow the measured text, and spare width is shared equally.
        need = [max(text_width_in(lab, fontsize=LABEL_SIZE, family="DejaVu Sans Mono"),
                    text_width_in(note, fontsize=NOTE_SIZE, style="italic")) + 0.14
                for lab, note in boxes]
        inner_gap = 0.08
        avail = boxes_x1 - boxes_x0 - 0.08 - inner_gap * (len(boxes) - 1)
        spare = (avail - sum(need)) / len(boxes)
        widths = [w + spare for w in need]
        bh = band_h - 0.22
        bx = boxes_x0
        for (label, note), bw in zip(boxes, widths):
            by = y0 + 0.11
            box = FancyBboxPatch((bx, by), bw, bh,
                                 boxstyle="round,pad=0,rounding_size=0.05",
                                 fc="white", ec=edge, lw=0.9)
            ax.add_patch(box)
            add_text(bx + bw / 2, by + bh * 0.64, label, box,
                     fontsize=LABEL_SIZE, family="DejaVu Sans Mono", color="#1d1d1d")
            add_text(bx + bw / 2, by + bh * 0.3, note, box,
                     fontsize=NOTE_SIZE, color="#4a4a4a", style="italic")
            bx += bw + inner_gap

    # The HEC-HMS project: the engineering record every layer reads or writes.
    rx = FIG_W - 0.2 - record_w
    rec = FancyBboxPatch((rx, bottom), record_w, top - bottom,
                         boxstyle="round,pad=0,rounding_size=0.08",
                         fc="#f4f4f4", ec="#555555", lw=1.2)
    ax.add_patch(rec)
    add_text(rx + record_w / 2, top - 0.55, "HEC-HMS project\n(engineering record)", rec,
             fontsize=LAYER_SIZE, weight="bold", color="#333333", linespacing=1.2)
    add_text(rx + record_w / 2, (top + bottom) / 2 + 0.35,
             ".hms  .basin  .met\n.control  .gage  .run\nspatial .sqlite\nHEC-DSS results", rec,
             fontsize=NOTE_SIZE + 0.5, family="DejaVu Sans Mono", color="#333333",
             linespacing=1.45)
    add_text(rx + record_w / 2, bottom + 0.95,
             "HEC-HMS remains the\nreference solver; files stay\nreviewable in the GUI", rec,
             fontsize=NOTE_SIZE, style="italic", color="#4a4a4a", linespacing=1.3)

    for yc in band_centres:
        ax.add_patch(FancyArrowPatch((boxes_x1 + 0.04, yc), (rx - 0.04, yc),
                                     arrowstyle="<|-|>", mutation_scale=10,
                                     lw=1.1, color="#555555"))
    return fig, texts, containers


def check_layout(fig, texts, containers):
    """Return a list of layout problems (empty when the figure is clean)."""
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    problems = []
    extents = [(t, t.get_window_extent(renderer)) for t in texts]
    for i, (ti, bi) in enumerate(extents):
        for tj, bj in extents[i + 1:]:
            if bi.overlaps(bj):
                problems.append(f"text overlap: {ti.get_text()!r} / {tj.get_text()!r}")
    for t, patch in containers:
        tb = t.get_window_extent(renderer)
        pb = patch.get_window_extent(renderer)
        pad = 2.0  # pixels of breathing room inside the box
        if (tb.x0 < pb.x0 + pad or tb.x1 > pb.x1 - pad
                or tb.y0 < pb.y0 + pad or tb.y1 > pb.y1 - pad):
            problems.append(f"text outside its box: {t.get_text()!r}")
    fw, fh = fig.canvas.get_width_height()
    for t, b in extents:
        if b.x0 < 0 or b.y0 < 0 or b.x1 > fw or b.y1 > fh:
            problems.append(f"text outside the figure: {t.get_text()!r}")
    return problems


def png_size(data: bytes):
    if data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        raise ValueError("not a PNG file")
    return struct.unpack(">II", data[16:24])


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true",
                        help="verify layout and the committed PNG without writing")
    args = parser.parse_args(argv)

    fig, texts, containers = build_figure()
    problems = check_layout(fig, texts, containers)
    if args.check:
        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=DPI)
        if png_size(buf.getvalue()) != EXPECTED_PX:
            problems.append(f"rendered size {png_size(buf.getvalue())} != {EXPECTED_PX}")
        if not OUTPUT.is_file():
            problems.append(f"missing {OUTPUT.name}")
        elif png_size(OUTPUT.read_bytes()) != EXPECTED_PX:
            problems.append(f"{OUTPUT.name} size {png_size(OUTPUT.read_bytes())} != {EXPECTED_PX}")
    else:
        if problems:
            print("\n".join(problems), file=sys.stderr)
            return 1
        fig.savefig(OUTPUT, dpi=DPI, metadata={"Software": None})
        print(f"wrote {OUTPUT.name} {EXPECTED_PX[0]}x{EXPECTED_PX[1]} px")
    plt.close(fig)
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 1
    if args.check:
        print(f"architecture figure OK: {len(texts)} labels, no overlaps, {EXPECTED_PX[0]}x{EXPECTED_PX[1]} px")
    return 0


if __name__ == "__main__":
    sys.exit(main())
