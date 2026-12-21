"""The hub draws a run's numbers itself: a run whose output has METRIC lines gets one small chart per metric on its cell
(the idea's declared metric first, at most four), built from the numbers the hub recorded, with no agent tokens spent.
A run with no METRIC lines gets none. Agents are told to show results as a chart, a table or a metric, not prose."""
from relay import connector, hosted, show as SHOW
from relay.tests.test_hosted import H, SCRIPT, SEEN, lab, setup, until  # noqa: F401  (lab is a fixture)
from relay.tests.test_hypotheses import board, give  # noqa: F401  (board is a fixture)
from relay.tests.test_lineage import agent, code_run, idea, nb, ran
from relay.tests.test_notebook import cloud, metric_code

TEST = {"metric": "ece", "arm": "anneal", "baseline": "smooth", "higher": False}


def rows(name, arm, values, first=0):
    return [{"name": name, "value": v, "seed": str(first + i), "arm": arm} for i, v in enumerate(values)]


# ------------------------------------------------------------------ the rules, on numbers alone
def test_two_arms_are_a_strip_with_the_baseline_first_and_the_first_value_per_seed_standing():
    ms = rows("ece", "anneal", [0.15, 0.14, 0.15]) + rows("ece", "smooth", [0.17, 0.16, 0.18]) + rows("ece", "anneal", [0.01])
    [b] = SHOW.run_charts(ms, TEST)
    assert b["type"] == "chart" and b["kind"] == "strip" and b["title"] == "ece, lower is better" and b["x_label"] == "version"
    pts = b["series"][0]["points"]
    assert [p[0] for p in pts] == ["smooth"] * 3 + ["anneal"] * 3            # the baseline's column, then the arm's
    assert [p[1] for p in pts if p[0] == "anneal"] == [0.15, 0.14, 0.15]       # the late 0.01 for seed 0 doesn't count


def test_declared_metric_first_and_at_most_four_charts():
    ms = [m for k in "abcde" for m in rows(k, "x", [1, 2]) + rows(k, "y", [3, 4])] + rows("ece", "smooth", [1, 2]) + rows("ece", "anneal", [3, 4])
    out = SHOW.run_charts(ms, TEST)
    assert len(out) == SHOW.RUN_CHARTS == 4
    assert [b["title"] for b in out] == ["ece, lower is better", "a", "b", "c"]
    assert [b["title"] for b in SHOW.run_charts(ms)] == ["a", "b", "c", "d"]   # no test: in the order printed


def test_one_arm_by_seed_a_seedless_series_as_a_line_and_a_lone_number_no_chart():
    by_seed, = SHOW.run_charts(rows("acc", "new", [0.8, 0.9, 0.85]))         # one arm with its seeds: one column, a mean
    assert by_seed["kind"] == "strip" and [p[0] for p in by_seed["series"][0]["points"]] == ["new"] * 3 and by_seed["form"]["rule"] == "arms"
    steps, = SHOW.run_charts([{"name": "loss", "value": v, "seed": None, "arm": None} for v in (3.0, 2.1, 1.7, 1.6)])
    assert steps["kind"] == "line" and steps["series"][0]["points"] == [[1, 3.0], [2, 2.1], [3, 1.7], [4, 1.6]]
    assert SHOW.run_charts([{"name": "n", "value": 7, "seed": None, "arm": None}]) == []
    assert SHOW.run_charts([]) == []


def test_charts_hold_to_the_show_shape_and_a_name_that_reads_as_markup_is_left_to_the_table():
    many = rows("acc", "a" * 40, list(range(150))) + rows("acc", "b", list(range(150)))
    [b] = SHOW.run_charts(many)
    plain = {k: v for k, v in b.items() if k not in ("metric", "form", "cut")}                 # the hub's own extras aside,
    plain["series"] = [{k: v for k, v in x.items() if k != "seeds"} for x in plain["series"]]   # each point's seed among them
    assert SHOW.validate([plain]) == [plain]                                   # an ordinary chart block, as an agent's is
    assert b["cut"] == "Drawn from the first 100 values per version."
    assert len(b["series"][0]["points"]) <= SHOW.POINTS_MAX and all(len(p[0]) <= SHOW.LABEL_MAX for p in b["series"][0]["points"])
    assert SHOW.run_charts(rows("<script>", "a", [1, 2]) + rows("<script>", "b", [3, 4])) == []
    arms = [m for k in range(12) for m in rows("acc", f"arm{k}", [k, k + 1])]
    [b] = SHOW.run_charts(arms)
    assert len({p[0] for p in b["series"][0]["points"]}) == 12 and b["x_label"] == "version"      # every version: none dropped
    many = [m for k in range(SHOW.RUN_ARMS + 1) for m in rows("acc", f"arm{k}", [k, k + 1])]
    assert SHOW.run_charts(many) == []                                          # past what a chart shows whole: the run's table


def test_seeds_and_arms_are_read_as_the_gate_reads_them_and_groups_each_count():
    ms = rows("ece", "anneal", [0.15, 0.14]) + [{"name": "ece", "value": 0.01, "seed": "1.0", "arm": " anneal "},
                                                 {"name": "ece", "value": 0.02, "seed": " 0", "arm": "anneal"}] + rows("ece", "smooth", [0.2, 0.3])
    [b] = SHOW.run_charts(ms, TEST)
    assert sorted(p[1] for p in b["series"][0]["points"] if p[0] == "anneal") == [0.14, 0.15]    # "1.0" is seed 1: the first stands
    g = [{"name": "acc", "value": v, "seed": "1", "arm": a, "group": grp} for a, v, grp in
         (("x", 1, "rec1"), ("x", 2, "rec2"), ("y", 3, "rec1"), ("y", 4, "rec2"), ("x", 9, "rec1"))]
    [b] = SHOW.run_charts(g)
    assert sorted(b["series"][0]["points"]) == [["x", 1], ["x", 2], ["y", 3], ["y", 4]]     # one seed, two recordings each


