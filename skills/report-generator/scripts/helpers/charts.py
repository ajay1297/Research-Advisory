"""
Reusable chart generators for report-generator's visual PDF pipeline.
Adapted from the company-thesis-report skill's charts.py. Every function
saves a transparent-background PNG at the given path and returns that path.
Keep the visual language consistent across reports:
  navy   #1F4E78  - primary metric (revenue, price)
  teal   #1D9E75  - positive / profit / on-track / delivered
  red    #E24B4A  - negative / loss / delayed / missed
  amber  #BA7517  - caution / pending / mixed
  gray   #888888  - neutral reference line (e.g. benchmark)
  purple #534AB7  - DII / secondary series

Usage from the report-drafting step (see reference/report_format.md's
"Assembly" section):
    import sys; sys.path.insert(0, '<skill_dir>/scripts/helpers')
    from charts import revenue_profit_chart, quarterly_trend_chart, \
        shareholding_chart, before_after_chart, donut_chart, line_compare_chart

Install note: matplotlib is not bundled with this plugin — install once with
`pip install matplotlib --break-system-packages` if missing.
"""

from datetime import date

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.ticker as mticker
from PIL import Image


def _trim_transparent_margin(path, pad=6):
    """Crop a saved transparent-background PNG down to its actual non-transparent
    content bbox, plus a small pad. matplotlib's bbox_inches='tight' sometimes still
    reserves extra vertical canvas around a legend placed via bbox_to_anchor outside
    the axes (e.g. loc='center left', bbox_to_anchor=(1.0, 0.5)) — the resulting PNG
    can have a real, non-obvious band of transparent pixels above/below the visible
    content. Because <img> tags size themselves off the PNG's raw pixel dimensions
    regardless of transparency, that invisible band becomes real, invisible dead
    space in the rendered HTML/PDF layout — it looks like a CSS/page-break bug but
    is actually baked into the image file. Call this after every savefig() that uses
    an off-axes legend anchor."""
    im = Image.open(path).convert('RGBA')
    bbox = im.getbbox()
    if not bbox:
        return path
    left, top, right, bottom = bbox
    left = max(0, left - pad)
    top = max(0, top - pad)
    right = min(im.width, right + pad)
    bottom = min(im.height, bottom + pad)
    im.crop((left, top, right, bottom)).save(path)
    return path

NAVY = '#1F4E78'
TEAL = '#1D9E75'
RED = '#E24B4A'
AMBER = '#BA7517'
GRAY = '#888888'
PURPLE = '#534AB7'

plt.rcParams.update({
    'font.family': 'DejaVu Sans',
    'font.size': 8,
    'axes.edgecolor': '#cccccc',
})


def _clean_axes(ax):
    for spine in ['top', 'right']:
        ax.spines[spine].set_visible(False)
    ax.tick_params(labelsize=7.5)
    ax.grid(axis='y', color='#eeeeee', linewidth=0.7, zorder=0)
    ax.set_axisbelow(True)


def revenue_profit_chart(path, periods, revenue, profit, revenue_label='Revenue (₹ Cr)', profit_label='Net profit (₹ Cr)', figsize=(9.2, 3.2)):
    """Dual-panel bar charts: revenue history (navy) and profit history (teal/red by sign)."""
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=figsize, dpi=200)
    ax1.bar(periods, revenue, color=NAVY, zorder=3)
    ax1.set_title(revenue_label, fontsize=9, loc='left', color='#333')
    _clean_axes(ax1)
    ax1.tick_params(axis='x', rotation=45)

    colors = [TEAL if v >= 0 else RED for v in profit]
    ax2.bar(periods, profit, color=colors, zorder=3)
    ax2.axhline(0, color='#999', linewidth=0.8)
    ax2.set_title(profit_label, fontsize=9, loc='left', color='#333')
    _clean_axes(ax2)
    ax2.tick_params(axis='x', rotation=45)

    plt.tight_layout()
    plt.savefig(path, transparent=True, bbox_inches='tight', pad_inches=0.05)
    plt.close(fig)
    return path


def quarterly_trend_chart(path, quarters, values, label='Revenue (₹ Cr)', color=NAVY, figsize=(9.2, 2.6)):
    """Single-panel bar chart for a recent quarterly trend (revenue, profit, or margin)."""
    fig, ax = plt.subplots(figsize=figsize, dpi=200)
    colors = [color if v >= 0 else RED for v in values] if any(v < 0 for v in values) else color
    ax.bar(quarters, values, color=colors, zorder=3)
    if any(v < 0 for v in values):
        ax.axhline(0, color='#999', linewidth=0.8)
    ax.set_title(label, fontsize=9, loc='left', color='#333')
    _clean_axes(ax)
    ax.tick_params(axis='x', rotation=45)
    plt.tight_layout()
    plt.savefig(path, transparent=True, bbox_inches='tight', pad_inches=0.05)
    plt.close(fig)
    return path


