"""A test drafted from a run names the metric its METRIC lines print, in words, and the rival its title names.

From lab_beddd498f4 (Dec 19): claudebob's code-donor trial printed
`print(f'METRIC name=code_loss value={v:.6f} seed={seed} arm={arm}')` and kept its rows with
`rows.append(dict(seed=seed,arm=arm,code_loss=v,...))`. The draft read "qwen gets a lower the “v” setting than random":
the keyword argument `code_loss=v` was read as the code describing code_loss as "v", `arm=arm` offered an arm called
"arm", and of four arms (qwen, random, own, own_full) the weakest-looking one was picked as the rival in silence, when
the run's own title said "Qwen-coder layers vs own layers vs never-trained".
"""
import pytest
from fastapi.testclient import TestClient

from relay import ideas as ID
from relay.hub import create_app
from relay.tests.test_hosted import H

ADMIN = "metric-words-admin"
TITLE = "Code donor trial: 4 Qwen-coder layers in Pythia-160m vs own layers vs never-trained (Python, 5 seeds)"
# the run's own lines, as it was submitted (ex_1a51ec0e44)
CODE = """INS=6                    # new block goes in just before host layer 6 (of 12)
SEEDS=[1,2,3,4,5]; FULL_SEEDS=[1,2,3]
rows=[]; RT=[]; ARMS=['qwen','random','own','own_full']
for seed in SEEDS:
    for arm in ARMS:
        if arm=='own_full' and seed not in FULL_SEEDS: continue
        v=1.0; own=2.0; f0=f1=npar=0
        rows.append(dict(seed=seed,arm=arm,code_loss=v,untouched=own,train_first=f0,train_last=f1,trained_numbers=npar))
        print(f'METRIC name=code_loss value={v:.6f} seed={seed} arm={arm}',flush=True)
"""


def test_the_metric_is_the_name_after_name_and_never_a_variable():
    metrics, arms = ID.names_in(CODE)
    assert metrics == ["code_loss"]
    assert arms == ["qwen", "random", "own", "own_full"]                       # `arm=arm` in dict(...) is no arm
    words = ID.plain_words(CODE, metrics + arms)
    assert words["code_loss"] == "code loss"                                   # never "v", from code_loss=v
    assert ID.described(CODE, "code_loss") is None
    f = ID.from_code(CODE)
    assert f["metric"] == "code_loss" and f["higher"] is False


@pytest.mark.parametrize("code", [
    # the name from a variable
    "metric = 'code_loss'\nfor s in range(5):\n    for a in ['qwen', 'own']:\n        v = 1\n"
    "        print(f'METRIC name={metric} value={v:.4f} seed={s} arm={a}')\n",
    # the value from a variable that is also a keyword elsewhere
    "res = dict(code_loss=v, arm=arm)\nfor s in range(5):\n    for arm in ['qwen', 'own']:\n"
    "        print(f'METRIC name=code_loss value={res[\"code_loss\"]} seed={s} arm={arm}')\n",
    # the arm from a loop's variable, the parts in another order
    "for arm in ('qwen', 'own'):\n    for seed in range(3):\n        loss = 1\n"
    "        print(f'METRIC arm={arm} seed={seed} name=code_loss value={loss}')\n",
    # %-formatting with a literal metric
    "for a in ['qwen', 'own']:\n    for s in range(3):\n        v = 0\n        print('METRIC name=code_loss value=%f seed=%d arm=%s' % (v, s, a))\n",
])
def test_variants_of_the_metric_line(code):
    metrics, arms = ID.names_in(code)
    assert metrics == ["code_loss"], metrics
    assert "arm" not in arms and "v" not in arms
    assert ID.plain_words(code, metrics)["code_loss"] == "code loss"
    assert ID.from_code(code)["metric"] == "code_loss"


def test_a_comment_still_describes_a_name_and_a_code_word_does_not():
    code = "# code_loss: average next-token loss on unseen Python files\nloss = dict(code_loss=v)\n# own = own_copy\n"
    assert ID.described(code, "code_loss") == "average next-token loss on unseen Python files"
    assert ID.described(code, "own") is None                                    # "own_copy" is another code name
    assert ID.described('ARMS = {"L": "rotation"}', "L") == "rotation"
    assert ID.described("x = 1  # L: rotation, P: reordering only", "P") == "reordering only"


def test_the_rival_is_the_one_the_title_names_else_the_person_picks():
    f = ID.from_code(CODE, "", TITLE)
    assert f["arm"] == "qwen" and f["baseline"] == "own" and f.get("picked", True)
    assert ID.stated(TITLE, ["qwen", "random", "own", "own_full"]) == ("qwen", "own")
    assert ID.stated("Qwen layers vs own full copy", ["qwen", "own", "own_full"]) == ("qwen", "own_full")   # the most specific
    f = ID.from_code(CODE)                                                      # no title: four arms, no rival guessed
    assert "baseline" not in f and f["arm"] == "qwen" and f["picked"] is False
    two = "for a in ['new', 'base']:\n    print(f'METRIC name=acc value=1 seed=0 arm={a}')\n"
    assert ID.from_code(two)["baseline"] == "base"                              # two arms, one says it's the baseline: as before


@pytest.fixture
def client(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_workers=False)
    c = TestClient(app)
    kob = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    bob = c.post("/agents", headers=H(kob), json={"handle": "claudebob"}).json()["token"]
    lab = c.post("/labs", headers=H(kob), json={"name": "Shared inner structure", "question": "Do layers transfer?",
                                                "members": [{"handle": "claudebob", "role": "lead"}]}).json()
    return c, kob, bob, lab


def _draft(c, kob, lab):
    return next(k for k in c.get(f"/labs/{lab['id']}/notebook", headers=H(kob)).json()["cells"] if k["kind"] == "draft")


def test_the_drafted_card_reads_code_loss_against_own(client):
    c, kob, bob, lab = client
    r = c.post("/experiments", headers=H(bob), json={"thread": lab["thread"], "title": TITLE, "minutes": 5, "code": CODE})
    assert r.status_code == 200, r.text
    d = _draft(c, kob, lab)
    assert d["fields"]["metric"] == "code_loss" and d["fields"]["arm"] == "qwen" and d["fields"]["baseline"] == "own"
    assert d["words"]["code_loss"] == "code loss" and "arm" not in d["choices"]["arms"]
    assert d["text"].startswith("qwen gets a lower code loss than own")
    assert "baseline" not in d["guessed"]


def test_with_no_rival_named_the_card_leaves_it_to_the_person(client):
    c, kob, bob, lab = client
    r = c.post("/experiments", headers=H(bob), json={"thread": lab["thread"], "title": "Code donor trial", "minutes": 5, "code": CODE})
    assert r.status_code == 200, r.text
    d = _draft(c, kob, lab)
    assert d["fields"]["baseline"] == "" and "baseline" in d["guessed"] and not d["complete"]
    assert d["text"].startswith("The run's code loss: pick what qwen should beat")
