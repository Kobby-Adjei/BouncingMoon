"""A chart's form is picked from the shape of its numbers before anything is drawn (relay/chartform.py), and the app and
the shared page draw what it picks. Same in every value at 4 significant digits: one number, no chart. Arms with seeds:
dots and a mean per arm, and with two arms the difference. One value per name: bars from 0. An ordered x: a line. Past
24 names: the table. Bars only when they'd show the difference; a line only over an ordered x; the table always. An
agent's own kind is the first pick only when it fits. One metric is charted once: in the run cell of its task."""
from relay import readonly, show as SHOW
from relay.chartform import CATS_MAX, pick
from relay.notebook import one_chart_per_metric


def chart(kind, *series, **kw):
    return SHOW.validate([{"type": "chart", "kind": kind, "series": [{"points": p} if not isinstance(p, dict) else p for p in series], **kw}])[0]


def arms(*named):
    return [[a, v] for a, vs in named for v in vs]


PYB = arms(("pythia-160m", [1.104, 0.934, 0.912, 0.772, 0.6415]), ("qwen2.5-coder-0.5b", [0.671, 0.578, 0.545, 0.478, 0.399]))
EQW = arms(("qwen", [2.0408, 2.0386, 2.0384, 2.0377, 2.0373]), ("random version", [2.0467, 2.0453, 2.0450, 2.0447, 2.0445]),
           ("own", [2.0422, 2.0400, 2.0397, 2.0387, 2.0383]))


def test_the_same_number_everywhere_is_one_line_not_a_chart():
    f = pick(chart("strip", [["v1", 0.9219]] * 40))
    assert f["rule"] == "flat" and f["pick"] == "number" and f["forms"] == ["number", "table"] and f["n"] == 40 and f["value"] == 0.9219
    f = pick(chart("strip", [["v1", 2.06642]] * 39 + [["v8", 2.06648]]))            # the same at print precision
    assert f["rule"] == "flat" and (f["lo"], f["hi"]) == (2.06642, 2.06648)
    assert pick(chart("strip", [["a", 2.0664], ["b", 2.0675]]))["rule"] != "flat"       # 2.066 and 2.068 differ in print


def test_two_arms_with_seeds_are_dots_with_the_difference_of_their_means():
    f = pick(chart("strip", PYB))
    assert f["rule"] == "arms" and f["pick"] == "dots" and f["forms"] == ["dots", "bars", "table"]
    assert f["diff"]["lower"] == "qwen2.5-coder-0.5b" and f["diff"]["higher"] == "pythia-160m" and round(f["diff"]["by"], 4) == 0.3385
    assert f["diff"]["seeds"] == [5, 5] and "2 arms with 5 seeds each" in f["why"]
    assert "diff" not in pick(chart("strip", EQW))                                    # three arms: no one difference


def test_a_spread_under_one_percent_offers_no_bars_and_counts_up_from_a_base():
    f = pick(chart("strip", EQW))
    assert f["forms"] == ["dots", "table"] and f["offset"] and "under 1%" in f["why"]
    asked = pick(chart("bar", [["qwen", 2.04], ["own", 2.045]]))                         # an agent's bars that would mislead
    assert asked["pick"] == "dots" and "bars" not in asked["forms"] and "asked for bars" in asked["why"]


def test_one_value_per_name_is_bars_and_bars_only_when_they_show_the_difference():
    f = pick(chart("bar", [["Qwen", 0.058], ["Own copy", 0.074], ["Random", 0.226]]))
    assert f["rule"] == "named" and f["pick"] == "bars" and f["forms"] == ["bars", "dots", "table"]
    close = pick(chart("bar", [["a", 0.90], ["b", 0.95], ["c", 0.97]]))                 # spread 0.07, under a quarter of 0.97
    assert close["forms"] == ["dots", "table"] and close["pick"] == "dots"
    assert pick(chart("strip", [["Qwen", 0.058], ["Random", 0.226]]))["pick"] == "dots"    # the agent's dots fit: its pick


