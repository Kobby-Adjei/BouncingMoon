"""A chart's form, picked from the shape of its numbers before anything is drawn (app.js showChart and readonly.show_chart
both draw what this says). The rules, in order:

  flat     every value the same at print precision (4 significant digits): no chart, one line with the number
  many     past CATS_MAX names: the table is the form, so no name is cut or dropped
  arms     names with several values each (arms x seeds): a dot per seed and a mean tick per arm; with exactly two arms
           the difference of the means is said above the chart and marked on it
  named    one value per name: horizontal bars from 0, largest first, the names in their own column

A chart that names its baseline (one of its names) and which way is better, over arms or named values, is first drawn
against it: the baseline is the line at 0 and each other name a bar of its difference (its mean's) from it, best first,
above the baseline to the right and below it to the left, with one line above it saying how many beat the baseline. Bars from
0 of the raw values would draw 9.56 and 9.55 alike.
  groups   several series over the same names: dots, each series its own mark
  ordered  numbers along x, in order: a line

What a person may switch to (the chart's ⋯) is only what fits: Table always; Line only over an ordered x; Bars only when
bars from 0 show the difference (the spread is at least a quarter of the largest value, and not under 1% of the values).
An agent's own kind is the first pick when it fits; when it doesn't (bars over numbers that differ by under 1%), the rules
pick and the ⓘ says why."""
from __future__ import annotations

CATS_MAX = 24                 # names a chart shows whole; past this the table is the form
TINY = 0.01                   # a spread under 1% of the values: bars from 0 would all look the same
QUARTER = 0.25                # bars only when the spread is at least a quarter of the largest value
KIND_FORM = {"strip": "dots", "bar": "bars", "line": "line"}
NAME = {"dots": "Dots", "bars": "Bars", "line": "A line", "table": "A table", "number": "One number", "versus": "Differences"}


def sig4(v: float) -> float:
    """A value at print precision: 4 significant digits, as the app shows it (shownum)."""
    return float(f"{v:.4g}")


def tiny(vals: list) -> bool:
    """The spread is under 1% of the values' middle: an axis from 0 would draw them all alike."""
    lo, hi = min(vals), max(vals)
    mid = abs(lo + hi) / 2
    return mid > 0 and (hi - lo) / mid < TINY


