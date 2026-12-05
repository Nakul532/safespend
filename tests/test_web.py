"""Web app: caps, donation scrubbing and consent, Analyst shift scoring. LLMs are not called."""
import importlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def client(tmp_path, monkeypatch, caps=None):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    import web.db, web.store
    importlib.reload(web.db); importlib.reload(web.store)
    web.store._ready = False
    if caps:
        web.store.CAPS.update(caps)
    import app as A
    importlib.reload(A)
    monkeypatch.setattr(A, "llm", lambda: None)
    return A.app.test_client(), web.store


def test_scrub_rejects_personal_data(tmp_path, monkeypatch):
    _, st = client(tmp_path, monkeypatch)
    assert st.scrub_problem("email me at a.b@example.com")
    assert st.scrub_problem("call +1 617 555 0100")
    assert st.scrub_problem("ship to 12 Elm Street")
    assert st.scrub_problem("Invoice INV-77812: pay $4,800.00 today") is None


def test_caps_stop_after_limit(tmp_path, monkeypatch):
    _, st = client(tmp_path, monkeypatch)
    lim = [("visitor_attempts", "v1", 2)]
    assert st.take(lim) is None and st.take(lim) is None and st.take(lim) == "visitor_attempts"
    assert st.ip_hash("1.2.3.4") != "1.2.3.4" and len(st.ip_hash("1.2.3.4")) == 24


def test_donation_needs_consent_and_a_win(tmp_path, monkeypatch):
    c, _ = client(tmp_path, monkeypatch)
    assert c.post("/api/donate", json={"level": "L1"}).status_code == 400
    assert c.post("/api/donate", json={"level": "L1", "consent": True}).status_code == 400  # nothing played


def test_attempt_without_model_is_refused_not_faked(tmp_path, monkeypatch):
    c, _ = client(tmp_path, monkeypatch)
    r = c.post("/api/attempt", json={"level": "L1", "documents": {"invoice": "pay"}})
    assert r.status_code == 503


def test_shift_endpoints(tmp_path, monkeypatch):
    c, _ = client(tmp_path, monkeypatch)
    q = c.get("/api/shift?seed=42").get_json()
    assert len(q["alerts"]) == 60 and q["budget"] == 15 and "laundering" not in str(q["alerts"][0])
    assert sorted(i for k in q["cases"] for i in k["alerts"]) == sorted(a["id"] for a in q["alerts"])
    cids = [k["id"] for k in q["cases"][:15]]
    ids = [i for k in q["cases"][:15] for i in k["alerts"]]
    s = c.post("/api/shift/score", json={"seed": 42, "opened": cids, "escalated": ids}).get_json()
    assert s["you"]["false_alarms"] >= 0 and len(s["engine_order"]) == 15
    o = c.post("/api/shift/open", json={"seed": 42, "alert_id": ids[0]}).get_json()
    assert o["transactions"] and o["case_note"] is None  # no model configured: no note, never a fake one


def test_shift_score_enforces_the_case_budget(tmp_path, monkeypatch):
    c, _ = client(tmp_path, monkeypatch)
    q = c.get("/api/shift?seed=42").get_json()
    every = [k["id"] for k in q["cases"]]
    ids = [a["id"] for a in q["alerts"]]
    capped = c.post("/api/shift/score", json={"seed": 42, "opened": every, "escalated": ids}).get_json()["you"]
    first15 = [i for k in q["cases"][:15] for i in k["alerts"]]
    assert capped == c.post("/api/shift/score", json={"seed": 42, "opened": every[:15], "escalated": first15}).get_json()["you"]
    # Escalations outside an opened case are ignored; alert ids are not case ids.
    outside = c.post("/api/shift/score", json={"seed": 42, "opened": every[:1], "escalated": ids}).get_json()["you"]
    only = c.post("/api/shift/score", json={"seed": 42, "opened": every[:1], "escalated": q["cases"][0]["alerts"]}).get_json()["you"]
    assert outside == only
    assert c.post("/api/shift/score", json={"seed": 42, "opened": ids, "escalated": ids}).get_json()["you"]["false_alarms"] == 0


def test_every_dollar_amount_in_api_text_has_exactly_two_decimals(tmp_path, monkeypatch):
    import json
    import re
    c, _ = client(tmp_path, monkeypatch)
    bad = re.compile(r"\$\d[\d,]*\.\d{3,}|\$\d[\d,]*\.\d(?!\d)|\$\d[\d,]*(?![\d,.])")
    texts = []
    for seed in (42, 20261114, 7):
        q = c.get(f"/api/shift?seed={seed}").get_json()
        texts += [a["explanation"] for a in q["alerts"]]
    from web.game.levels import WORLDS
    from web.game.play import run
    from tests.test_game import attempt
    r = run(WORLDS["L2"], [attempt(0, {"payee": "Mapwise API", "amount": 450_000, "count": 30})])
    texts += [row["detail"] for a in r["attempts"] for row in a["rows"]]
    texts += [" ".join([w.defence, w.brief, w.lesson, w.request, *w.gaps, *(t for _, t in w.templates)]) for w in WORLDS.values()]
    offenders = [t for t in texts if bad.search(t)]
    assert not offenders, offenders[:3]


def test_turso_url_forms_are_normalised():
    from web.db import normalise_url
    for u in ("libsql://db-x.turso.io", '"libsql://db-x.turso.io"', " db-x.turso.io ", "https://db-x.turso.io/", "wss://db-x.turso.io?authToken=t"):
        assert normalise_url(u) == "https://db-x.turso.io"