def test_a_line_only_over_an_ordered_x_and_the_table_past_24_names():
    f = pick(chart("line", [[0, 2.31], [50, 2.19], [100, 2.12]]))
    assert f["rule"] == "ordered" and f["pick"] == "line" and "line" in f["forms"] and f["forms"][-1] == "table"
    assert "line" not in pick(chart("strip", PYB))["forms"]                               # names have no order
    assert "line" in pick(chart("bar", [[1, 3], [2, 5], [3, 9]]))["forms"]                # numbers along x do
    many = pick(chart("bar", [[f"layer {i}", i + 1] for i in range(CATS_MAX + 1)]))
    assert many["rule"] == "many" and many["pick"] == "table" and many["forms"] == ["table"]


def test_the_hubs_run_charts_carry_their_form_and_flat_metrics_cost_no_chart():
    rows = [{"name": "plug_bpc", "value": 0.9219, "seed": str(s), "arm": f"v{a}"} for a in range(8) for s in range(5)]
    rows += [{"name": m, "value": v + s / 100, "seed": str(s), "arm": a} for m in "abcde" for a, v in (("x", 1), ("y", 3)) for s in range(3)]
    out = SHOW.run_charts(rows)
    assert [b["metric"] for b in out] == ["plug_bpc", "a", "b", "c", "d"]                  # four drawn, and the flat one beside them
    assert out[0]["form"]["rule"] == "flat" and all(b["form"]["rule"] == "arms" for b in out[1:])


def test_an_experiment_links_to_its_runs_chart_instead_of_drawing_it_again():
    b = {"type": "chart", "metric": "bpb", "title": "bpb", "series": []}
    cells = [{"kind": "experiment", "id": "ex_1", "ref": "ex_1", "task": 7, "charts": [b, {**b, "metric": "own", "title": "own"}]},
             {"kind": "run", "id": "r3", "ref": "code_run:3", "task": 7, "charts": [b]},
             {"kind": "experiment", "id": "ex_2", "ref": "ex_2", "task": 8, "charts": [b]}]       # another task: its own chart
    one_chart_per_metric(cells)
    assert [x["metric"] for x in cells[0]["charts"]] == ["own"] and cells[0]["chart_in"] == [{"metric": "bpb", "cell": "r3", "ref": "code_run:3"}]
    assert cells[1]["charts"] == [b] and "chart_in" not in cells[1] and cells[2]["charts"] == [b]


def test_the_shared_page_draws_the_picked_form_with_names_whole():
    long = "qwen2.5-coder-0.5b through a same-width adapter, 350 steps"
    bars = readonly.show_chart(chart("bar", [["Qwen", 0.058], ["Random", 0.226], [long, 0.131]], y_label="extra error"))
    assert "class=cf-bar" in bars and "…" not in bars and "same-width" in bars and "350 steps" in bars
    assert bars.index(">Random<") < bars.index(">Qwen<")                                  # largest first
    dots = readonly.show_chart(chart("strip", PYB))
    assert "qwen2.5-coder-0.5b</b> is lower by <b>0.3385</b>" in dots and "class=cf-diff" in dots and dots.count("class=cf-mean") == 2
    flat = readonly.run_charts_html({"charts": SHOW.run_charts([{"name": "plug_bpc", "value": 0.9219, "seed": str(s), "arm": "v"} for s in range(4)])})
    assert "<svg class='plot" not in flat and "same in all 4 runs" in flat
    tiny = readonly.show_chart(chart("strip", EQW))
    assert "class=cf-base" in tiny and "The axis counts up from 2.03" in tiny
    assert "cf-info" in tiny and "under 1%" in tiny                                        # the ⓘ says which rule


# ---- review fixes (PR #311): each the same in the app (app.js, run in node) and on the shared page (readonly.py)
import json
import re

from relay.chartform import wire
from relay.tests.test_web import _node, app_files


