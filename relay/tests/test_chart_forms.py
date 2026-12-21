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
