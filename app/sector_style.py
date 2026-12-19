"""Single source of truth for how sectors look across every screener page.

* One colour per sector *group* (same for US and India, every page).
* A short label for table cells; the full name goes in the tooltip.
* Covers Yahoo/yfinance names, GICS names and NSE sector names.
"""
import json
from markupsafe import Markup, escape

# group key -> (short label for group, tint rgb, mid-tone hex used for cards/pills)
GROUPS = {
    "tech":   ((124, 58, 237), "#7c3aed"),   # violet
    "fin":    ((37, 99, 235),  "#2563eb"),   # blue
    "health": ((16, 185, 129), "#10b981"),   # emerald
    "cyc":    ((99, 102, 241), "#6366f1"),   # indigo
    "def":    ((132, 204, 22), "#84cc16"),   # lime
    "ind":    ((100, 116, 139), "#64748b"),  # slate
    "mat":    ((217, 119, 6),  "#d97706"),   # amber
    "energy": ((14, 165, 233), "#0ea5e9"),   # sky
    "util":   ((20, 184, 166), "#14b8a6"),   # teal
    "re":     ((168, 85, 247), "#a855f7"),   # purple
    "comm":   ((6, 182, 212),  "#06b6d4"),   # cyan
    "other":  ((148, 163, 184), "#94a3b8"),  # slate-400
}

# lower-case sector name -> (group key, short label)
_RAW = {
    # Technology
    "technology": ("tech", "Tech"), "information technology": ("tech", "Tech"),
    "it": ("tech", "Tech"), "software": ("tech", "Software"),
    # Financials
    "financial services": ("fin", "Fin"), "financials": ("fin", "Fin"),
    "financial": ("fin", "Fin"),
    # Health
    "healthcare": ("health", "Health"), "health care": ("health", "Health"),
    # Consumer cyclical / discretionary
    "consumer cyclical": ("cyc", "Cons Cyc"), "consumer discretionary": ("cyc", "Cons Disc"),
    "consumer durables": ("cyc", "Durables"), "consumer services": ("cyc", "Cons Svc"),
    "automobile and auto components": ("cyc", "Auto"), "automobile": ("cyc", "Auto"),
    "textiles": ("cyc", "Textiles"),
    # Consumer defensive / staples
    "consumer defensive": ("def", "Staples"), "consumer staples": ("def", "Staples"),
    "fast moving consumer goods": ("def", "FMCG"), "fmcg": ("def", "FMCG"),
    # Industrials
    "industrials": ("ind", "Indus"), "capital goods": ("ind", "Cap Goods"),
    "construction": ("ind", "Constr"), "services": ("ind", "Services"),
    "diversified": ("ind", "Divers"),
    # Materials
    "basic materials": ("mat", "Materials"), "materials": ("mat", "Materials"),
    "chemicals": ("mat", "Chem"), "metals & mining": ("mat", "Metals"),
    "metals and mining": ("mat", "Metals"), "construction materials": ("mat", "Constr Mat"),
    # Energy
    "energy": ("energy", "Energy"), "oil gas & consumable fuels": ("energy", "Oil & Gas"),
    "oil gas and consumable fuels": ("energy", "Oil & Gas"),
    # Utilities
    "utilities": ("util", "Utils"), "power": ("util", "Power"),
    # Real estate
    "real estate": ("re", "Real Est"), "realty": ("re", "Realty"),
    # Communication
    "communication services": ("comm", "Comm"), "telecommunication": ("comm", "Telecom"),
    "media entertainment & publication": ("comm", "Media"),
    "media entertainment and publication": ("comm", "Media"),
}
_UNKNOWN = {"", "unknown", "n/a", "na", "none", "nan", "-", "—", "�"}


def _lookup(name):
    n = (name or "").strip() if isinstance(name, str) else ""
    low = n.lower()
    if low in _UNKNOWN:
        return "other", "—", n or "Unknown"
    hit = _RAW.get(low)
    if hit:
        return hit[0], hit[1], n
    short = n if len(n) <= 9 else n[:8].rstrip() + "…"
    return "other", short, n


def sector_key(name):
    return _lookup(name)[0]


def sector_short(name):
    return _lookup(name)[1]


def sector_badge(name):
    """HTML for one sector cell: coloured pill, short text, full name in tooltip."""
    key, short, full = _lookup(name)
    return Markup('<span class="ts-sec ts-sec-%s" title="%s">%s</span>') % (key, full, short)


def sector_theme(name):
    """Inline-style theme (bg/text/badge/border) for sector cards & pills."""
    key = _lookup(name)[0]
    (r, g, b), hexc = GROUPS[key]
    return {
        "bg": f"rgba({r},{g},{b},.12)",
        "text": hexc,
        "badge": hexc,
        "border": f"rgba({r},{g},{b},.35)",
    }


def sector_map_json():
    """name(lower) -> [key, short] for the client-side helper."""
    return Markup(json.dumps({k: list(v) for k, v in _RAW.items()}))


def sector_css():
    """Per-group CSS (light + dark) for .ts-sec-<key>."""
    out = []
    for key, ((r, g, b), hexc) in GROUPS.items():
        out.append(
            f".ts-sec-{key}{{background:rgba({r},{g},{b},.12);color:{hexc};border-color:rgba({r},{g},{b},.35);}}"
        )
        out.append(
            f".dark .ts-sec-{key}{{background:rgba({r},{g},{b},.22);color:{_lighten(r, g, b)};border-color:rgba({r},{g},{b},.45);}}"
        )
    return Markup("\n".join(out))


def _lighten(r, g, b, amt=0.55):
    f = lambda c: int(c + (255 - c) * amt)
    return "#%02x%02x%02x" % (f(r), f(g), f(b))