def shareholding_chart(path, periods, promoter, fii, dii, public, figsize=(9.2, 3.0)):
    """Stacked bar chart of shareholding pattern (%) over time."""
    fig, ax = plt.subplots(figsize=figsize, dpi=200)
    bottoms = [0] * len(periods)
    for series, color, label in [
        (promoter, NAVY, 'Promoter'), (fii, TEAL, 'FII'),
        (dii, PURPLE, 'DII'), (public, '#cccccc', 'Public/other'),
    ]:
        ax.bar(periods, series, bottom=bottoms, color=color, label=label, zorder=3)
        bottoms = [b + v for b, v in zip(bottoms, series)]
    ax.set_ylim(0, 100)
    ax.yaxis.set_major_formatter(mticker.PercentFormatter())
    ax.legend(loc='upper center', bbox_to_anchor=(0.5, -0.18), ncol=4, fontsize=7.5, frameon=False)
    _clean_axes(ax)
    ax.tick_params(axis='x', rotation=0)
    plt.tight_layout()
    plt.savefig(path, transparent=True, bbox_inches='tight', pad_inches=0.05)
    plt.close(fig)
    _trim_transparent_margin(path)
    return path


def before_after_chart(path, metric_pairs, figsize=(9.2, 2.8)):
    """
    Grouped bar chart comparing a 'before' vs 'after' value for several metrics
    (e.g. capacity/revenue pre- and post-capex, net worth pre/post a
    recapitalization).
    metric_pairs: list of (label, before_value, after_value)
    """
    labels = [m[0] for m in metric_pairs]
    before = [m[1] for m in metric_pairs]
    after = [m[2] for m in metric_pairs]
    x = range(len(labels))
    width = 0.35
    fig, ax = plt.subplots(figsize=figsize, dpi=200)
    ax.bar([i - width / 2 for i in x], before, width, color='#cccccc', label='Before', zorder=3)
    ax.bar([i + width / 2 for i in x], after, width, color=NAVY, label='After', zorder=3)
    ax.axhline(0, color='#999', linewidth=0.8)
    ax.set_xticks(list(x))
    ax.set_xticklabels(labels, fontsize=8)
    ax.legend(loc='upper right', fontsize=7.5, frameon=False)
    _clean_axes(ax)
    plt.tight_layout()
    plt.savefig(path, transparent=True, bbox_inches='tight', pad_inches=0.05)
    plt.close(fig)
    return path


def donut_chart(path, labels, values, figsize=(4.2, 4.2)):
    """Donut chart for a capital/ownership breakdown (e.g. fund-raise allottees)."""
    palette = [NAVY, TEAL, PURPLE, AMBER, '#7F77DD', '#5DCAA5', '#D85A30', '#cccccc']
    fig, ax = plt.subplots(figsize=figsize, dpi=200)
    wedges, _, autotexts = ax.pie(
        values, labels=None, autopct=lambda p: f'{p:.0f}%' if p >= 5 else '',
        colors=palette[:len(values)], startangle=90, pctdistance=0.8,
        wedgeprops=dict(width=0.38, edgecolor='white'),
    )
    for t in autotexts:
        t.set_fontsize(7.5)
        t.set_color('white')
    ax.legend(wedges, labels, loc='center left', bbox_to_anchor=(1.0, 0.5), fontsize=7.5, frameon=False)
    ax.set_aspect('equal')
    plt.tight_layout()
    plt.savefig(path, transparent=True, bbox_inches='tight', pad_inches=0.05)
    plt.close(fig)
    _trim_transparent_margin(path)
    return path


def pie_chart(path, labels, values, figsize=(6.4, 5.2), explode_index=None):
    """Full pie chart (no center hole) for a single-period composition breakdown —
    e.g. Segment-wise Performance's geography split, or Order Book's business-wise
    composition. Use donut_chart() instead for a fund-raise/ownership breakdown per
    existing convention; this is the plain-pie variant for the two sections that
    call for one explicitly.

    Style: labels sit outside the pie with a thin leader line to their slice (no
    side legend — a legend forces the reader to look away from the chart to match
    colors back to labels, which the outside-label style avoids), percentage inside
    each slice, pastel palette. Pass explode_index to pull one slice out slightly
    for emphasis (e.g. the largest or most-discussed category) — optional, omit for
    a plain pie with no slice pulled out."""
    palette = ['#F2C94C', '#93C9AD', '#A6B1E1', '#F2A65A', '#D391B0', '#8FBF8F', '#7FB3D5', '#D9C89E']
    n = len(values)
    explode = [0.08 if explode_index is not None and i == explode_index else 0 for i in range(n)]
    fig, ax = plt.subplots(figsize=figsize, dpi=200)
    wedges, texts, autotexts = ax.pie(
        values, labels=labels, autopct=lambda p: f'{p:.1f}%' if p >= 9 else '',
        colors=palette[:n], startangle=90, explode=explode,
        labeldistance=1.18, pctdistance=0.62,
        wedgeprops=dict(edgecolor='white', linewidth=1.5),
        textprops=dict(fontsize=8, color='#333333'),
    )
    for i, t in enumerate(autotexts):
        t.set_fontsize(8.5)
        t.set_color('#2a2a2a')
        if explode_index is not None and i == explode_index:
            t.set_fontweight('bold')
    for i, t in enumerate(texts):
        if explode_index is not None and i == explode_index:
            t.set_fontweight('bold')
    ax.set_aspect('equal')
    plt.tight_layout()
    plt.savefig(path, transparent=True, bbox_inches='tight', pad_inches=0.15)
    plt.close(fig)
    _trim_transparent_margin(path)
    return path


