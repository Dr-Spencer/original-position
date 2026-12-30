"""Plays a whole game over HTTP against a running server.

python test_game.py                      runs the checks
python test_game.py --join CODE 5        adds 5 robot players to a real game, handy for trying it alone
"""
import json
import random
import sys
import threading
import time
import urllib.error
import urllib.request

from content import PEOPLE

BASE = "http://127.0.0.1:8000"  # not "localhost": Windows tries IPv6 first and adds seconds per call
LINES = {
    "keep": ("for", "People who succeed should keep everything they earn. No limits."),
    "care": ("against", "Why should I pay for people who can't look after themselves?"),
    "work": ("for", "If you don't work, you shouldn't get a penny."),
    "health": ("for", "Anyone could get ill. I want cover."),
    "culture": ("against", "I might be in the minority."),
}


def call(path, body=None, token=""):
    req = urllib.request.Request(BASE + path, json.dumps(body).encode() if body is not None else None,
                                 {"X-Token": token, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        return {"error": json.load(e)["error"]}


def state(g, v=0):
    return call("/api/state?room=%s&v=%d" % (g["room"], v), token=g["token"])


def act(g, kind, **more):
    step = more.pop("step", None) or state(g)["step"]
    return call("/api/act", dict(room=g["room"], step=step, type=kind, **more), g["token"])


def robot(code, name):
    g, v, last = call("/api/join", {"room": code, "name": name}), 0, None
    if "error" in g:
        return print(name, g["error"])
    while True:
        d = state(g, v)
        if "error" in d:
            return
        v = d["v"]
        if d["step"] == last:
            continue
        last, phase = d["step"], d["phase"]
        time.sleep(random.uniform(.3, 2))
        if phase == "veil":
            act(g, "ack", step=last)
        elif phase == "discuss" and random.random() < .7:
            s, t = LINES.get(d["rule"]["id"], ("thought", "I keep thinking about who I might turn out to be."))
            act(g, "comment", step=last, text=t, stance=s)
        elif phase in ("vote", "ratify", "finale"):
            act(g, "vote", step=last, value=random.random() < .6)
        elif phase == "reopen":
            act(g, "pick", step=last, value=random.choice([-1, 0, 1]))


def check():
    host = call("/api/create", {})
    code = host["room"]
    assert "error" in act(host, "start", config={"rules": ["keep"]}), "needs two players"
    ps = [call("/api/join", {"room": code, "name": n}) for n in ("Ana", "Ben", "Cy")]
    assert "error" in call("/api/join", {"room": code, "name": "ana"}), "duplicate name refused"
    assert "error" in call("/api/join", {"room": "ZZZZ", "name": "x"})
    act(host, "start", config={"rules": ["keep", "care", "liberty"], "custom": [{"title": "<b>Ours</b>", "text": "x"}],
                               "pass": "unanimous", "discuss": 90, "vote": 30, "ratify": 60})

    def secret():
        for g in [host] + ps:
            d = json.dumps(state(g))
            assert not any('"%s"' % k in d for k in ("card", "story", "society", "person")), "identity leaked early"
            assert not any(p["title"] in d or p["story"] in d for p in PEOPLE), "identity leaked early"

    def vote(values):
        for g, x in zip(ps, values):
            assert act(g, "vote", value=x).get("ok")

    def rule(values):
        assert state(host)["phase"] == "discuss"
        r = state(host)["rule"]["id"]
        assert act(ps[0], "comment", text="About " + r, stance="for").get("ok")
        assert "error" in act(ps[0], "comment", text="   ")
        assert "error" in act(ps[0], "vote", value=True), "no voting while discussing"
        old = state(host)["step"]
        act(host, "next"); act(host, "next", step=old)  # the stale click must be ignored
        assert state(host)["phase"] == "vote"
        vote(values); secret()
        act(host, "next")
        d = state(host)
        assert d["phase"] == "result" and d["rule"]["adopted"] == (sum(values) * 2 > len(values)), d
        act(host, "next")

    for g in ps:
        act(g, "ack")
    assert state(host)["answered"] == 3
    secret(); act(host, "next")
    rule([True, True, False]); rule([False, False, True]); rule([True, True, True]); rule([True, False, False])
    d = state(host)
    assert d["phase"] == "ratify" and [r["adopted"] for r in d["contract"]] == [True, False, True, False]
    vote([True, True, False]); act(host, "next")
    assert state(host)["agreed"] is False
    act(host, "next")
    act(ps[0], "pick", value=1); act(ps[1], "pick", value=-1); act(ps[2], "pick", value=1)
    assert "error" in act(ps[0], "pick", value=9)
    act(host, "next")
    d = state(host)
    assert d["rule"]["id"] == "care" and d["rule"]["reopened"] == 2 and d["rule"]["of"] == 1
    late = call("/api/join", {"room": code, "name": "Late"}); ps.append(late)
    rule([True, True, True, False])
    assert state(host)["phase"] == "ratify" and state(host)["tensions"]
    vote([True] * 4)
    time.sleep(5.5)  # closes by itself once everyone has voted
    assert state(host)["phase"] == "ratified" and state(host)["agreed"] is True
    act(host, "next"); secret()
    people = []
    for i in range(4):
        act(host, "next")
        people.append(state(host)["card"])
        assert sum("card" in state(g) for g in ps) == i + 1, "each phone learns only its own, in turn"
    ana = next(c for c in people if c["name"] == "Ana")
    assert len(ana["said"]) == 5 and len({c["title"] for c in people}) == 4
    act(host, "next")
    vote([True, False, True, False])
    d = state(host)
    assert d["phase"] == "finale" and d["still"] == {"yes": 2, "no": 2} and len(d["society"]) == 4
    act(host, "kick", pid=state(host)["players"][3]["pid"])
    assert "error" in state(late) and len(state(host)["society"]) == 3
    act(host, "again")
    assert state(host)["phase"] == "lobby" and len(state(host)["players"]) == 3
    print("All checks passed.")


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--join":
        names = ["Amara", "Bo", "Chidi", "Dana", "Eli", "Farah", "Gus", "Hana", "Ivo", "Jun", "Kai", "Lena"]
        n = int(sys.argv[3]) if len(sys.argv) > 3 else 4
        ts = [threading.Thread(target=robot, args=(sys.argv[2], names[i % 12] + (str(i) if i > 11 else "")), daemon=True) for i in range(n)]
        [t.start() for t in ts]
        [t.join() for t in ts]
    else:
        check()