def _js(call: str):
    """Run app.js's chart code in node on stand-ins for the DOM: -> what `call` returns, as JSON."""
    js, _ = app_files()
    a = js.index("const SERIES_INK = ")
    chunk = js[a:js.index("// one number that never changed", a)]
    tick = js[js.index("function ticks(lo, hi"):js.index("\n}\n", js.index("function ticks(lo, hi")) + 3]
    return _node(r"""
const mk = (tag, props, ...ch) => ({ tag, props: props || {}, ch: ch.flat(Infinity).filter((x) => x != null),
  append(...c) { this.ch.push(...c.flat(Infinity).filter((x) => x != null)); }, addEventListener() {}, setAttribute() {} });
const h = mk, s = mk, i16 = () => null, p16 = () => () => null, short = (t) => String(t), uniq = (xs) => [...new Set(xs)];
const upper = (t) => String(t || "").replace(/^./, (m) => m.toUpperCase());
const shownum = (v) => Number.isInteger(v) ? v.toLocaleString("en-US") : String(+Number(v).toPrecision(4));
globalThis.document = { createElement: () => ({ getContext: () => ({ measureText: (t) => ({ width: String(t).length * 7.4 }) }) }), body: {} };
globalThis.getComputedStyle = () => ({ fontFamily: "sans-serif" });
const walk = (n, out = []) => { if (n && typeof n === "object") { out.push(n); (n.ch || []).forEach((c) => walk(c, out)); } return out; };
const texts = (n) => walk(n).map((x) => x.props.text).filter((t) => t != null).map(String);
""" + tick + chunk + f"\nconsole.log(JSON.stringify({call}));")


def _blk(b, f=None):
    return json.dumps({**b, "form": f or pick(b)})


def test_an_experiment_keeps_its_own_chart_when_its_numbers_are_not_the_runs():
    # Codex on #311: an exploratory run [3, 4] and the experiment's [1, 2] were folded into one, the experiment linking
    # to the other run's numbers
    explore = {"type": "chart", "metric": "loss", "title": "loss", "series": [{"points": [["a", 3], ["a", 4]]}]}
    real = {**explore, "series": [{"points": [["a", 1], ["a", 2]]}]}
    cells = [{"kind": "run", "id": "r1", "ref": "code_run:1", "task": 7, "charts": [explore]},
             {"kind": "experiment", "id": "ex_1", "ref": "ex_1", "task": 7, "charts": [real]}]
    one_chart_per_metric(cells)
    assert cells[1]["charts"] == [real] and "chart_in" not in cells[1]
    twins = [{"kind": "run", "id": "r1", "ref": "code_run:1", "task": 7, "charts": [dict(real)]},          # the same numbers
             {"kind": "run", "id": "r2", "ref": "code_run:2", "task": 7, "charts": [dict(real)]},          # twice: the first holds
             {"kind": "experiment", "id": "ex_1", "ref": "ex_1", "task": 7, "charts": [dict(real)]}]
    one_chart_per_metric(twins)
    assert "charts" not in twins[2] and twins[2]["chart_in"] == [{"metric": "loss", "cell": "r1", "ref": "code_run:1"}]


def test_the_table_shows_every_value_even_when_a_name_repeats_in_a_series():
    b = chart("strip", {"name": "A", "points": [["x", 1], ["x", 9]]}, {"name": "B", "points": [["x", 2], ["x", 8]]})
    f = pick(b)
    assert f["rule"] == "groups" and "table" in f["forms"]
    html = readonly._cf_table(b, readonly._cf_data(b), f)
    assert all(f">{v}" in html or f" {v}<" in html for v in (1, 9, 2, 8)) and "1, 9" in html and "2, 8" in html
    got = _js(f"(() => {{ const b = {_blk(b)}; return texts(cfTable(b, cfData(b), b.form)); }})()")
    assert "1, 9" in got and "2, 8" in got
    many = chart("bar", {"name": "A", "points": [[f"n{i}", i] for i in range(CATS_MAX + 1)] + [["n0", 99]]},
                 {"name": "B", "points": [[f"n{i}", i + 1] for i in range(CATS_MAX + 1)]})
    assert pick(many)["pick"] == "table" and "0, 99" in readonly.show_chart(many)      # past 24 names the table is the form


def test_a_metric_that_changes_after_the_drawn_points_is_never_one_number():
    rows = [{"name": "m", "value": 1 if s < SHOW.POINTS_MAX else 2, "seed": str(s), "arm": "a"} for s in range(SHOW.POINTS_MAX + 1)]
    [b] = SHOW.run_charts(rows)
    assert b["form"]["rule"] != "flat" and b["cut"] == f"Drawn from the first {SHOW.POINTS_MAX} of {SHOW.POINTS_MAX + 1} seeds."
    for blk in (b, {**b, "form": wire(dict(b["form"]))}):                                  # and after the read trims its words
        html = readonly.run_charts_html({"charts": [blk]})
        assert "same in all" not in html and f"Drawn from the first {SHOW.POINTS_MAX} of {SHOW.POINTS_MAX + 1} seeds." in html
    flat = [{"name": "m", "value": 1, "seed": str(s), "arm": "a"} for s in range(250)]
    [b] = SHOW.run_charts(flat)
    assert b["form"]["rule"] == "flat" and b["form"]["n"] == 250 and b["form"]["counts"] == [[1, 250]]
    assert "same in all 250 runs" in readonly.run_charts_html({"charts": [b]})