def line_compare_chart(path, periods, series_dict, ylabel='', figsize=(9.2, 2.8)):
    """
    Line chart comparing multiple series over time (e.g. stock return vs a
    sector index, or segment revenue lines).
    series_dict: {label: [values...]}, first entry drawn in navy, rest in
    teal/amber/gray/purple.
    """
    colors = [NAVY, TEAL, AMBER, GRAY, PURPLE]
    fig, ax = plt.subplots(figsize=figsize, dpi=200)
    for i, (label, values) in enumerate(series_dict.items()):
        ax.plot(periods, values, color=colors[i % len(colors)], linewidth=1.8, marker='o', markersize=3, label=label)
    ax.axhline(0, color='#ccc', linewidth=0.7)
    if ylabel:
        ax.set_ylabel(ylabel, fontsize=8)
    ax.legend(loc='upper left', fontsize=7.5, frameon=False)
    _clean_axes(ax)
    ax.tick_params(axis='x', rotation=45)
    plt.tight_layout()
    plt.savefig(path, transparent=True, bbox_inches='tight', pad_inches=0.05)
    plt.close(fig)
    return path


def technical_chart(path, bars, dma50, dma200, result, figsize=(9.2, 4.2)):
    """
    Daily close with 50/200 DMA, nearest support/resistance, trendlines and breakout
    markers over a volume panel, plus a ratio-to-index panel when there is one. `result` is technical_analysis.analyse()'s dict;
    that script calls this via --chart, so it isn't normally called directly.
    """
    x = [b['date'] for b in bars]
    ratios = [q for q in result.get('relative', []) if q.get('ratio')]
    heights = [5, 1] + ([1.7] if ratios else [])
    if ratios:
        figsize = (figsize[0], figsize[1] * 1.25)
    fig, axes = plt.subplots(len(heights), 1, figsize=figsize, dpi=200, sharex=True,
                             gridspec_kw={'height_ratios': heights, 'hspace': 0.08})
    ax, vol = axes[0], axes[1]
    ax.plot(x, [b['close'] for b in bars], color=NAVY, linewidth=1.3, label='Close')
    for series, color, width, label in ((dma200, RED, 1.8, '200 DMA'), (dma50, AMBER, 1.0, '50 DMA')):
        pts = [(d, v) for d, v in zip(x, series) if v is not None]
        if pts:
            ax.plot(*zip(*pts), color=color, linewidth=width, label=label)
    for levels, color, name in ((result['support'], TEAL, 'S'), (result['resistance'], PURPLE, 'R')):
        for lv in levels[:2]:
            ax.axhspan(lv['low'], lv['high'], color=color, alpha=0.10, linewidth=0)
            ax.axhline(lv['price'], color=color, linewidth=0.7, linestyle=':')
            ax.annotate(f"{name} {lv['price']:,.0f}", (1.005, lv['price']), color=color,
                        xycoords=('axes fraction', 'data'), fontsize=7, va='center')
    for i, t in enumerate(result['trendlines']):
        s = t['start_index']
        ax.plot([x[s], x[-1]], [t['start_price'], t['value_now']], color=GRAY, linewidth=1.1,
                linestyle='--', label='Trendlines' if i == 0 else None)
    close_on = {str(b['date']): b for b in bars}
    for kind, marker, color in (('Breakout', '^', TEAL), ('Breakdown', 'v', RED)):
        ev = [close_on[e['date']] for e in result['breakouts'][-4:] if e['type'] == kind]
        if ev:
            ax.scatter([b['date'] for b in ev], [b['close'] for b in ev], marker=marker,
                       color=color, s=34, zorder=5, label=kind)
    vol.bar(x, [b['volume'] / 1e5 for b in bars], color='#b9c6d3', width=1.0)
    vol.set_ylabel('Vol (lakh)', fontsize=7)
    ax.set_ylabel('Price (₹)', fontsize=8)
    ax.legend(loc='upper left', fontsize=7, frameon=False, ncol=3)
    if ratios:
        rel = axes[2]
        for q, color in zip(ratios, (NAVY, PURPLE, GRAY)):
            rel.plot([date.fromisoformat(d) for d in q['dates']], q['ratio'], color=color,
                     linewidth=1.1, label=f"Ratio to {q['name']} (start = 100)")
        rel.axhline(100, color=GRAY, linewidth=0.6, linestyle=':')
        rel.set_ylabel('Ratio', fontsize=7)
        rel.legend(loc='upper left', fontsize=7, frameon=False)
    for a in axes:
        _clean_axes(a)
    plt.savefig(path, transparent=True, bbox_inches='tight', pad_inches=0.05)
    plt.close(fig)
    return path
