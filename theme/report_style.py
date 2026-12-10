"""Generated from the theme's design tokens. Do not edit by hand; the generator comes with the theme package.

Usage::

    import matplotlib.pyplot as plt
    from theme.report_style import RC_PARAMS, STATUS_COLOURS
    plt.rcParams.update(RC_PARAMS)

Status colours are the hues shared with the console theme and the dashboard tags.
Use STATUS_TEXT for small text on white.
"""

STATUS_COLOURS = {
    "measured": "#009e73",
    "target": "#0072b2",
    "calculated": "#d55e00",
    "literature": "#cc79a7"
}

STATUS_TEXT = {
    "measured": "#00664a",
    "target": "#005a8e",
    "calculated": "#9a4300",
    "literature": "#8a3d6e"
}

SERIES = ["#3056d3", "#7657c2", "#c8372d", "#1e8a5a", "#c98a1a"]

RC_PARAMS = {
    "figure.facecolor": "#ffffff",
    "axes.facecolor": "#ffffff",
    "axes.edgecolor": "#d8dcd4",
    "axes.labelcolor": "#5b6474",
    "axes.titlecolor": "#1b2433",
    "axes.grid": True,
    "grid.color": "#d8dcd4",
    "grid.linewidth": 0.8,
    "xtick.color": "#5b6474",
    "ytick.color": "#5b6474",
    "text.color": "#1b2433",
    "font.family": "sans-serif",
    "font.sans-serif": [
        "IBM Plex Sans",
        "Segoe UI",
        "Roboto",
        "Helvetica Neue",
        "Arial",
        "sans-serif",
        "DejaVu Sans"
    ],
    "font.size": 10.0,
    "legend.frameon": True,
    "legend.edgecolor": "#d8dcd4",
    "lines.linewidth": 1.8,
    "savefig.facecolor": "#ffffff",
    "svg.fonttype": "none"
}

RC_PARAMS["axes.prop_cycle"] = __import__("cycler").cycler(color=SERIES)