def test_named_dots_count_up_from_a_printed_base_when_the_spread_is_tiny():
    b = chart("bar", [["a", 2.040], ["b", 2.045]])
    f = pick(b)
    assert f["pick"] == "dots" and f["offset"]
    html = readonly.show_chart(b)
    assert "class=cf-base" in html and "The axis counts up from" in html
    got = _js(f"(() => {{ const b = {_blk(b)}; const r = cfRows(b, cfData(b), b.form, 520, 'dots'); "
              "return { base: r.base, ticks: texts(r.svg).filter((t) => t.startsWith('+')).length }; })()")
    assert got["base"] and got["ticks"] >= 2
    bars = chart("bar", [["Qwen", 0.058], ["Random", 0.226]])
    assert "The axis counts up" not in readonly.show_chart(bars)                           # bars stay from 0


def test_the_seed_table_pairs_real_seeds_and_never_invents_them():
    rows = [{"name": "acc", "value": v, "seed": s, "arm": a} for a, pairs in (("x", [("0", 0.1), ("42", 0.2), ("7", 0.3)]),
                                                                              ("y", [("42", 0.5), ("0", 0.6)])) for s, v in pairs]
    [b] = SHOW.run_charts(rows)
    assert b["series"][0]["seeds"] == ["0", "42", "7", "42", "0"]
    html = readonly._cf_table(b, readonly._cf_data(b), b["form"])
    body = re.findall(r"<tr>(.*?)</tr>", html.split("<tbody>")[1])
    cells = [re.findall(r"<td[^>]*>(.*?)</td>", r) for r in body]
    assert cells[:3] == [["0", "0.1", "0.6"], ["7", "0.3", "–"], ["42", "0.2", "0.5"]], cells
    got = _js(f"(() => {{ const b = {_blk(b, b['form'])}; const t = cfTable(b, cfData(b), b.form); "
              "return walk(t).filter((n) => n.tag === 'tr').map((r) => r.ch.map((c) => String(c.props.text))); })()")
    assert got[1:4] == [["0", "0.1", "0.6"], ["7", "0.3", "–"], ["42", "0.2", "0.5"]], got
    agent = chart("strip", PYB)                                                            # an agent's dots: no seeds known
    html = readonly._cf_table(agent, readonly._cf_data(agent), pick(agent))
    assert ">Seed<" not in html and ">Values<" in html
    got = _js(f"(() => {{ const b = {_blk(agent)}; return texts(cfTable(b, cfData(b), b.form)); }})()")
    assert "Seed" not in got and "Values" in got


def test_a_line_runs_through_its_points_in_x_order():
    b = chart("bar", [[3, 9], [1, 1], [2, 4]])
    f = pick(b)
    assert "line" in f["forms"]
    svg, _ = readonly._cf_line(b, readonly._cf_data(b), f, False)
    xs = [float(p.split(",")[0]) for p in re.search(r"<polyline class=cf-line points='([^']*)'", svg).group(1).split()]
    assert xs == sorted(xs) and re.search(r"<text class=cf-v [^>]*>9</text>", svg)
    got = _js(f"(() => {{ const b = {_blk(b)}; const r = cfLine(b, cfData(b), b.form, 520, false, () => {{}}); "
              "const n = walk(r.svg); return { pts: n.find((x) => x.tag === 'polyline').props.points, end: n.filter((x) => x.props.class === 'cf-v').map((x) => x.props.text) }; })()")
    xs = [float(p.split(",")[0]) for p in got["pts"].split()]
    assert xs == sorted(xs) and got["end"] == ["9"]


# ---- a chart against its baseline (Dec 22: five arms of code perplexity drawn as bars from 0 all looked the same, and a
# reader took "taller" for better; the baseline beat every arm)
from relay.chartform import versus_says

