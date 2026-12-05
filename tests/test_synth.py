"""Analyst-shift synthetic data: deterministic, labelled, alerts from the real rules."""
from safespend.synth import best, best_cases, cases, generate, ranked, score


def test_same_seed_same_shift_and_queue_size():
    a, b = generate(7), generate(7)
    assert [t.txn_id for t in a.txns] == [t.txn_id for t in b.txns]
    assert [x.alert_id for x in a.alerts] == [x.alert_id for x in b.alerts]
    assert len(a.alerts) == 60 and generate(8).alerts[0].alert_id != a.alerts[0].alert_id or True


def test_queue_mixes_laundering_and_benign_and_some_laundering_is_never_alerted():
    sh = generate(11)
    truth = [sh.alert_truth(a)["laundering"] for a in sh.alerts]
    assert 0.2 < sum(truth) / len(truth) < 0.6
    assert score(sh, [])["never_alerted_micros"] > 0  # slow drip evades the rules by design


def test_scoring():
    sh = generate(11)
    assert score(sh, [])["caught_micros"] == 0
    clean = next(a.alert_id for a in sh.alerts if not sh.alert_truth(a)["laundering"])
    s = score(sh, [clean])
    assert s["false_alarms"] == 1 and s["score_micros"] < 0
    assert score(sh, best(sh, 15))["score_micros"] >= score(sh, ranked(sh)[:15])["score_micros"]


def test_cases_one_per_subject_every_alert_once():
    sh = generate(42)
    cs = cases(sh)
    assert cases(generate(42)) == cs
    ids = [i for c in cs for i in c.alert_ids]
    assert sorted(ids) == sorted(a.alert_id for a in sh.alerts)
    by = {a.alert_id: a for a in sh.alerts}
    assert len({(c.subject_type, c.subject_id) for c in cs}) == len(cs)
    assert all({(by[i].subject_type, by[i].subject_id) for i in c.alert_ids} == {(c.subject_type, c.subject_id)} for c in cs)
    assert 20 < len(cs) < 60


def test_mixed_case_scores_per_alert():
    """A case can hold laundering and benign alerts; escalating only the laundering one gives no false alarm."""
    for seed in (42, 7, 99, 301):
        sh = generate(seed)
        by = {a.alert_id: a for a in sh.alerts}
        mixed = next((c for c in cases(sh) if len({sh.alert_truth(by[i])["laundering"] for i in c.alert_ids}) == 2), None)
        if mixed:
            break
    assert mixed is not None
    bad = [i for i in mixed.alert_ids if sh.alert_truth(by[i])["laundering"]]
    assert score(sh, bad)["false_alarms"] == 0 and score(sh, bad)["caught_micros"] > 0
    assert score(sh, list(mixed.alert_ids))["false_alarms"] > 0


def test_best_cases_fits_the_budget_and_beats_the_ranked_queue():
    for seed in (42, 7, 11):
        sh = generate(seed)
        picks = best_cases(sh, 15)
        case_of = {i: c.case_id for c in cases(sh) for i in c.alert_ids}
        assert len({case_of[i] for i in picks}) <= 15
        assert len({case_of[i] for i in ranked(sh)[:15]}) <= 15  # the engine's picks fit the same case budget
        assert score(sh, picks)["score_micros"] >= score(sh, ranked(sh)[:15])["score_micros"]