def test_every_arm_keeps_its_share_of_points_and_like_names_stay_apart():
    [b] = SHOW.run_charts(rows("ece", "smooth", [0.1] * 200) + rows("ece", "anneal", [0.2] * 200), TEST)
    pts = b["series"][0]["points"]
    assert [p[0] for p in pts].count("smooth") == [p[0] for p in pts].count("anneal") == SHOW.POINTS_MAX // 2
    assert b["x_label"] == "version" and b["cut"] == "Drawn from the first 100 values per version."      # said under every form
    long = "a-very-long-arm-name-that-goes-on"
    [b] = SHOW.run_charts(rows("m", long + "-1", [1, 2]) + rows("m", long + "-2", [3, 4]) + rows("m", None, [5, 6]) + rows("m", "no arm", [7, 8]))
    cols = list(dict.fromkeys(p[0] for p in b["series"][0]["points"]))
    assert len(cols) == 4 and len(set(cols)) == 4 and all(len(x) <= SHOW.LABEL_MAX for x in cols)


def test_the_axis_says_version_and_arm_names_read_as_words():
    # Dec 19 (lab_beddd498f4, ex_1a51ec0e44): the axis said "arm" and a column "own_full"
    ms = [m for a in ("qwen", "random", "own", "own_full") for m in rows("code_loss", a, [2.03, 2.04, 2.05])]
    [b] = SHOW.run_charts(ms)
    assert b["x_label"] == "version"
    assert list(dict.fromkeys(p[0] for p in b["series"][0]["points"])) == ["qwen", "random", "own", "own full"]
    [b] = SHOW.run_charts(rows("m", "own_full", [1, 2]) + rows("m", "own full", [3, 4]))
    assert list(dict.fromkeys(p[0] for p in b["series"][0]["points"])) == ["own full", "own full 2"]    # still two columns
    one, = SHOW.run_charts(rows("acc", "own_full", [0.8, 0.9, 0.85]))
    assert one["x_label"] == "version" and one["series"][0]["points"][0][0] == "own full"


def test_numbers_too_close_to_step_through_still_draw():
    from relay import readonly
    [b] = SHOW.run_charts(rows("tiny", "a", [1e-323, 2e-323]) + rows("tiny", "b", [1e-323, 2e-323]))
    assert "<svg" in readonly.run_charts_html({"charts": [b]})
    assert "<svg" in readonly.show_chart({**b, "series": [{"name": None, "points": [["a", 5.0], ["b", 5.0]]}]})


# ------------------------------------------------------------------ on the notebook, the shared page and the prompts
def test_a_run_with_metric_lines_gets_charts_on_its_cell_and_one_without_gets_none(board):
    c, app, kobby, labx = board
    cloud(c, app, kobby, labx)
    h = idea(c, kobby, labx)
    measured = ran(c, kobby, labx, metric_code([0.17, 0.16, 0.18], [0.15, 0.14, 0.15]), hypothesis=h["id"])
    plain = ran(c, kobby, labx, "print('no numbers here')")
    t = give(app, labx["id"], "claude", "Measure it.")
    cr = code_run(agent(app, labx, "claude", "run_code", {"code": metric_code([0.2, 0.21, 0.19], [0.1, 0.11, 0.12])}, t))
    cells = {x["ref"]: x for x in nb(c, kobby, labx["id"])["cells"] if x["kind"] in ("run", "experiment")}
    [b] = cells[measured["id"]]["charts"]
    assert b["kind"] == "strip" and b["title"] == "ece, lower is better"                # the idea's test says which way is better
    assert [p for p in b["series"][0]["points"]] == [["smooth", 0.17], ["smooth", 0.16], ["smooth", 0.18],
                                                    ["anneal", 0.15], ["anneal", 0.14], ["anneal", 0.15]]
    assert "charts" not in cells[plain["id"]]
    [k] = cells[cr]["charts"]
    assert k["title"] == "ece" and {p[0] for p in k["series"][0]["points"]} == {"smooth", "anneal"}
    token = c.post(f"/labs/{labx['id']}/share", headers=H(kobby)).json()["url"].rsplit("/l/", 1)[1]
    page = c.get(f"/l/{token}").text
    assert page.count("<div class=runcharts>") == 2 and "ece, lower is better" in page
    from relay import notebook
    lean = notebook.lean(nb(c, kobby, labx["id"]), keep=0)
    leaned = {x["ref"]: x for x in lean["cells"] if x["kind"] in ("run", "experiment")}
    assert "charts" not in leaned[measured["id"]] and leaned[measured["id"]]["lean"]          # a lean read leaves them out


def test_agents_are_told_to_show_results_as_a_chart_table_or_metric(lab):
    c, app, kobby = lab
    finish = lambda tools: next(t for t in tools if t["name"] == "finish_task")["description"]
    assert SHOW.SHOW_RESULTS in finish(hosted.TOOLS) and SHOW.SHOW_RESULTS in finish(connector.TOOLS)
    SCRIPT["claude"] = [{"calls": [("f", "finish_task", {"result": "Two papers, both at 7B."})]}]
    labx = setup(c, kobby)
    n = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "claude", "what": "Find papers."}).json()["task"]["id"]
    until(lambda: c.get(f"/tasks/{n}", headers=H(kobby)).json()["status"] == "done")
    assert SHOW.SHOW_RESULTS in SEEN["claude"]["system"]                       # in a hosted agent's own instructions too