def _mean(xs: list) -> float:
    return sum(xs) / len(xs)


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def pick(b: dict, every: list | None = None, flat: bool = True) -> dict:
    """The form of one chart block (show.block's shape): {rule, pick, forms, why, ...} plus what the rule needs drawn
    (flat: value, n, lo, hi; arms: diff). `every`: all the values, when the block draws only the first of them (a run's
    chart past POINTS_MAX): one number only when every one of them is the same, and its count and table are of them all
    (flat: counts). flat=False: the block is known not to be one number (a form picked from every value said so, and only
    the first were sent). Pure: the same block always gets the same answer."""
    ser = b.get("series") or []
    pts = [(k, p[0], p[1]) for k, s in enumerate(ser) for p in s.get("points") or []]
    vals = [v for _, _, v in pts]
    asked = KIND_FORM.get(b.get("kind"))
    if not vals:
        return {"rule": "many", "pick": "table", "forms": ["table"], "why": "A table: there are no numbers to draw.", "keep": True}
    alls = list(every) if every else vals
    n = len(alls)
    if flat and n >= 2 and len({sig4(v) for v in alls}) == 1:
        lo, hi = min(alls), max(alls)
        out = {"rule": "flat", "pick": "number", "forms": ["number", "table"], "value": sig4(alls[0]), "n": n, "lo": lo, "hi": hi,
               "why": f"One number, because all {n} values are the same at 4 significant digits."}
        if n > len(vals):                                   # the table counts every value, not only the drawn ones
            counts = {}
            for v in alls:
                counts[v] = counts.get(v, 0) + 1
            out["counts"] = sorted([v, c] for v, c in counts.items())
        return out
    numx = all(_num(x) for _, x, _ in pts)
    by_series = [[x for kk, x, _ in pts if kk == k] for k in range(len(ser))]
    distinct_x = numx and all(len(xs) == len(set(xs)) for xs in by_series) and len({x for _, x, _ in pts}) >= 2
    line_ok = distinct_x                                    # an ordered x: numbers along it, each once per series
    cats = list(dict.fromkeys(str(x) for _, x, _ in pts))
    groups = {}
    for k, x, v in pts:
        groups.setdefault((k, str(x)), []).append(v)
    seeds = any(len(vs) > 1 for vs in groups.values())
    multi = len(ser) > 1
    off = tiny(vals)
    if b.get("kind") == "line" and line_ok:
        rule = "ordered"
    elif len(cats) > CATS_MAX:
        rule = "many"
    elif not multi and seeds:
        rule = "arms"
    elif not multi:
        rule = "named"
    else:
        rule = "groups"
    centre = [_mean(groups[(0, c)]) for c in cats] if rule == "arms" else vals
    spread, top = max(centre) - min(centre), max(abs(v) for v in centre)     # bars of means: the means' own spread, not the seeds'
    bars_ok = not off and (min(centre) <= 0 or spread >= QUARTER * top)
    forms = {"ordered": ["line", "dots"], "many": [], "arms": ["dots", "bars"], "named": ["bars", "dots"], "groups": ["dots", "bars"]}[rule]
    forms = [f for f in forms if f != "bars" or bars_ok]
    vs = versus(b, rule, cats, groups)
    if vs:
        forms.insert(0, "versus")
    if line_ok and "line" not in forms and rule != "many":
        forms.append("line")
    if rule == "many" and line_ok:
        forms.append("line")
    forms.append("table")
    first = forms[0]
    chose = "versus" if vs else asked if asked in forms and rule != "many" else first
    out = {"rule": rule, "pick": chose, "forms": forms, "offset": off and chose in ("dots", "line")}
    if vs:
        out["versus"] = vs
    arms = [{"name": c, "n": len(groups[(0, c)]), "mean": _mean(groups[(0, c)])} for c in cats] if rule == "arms" else []
    if rule == "arms" and len(arms) == 2 and all(a["n"] >= 2 for a in arms):
        lo, hi = sorted(arms, key=lambda a: a["mean"])
        out["diff"] = {"lower": lo["name"], "higher": hi["name"], "by": hi["mean"] - lo["mean"], "seeds": [a["n"] for a in arms]}
    out["why"] = _why(rule, chose, asked, out, cats, arms, len(ser), off, bars_ok)
    return out


def versus(b: dict, rule: str, cats: list, groups: dict) -> dict | None:
    """Each name against the chart's baseline, when it names one: {base, value, better, rows: [{name, d, v, n}]}, the
    rows best first (lowest difference first when which way is better isn't said), d the name's mean less the
    baseline's. None when the chart has no baseline among its names, is more than one series, or has nothing to set
    against it."""
    base = b.get("baseline")
    if rule not in ("arms", "named") or not base or base not in cats or len(cats) < 2:
        return None
    if rule == "arms" and len(cats) == 2:
        return None                            # two arms: the dots and the difference of their means say it already
    better = b.get("better") if b.get("better") in ("lower", "higher") else None
    bv = _mean(groups[(0, base)])
    rows = [{"name": c, "v": _mean(groups[(0, c)]), "n": len(groups[(0, c)])} for c in cats if c != base]
    for r in rows:
        r["d"] = r["v"] - bv
    rows.sort(key=lambda r: -r["d"] if better == "higher" else r["d"])
    return {"base": base, "value": bv, "n": len(groups[(0, base)]), "better": better, "rows": rows}