SURGERY = arms(("untouched Pythia", [13.7866, 11.5740, 7.6423, 9.5538, 5.1723]),
               ("1 layer", [13.8241, 11.5746, 7.7032, 9.5732, 5.1804]),
               ("3 neighbouring layers", [13.8262, 11.5555, 7.6442, 9.5907, 5.1995]),
               ("3 scattered layers", [13.8967, 11.6350, 7.6975, 9.6429, 5.1965]),
               ("3 random layers", [13.9750, 11.6974, 7.7324, 9.6891, 5.2301]))


def test_bars_of_arm_means_are_judged_by_the_means_spread_not_the_seeds():
    f = pick(chart("bar", SURGERY))                     # seeds from 5.2 to 14.0, means from 9.546 to 9.665
    assert f["rule"] == "arms" and "bars" not in f["forms"] and f["pick"] == "dots" and "asked for bars" in f["why"]
    assert "bars" in pick(chart("strip", PYB))["forms"]  # means 0.873 and 0.534: bars from 0 show that


def test_a_chart_with_a_baseline_is_drawn_as_each_names_difference_from_it():
    f = pick(chart("bar", SURGERY, baseline="untouched Pythia", better="lower"))
    assert f["pick"] == "versus" and f["forms"][0] == "versus" and f["forms"][-1] == "table"
    vs = f["versus"]
    assert vs["base"] == "untouched Pythia" and round(vs["value"], 4) == 9.5458 and vs["better"] == "lower"
    assert [r["name"] for r in vs["rows"]] == ["3 neighbouring layers", "1 layer", "3 scattered layers", "3 random layers"]
    assert [round(r["d"], 3) for r in vs["rows"]] == [0.017, 0.025, 0.068, 0.119]
    assert versus_says(vs) == "None of the 4 beat untouched Pythia on average."
    assert "Differences from untouched Pythia" in f["why"] and "mean of its 5 seeds" in f["why"]
    g2 = [["untouched Pythia", 11.5740], ["3 neighbouring layers", 11.5555], ["1 layer", 11.5746], ["3 scattered layers", 11.6350]]
    one = pick(chart("bar", g2, baseline="untouched Pythia", better="lower"))
    assert one["rule"] == "named" and one["versus"]["rows"][0]["name"] == "3 neighbouring layers" and one["versus"]["rows"][0]["d"] < 0
    assert versus_says(one["versus"]) == "3 neighbouring layers beat untouched Pythia, the other 2 didn't."
    hi = pick(chart("bar", g2, baseline="untouched Pythia", better="higher"))["versus"]
    assert [r["name"] for r in hi["rows"]][0] == "3 scattered layers" and versus_says(hi) == "2 of 3 beat untouched Pythia."
    plain = pick(chart("bar", g2, baseline="untouched Pythia"))["versus"]      # which way is better not said: no "beat"
    assert plain["better"] is None and versus_says(plain) == "2 of 3 are above untouched Pythia."
    says = lambda pts, better=None: versus_says(pick(chart("bar", pts, baseline="A", better=better))["versus"])
    assert says([["A", 1], ["B", 2], ["C", 0.5]]) == "1 of 2 is above A."
    assert says([["A", 1], ["B", 2]]) == "B is above A." and says([["A", 1], ["B", 0.5]]) == "B is below A."
    assert says([["A", 1], ["B", 2], ["C", 3]]) == "Both are above A." and says([["A", 1], ["B", 2], ["C", 3]], "higher") == "Both beat A."
    assert says([["A", 1], ["B", 2], ["C", 3]], "lower") == "Neither beat A." and says([["A", 1], ["B", 2]], "lower") == "B didn't beat A."
    assert says([["A", 1], ["B", 0.5], ["C", 3]], "lower") == "B beat A, the other didn't."
    two = pick(chart("strip", PYB, baseline="pythia-160m", better="lower"))      # two arms: the dots and their difference say it
    assert two["pick"] == "dots" and "versus" not in two and two["diff"]


def test_a_baseline_must_be_one_of_the_charts_names_and_better_lower_or_higher():
    import pytest
    with pytest.raises(SHOW.ShowError, match="baseline: one of the chart's names"):
        chart("bar", SURGERY, baseline="Pythia")
    with pytest.raises(SHOW.ShowError, match="better: lower or higher"):
        chart("bar", SURGERY, baseline="untouched Pythia", better="down")
    assert "baseline?, better?: lower|higher" in SHOW.DESCRIPTION