def versus_says(vs: dict) -> str:
    """The one line above a chart against its baseline: how many beat it, by the means alone (the gates judge it)."""
    rows, base, better, n = vs["rows"], vs["base"], vs["better"], len(vs["rows"])
    avg = " on average" if any(r["n"] > 1 for r in rows) or vs["n"] > 1 else ""
    if better is None:                          # which way is better isn't said: above and below, never "beat"
        up, down = sum(r["d"] > 0 for r in rows), sum(r["d"] < 0 for r in rows)
        if n == 1:
            return f"{rows[0]['name']} is {'above' if up else 'below' if down else 'level with'} {base}{avg}."
        for k, way in ((up, "above"), (down, "below")):
            if k == n:
                return f"{'Both' if n == 2 else f'All {n}'} are {way} {base}{avg}."
        return f"{up} of {n} {'is' if up == 1 else 'are'} above {base}{avg}."
    won = [r for r in rows if (r["d"] < 0 if better == "lower" else r["d"] > 0)]
    if not won:
        return f"{rows[0]['name']} didn't beat {base}{avg}." if n == 1 else f"Neither beat {base}{avg}." if n == 2 else f"None of the {n} beat {base}{avg}."
    if len(won) == n:
        return f"{won[0]['name']} beat {base}{avg}." if n == 1 else f"{'Both' if n == 2 else f'All {n}'} beat {base}{avg}."
    if len(won) == 1:
        return f"{won[0]['name']} beat {base}{avg}, the other{'' if n == 2 else ' ' + str(n - 1)} didn't."
    return f"{len(won)} of {n} beat {base}{avg}."


def _why(rule, chose, asked, out, cats, arms, nser, off, bars_ok) -> str:
    """Which rule picked the form, short: what the ⓘ beside the chart says."""
    if chose == "versus":
        each = {a["n"] for a in arms}
        return (f"Differences from {out['versus']['base']}, because the chart names it as the baseline"
                + (f": each bar is the mean of its {next(iter(each))} seeds less {out['versus']['base']}'s." if len(each) == 1 and next(iter(each)) > 1 else "."))
    each = {a["n"] for a in arms}
    seeds = "" if not each else f"{next(iter(each))} seeds each" if len(each) == 1 else f"{min(each)} to {max(each)} seeds"
    say = {
        "ordered": "A line, because x is in order.",
        "many": f"A table, because {len(cats)} names are more than the {CATS_MAX} a chart shows whole.",
        "arms": f"Dots, because it's {len(arms)} {'arm' if len(arms) == 1 else 'arms'} with {seeds}. Each dot is a seed and the line across is the mean.",
        "named": "Bars, because it's one value per name, measured from 0.",
        "groups": f"Dots, because it's {nser} series over the same names, each its own mark.",
    }[rule]
    if rule == "named" and chose == "dots":
        say = "Dots, because it's one value per name" + (" and bars from 0 would hide the differences." if not bars_ok and asked != "bars" else ".")
    elif rule == "arms" and chose == "bars":
        say = f"Bars of the means, because it's {len(arms)} arms with {seeds}."
    elif rule == "groups" and chose == "bars":
        say = f"Bars, because it's {nser} series over the same names."
    elif chose == "line" and rule != "ordered":
        say = "A line, because x is in order."
    if asked and asked not in out["forms"] and rule != "many":
        say += {"bars": " The agent asked for bars, but from 0 they would hide the differences.",
                "line": " The agent asked for a line, but x repeats, so it has no order to follow."}.get(asked, "")
    if off and chose in ("dots", "line"):
        say += " The spread is under 1% of the values, so the axis counts up from a printed base."
    return say


def attach(blocks) -> None:
    """Each chart block among these gets its form (in place): what the app and the shared page draw from."""
    for b in blocks or []:
        if isinstance(b, dict) and b.get("type") == "chart":
            try:
                b["form"] = pick(b)
            except (ValueError, TypeError, ArithmeticError, KeyError):     # a chart that can't be read is a table
                b["form"] = {"rule": "many", "pick": "table", "forms": ["table"], "why": "A table: these numbers couldn't be drawn.", "keep": True}


def wire(form: dict) -> dict:
    """A form as the notebook read sends it: without its words, which the app says from the same fields (cfWhy in
    app.js), so a big notebook's read stays small. A form whose words aren't one of the rules' keeps them."""
    if not form.get("keep"):
        form.pop("why", None)
    if not form.get("offset"):
        form.pop("offset", None)
    return form



def compact(b: dict) -> dict:
    """A hub's run chart (show.run_charts) as the notebook read sends it, in place: no empty fields (the app and the
    shared page read a missing title, label or series name as none)."""
    for k in [k for k, v in b.items() if v is None]:
        del b[k]
    for x in b.get("series") or []:
        if x.get("name") is None:
            x.pop("name", None)
    return b