def test_a_runs_chart_of_its_declared_metric_is_drawn_against_the_declared_baseline():
    rows = [{"name": "code_perplexity", "value": v, "seed": str(i + 1), "arm": a} for a, vs in
            (("pythia_original", [13.7866, 11.5740, 7.6423]), ("adjacent_layers", [13.8262, 11.5555, 7.6442]),
             ("scattered_layers", [13.8967, 11.6350, 7.6975])) for i, v in enumerate(vs)]
    b = SHOW.run_charts(rows, {"metric": "code_perplexity", "arm": "adjacent_layers", "baseline": "pythia_original", "higher": False})[0]
    assert b["baseline"] == "pythia original" and b["better"] == "lower" and b["form"]["pick"] == "versus"
    assert versus_says(b["form"]["versus"]) == "Neither beat pythia original on average."
    rows = [{"name": "acc", "value": v + i / 100, "seed": str(i), "arm": a} for a, v in ((None, 0.5), ("tuned", 0.6), ("other", 0.55)) for i in range(3)]
    b = SHOW.run_charts(rows, {"metric": "acc", "arm": "tuned", "baseline": None, "bar": 0.58, "higher": True})[0]
    assert "baseline" not in b and b["form"]["pick"] != "versus"          # a test against a bar: rows with no arm aren't its baseline


def test_the_app_and_the_shared_page_draw_the_differences_and_say_the_same():
    b = chart("bar", SURGERY, baseline="untouched Pythia", better="lower")
    page = readonly.show_chart(b)
    assert "class='cf-bar cf-vbar'" in page and "class=cf-zero" in page and ">+0.017<" in page and ">+0.119<" in page
    assert "<b>None of the 4 beat untouched Pythia on average.</b>" in page and "lower is better, bars to the right are worse" in page
    assert "untouched Pythia, 9.546" in page and page.index("3 neighbouring layers") < page.index("3 random layers")
    f = wire(pick(b))
    got = _js(f"(() => {{ const b = {_blk(b, f)}; const r = cfVersus(b, cfData(b), b.form, 560); "
              f"return {{ says: cfVersusSays(b.form.versus), t: texts(r.svg) }}; }})()")
    assert got["says"] == versus_says(f["versus"])
    assert "+0.017" in got["t"] and "+0.119" in got["t"] and "untouched Pythia, 9.546" in got["t"]
    win = chart("bar", [["base", 10.0], ["a", 9.9], ["b", 10.2]], baseline="base", better="lower")
    t = _js(f"(() => {{ const b = {_blk(win)}; return texts(cfVersus(b, cfData(b), b.form, 560).svg); }})()")
    assert t == ["base, 10", "a", "−0.100", "b", "+0.200"]        # 3 significant digits of the largest gap
    assert ">−0.100<" in readonly.show_chart(win) and ">+0.200<" in readonly.show_chart(win)
    small = chart("bar", [["base", 1000.5], ["B", 1000.8], ["C", 1000.2], ["D", 1000.9]], baseline="base", better="lower")
    t = _js(f"(() => {{ const b = {_blk(small)}; return texts(cfVersus(b, cfData(b), b.form, 560).svg); }})()")
    assert [x for x in t if x[0] in "+−"] == ["−0.300", "+0.300", "+0.400"] and ">−0.300<" in readonly.show_chart(small)
    narrow = chart("bar", [["base", 1.0], ["learning rate warmup with cosine decay one", 1.0113], ["learning rate warmup with cosine decay two", 0.9887]],
                   baseline="base", better="lower")
    for W in (260, 320):                                        # every label inside the chart, however narrow
        got = _js(f"(() => {{ const b = {_blk(narrow)}; const r = cfVersus(b, cfData(b), b.form, {W}); "
                  f"return walk(r.svg).filter((n) => n.tag === 'text' && /^[+−]/.test(n.props.text)).map((n) => [+n.props.x, n.props['text-anchor'], n.props.text]); }})()")
        for x, anchor, txt in got:
            w = len(txt) * 7.4
            assert (x + w if anchor == "start" else x) <= W and (x - w if anchor == "end" else x) >= 0, (W, x, anchor, txt)
    # the direction words go with the differences only: under dots they'd be false
    dots = _js(f"(() => {{ const b = {_blk(b, f)}; return b.form.pick; }})()")
    assert dots == "versus" and "bars to the right" not in readonly.show_chart({**b, "form": {**pick(b), "pick": "dots"}})
