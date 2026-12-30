"""Original Position: a party-style simulation of Rawls' veil of ignorance.

Run:  python server.py        (Python 3.8+, nothing to install)
Then open http://localhost:8000/host on the shared screen.

The server holds every game in memory, so restarting it ends games in progress.
Identities are never sent to any browser before the reveal.
"""
import json
import math
import os
import random
import secrets
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import content

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = int(os.environ.get("PORT", "8000"))
MAX_PLAYERS, MAX_ROOMS, ROOM_IDLE = 40, 300, 4 * 3600
POLL_SECONDS, OFFLINE_AFTER = 20, 35
CODE_LETTERS = "BCDFGHJKLMNPQRSTVWXZ"  # no vowels, so codes never spell words
DECK = {r["id"]: r for r in content.RULES}
THRESHOLDS = {"majority": 0.5, "twothirds": 2 / 3, "unanimous": 1.0}
STANCES = ("for", "against", "thought")

rooms = {}
rooms_lock = threading.Lock()


class Oops(Exception):
    """A problem worth telling the person about."""


def clean(value, limit):
    if not isinstance(value, str):
        return ""
    return " ".join("".join(c if c.isprintable() else " " for c in value).split())[:limit]


class Room:
    def __init__(self, code):
        self.code, self.host = code, secrets.token_urlsafe(18)
        self.cond = threading.Condition(threading.RLock())
        self.version, self.touched = 1, time.time()
        self.players = {}
        self.tokens = {}
        self.config = {"discuss": 90, "vote": 30, "ratify": 120, "pass": "twothirds", "names": True}
        self.reset()

    def reset(self):
        self.phase, self.step = "lobby", 1
        self.rules, self.comments = [], []
        self.queue, self.qi, self.round = [], 0, 1
        self.deadline, self.paused, self.closing = None, None, False
        self.ballots = {}
        self.ratifications = []
        self.agreed = None
        self.order, self.shown = [], 0
        self.people_left = []
        for p in self.players.values():
            p["person"] = None

    # ---- helpers -------------------------------------------------------
    def bump(self):
        self.version += 1
        self.cond.notify_all()

    def go(self, phase, seconds=None):
        self.phase, self.step = phase, self.step + 1
        self.ballots, self.paused, self.closing = {}, None, False
        self.deadline = time.time() + seconds if seconds else None
        self.bump()

    def deal(self, p):
        """Give one player a position. Low, mid and high positions are dealt in turn."""
        if not self.people_left:
            groups = [[i for i, x in enumerate(content.PEOPLE) if x["group"] == g] for g in ("low", "mid", "high")]
            for g in groups:
                random.shuffle(g)
            random.shuffle(groups)
            deck = []
            while any(groups):
                turn = [g.pop() for g in groups if g]
                random.shuffle(turn)
                deck += turn
            self.people_left = deck[::-1]
        p["person"] = self.people_left.pop()

    def rule(self):
        return self.rules[self.queue[self.qi]] if self.qi < len(self.queue) else None

    def online(self):
        now = time.time()
        return [i for i, p in self.players.items() if now - p["seen"] < OFFLINE_AFTER]

    # ---- the flow of the game -------------------------------------------
    def start(self, cfg):
        if len(self.players) < 2:
            raise Oops("At least two players need to join first.")
        rules = []
        for rid in cfg.get("rules") or []:
            if isinstance(rid, str) and rid in DECK and all(r["id"] != rid for r in rules):
                rules.append(dict(DECK[rid]))
        for i, c in enumerate((cfg.get("custom") or [])[:10]):
            title, text = clean((c or {}).get("title"), 60), clean((c or {}).get("text"), 300)
            if title or text:
                rules.append({"id": "custom%d" % i, "title": title or "A rule of our own", "text": text,
                              "for": "", "against": "", "effects": {}})
        if not rules:
            raise Oops("Choose at least one rule.")
        for key, top in (("discuss", 900), ("vote", 300), ("ratify", 900)):
            if isinstance(cfg.get(key), int) and 0 <= cfg[key] <= top:
                self.config[key] = cfg[key]
        if cfg.get("pass") in THRESHOLDS:
            self.config["pass"] = cfg["pass"]
        self.config["names"] = cfg.get("names") is not False
        for r in rules:
            r.update(adopted=None, votes={}, history=[])
        self.rules = rules
        self.people_left = []
        for p in random.sample(list(self.players.values()), len(self.players)):
            self.deal(p)
        self.go("veil")

    def advance(self):
        c = self.config
        if self.phase == "veil":
            self.queue, self.qi = list(range(len(self.rules))), 0
            self.go("discuss", c["discuss"])
        elif self.phase == "discuss":
            self.go("vote", c["vote"])
        elif self.phase == "vote":
            r = self.rule()
            yes = sum(1 for v in self.ballots.values() if v)
            no = len(self.ballots) - yes
            r["votes"].update(self.ballots)
            r["adopted"] = yes > no
            r["history"].append({"yes": yes, "no": no, "round": self.round})
            self.go("result")
        elif self.phase == "result":
            self.qi += 1
            if self.qi < len(self.queue):
                self.go("discuss", c["discuss"])
            else:
                self.go("ratify", c["ratify"])
        elif self.phase == "ratify":
            yes = sum(1 for v in self.ballots.values() if v)
            total = len(self.ballots)
            share = THRESHOLDS[c["pass"]]
            need = total // 2 + 1 if share == 0.5 else math.ceil(total * share - 1e-9)
            ok = total > 0 and yes >= need
            self.ratifications.append({"yes": yes, "no": total - yes, "need": need, "ok": ok})
            self.agreed = ok
            self.go("ratified")
        elif self.phase == "ratified":
            if self.agreed:
                self.lift()
            else:
                self.go("reopen", 60 if c["discuss"] else None)
        elif self.phase == "reopen":
            picks = [v for v in self.ballots.values() if v >= 0]
            self.round += 1
            self.queue, self.qi = sorted(set(picks)), 0
            if self.queue:
                self.reasons = {i: picks.count(i) for i in self.queue}
                self.go("discuss", c["discuss"])
            else:
                self.go("ratify", c["ratify"])
        elif self.phase == "reveal":
            if self.shown < len(self.order):
                self.shown += 1
                self.bump()
                self.step += 1
            else:
                self.go("finale")

    def lift(self):
        self.order = random.sample(list(self.players), len(self.players))
        self.shown = 0
        self.go("reveal")

    def tick(self):
        now = time.time()
        if self.phase in ("vote", "ratify", "reopen") and not self.closing and self.paused is None:
            here = self.online()
            if here and all(i in self.ballots for i in here):
                # Everyone has answered: leave a moment to change your mind.
                self.closing = True
                self.deadline = min(self.deadline or now + 4, now + 4)
                self.bump()
        if self.deadline and self.paused is None and now >= self.deadline:
            self.advance()

    # ---- actions ---------------------------------------------------------
    def host_act(self, a):
        kind = a.get("type")
        if kind == "kick":
            pid = a.get("pid")
            if pid in self.players:
                del self.players[pid]
                self.tokens = {t: i for t, i in self.tokens.items() if i != pid}
                self.ballots.pop(pid, None)
                if pid in self.order:
                    if self.order.index(pid) < self.shown:
                        self.shown -= 1
                    self.order.remove(pid)
                self.comments = [c for c in self.comments if c["pid"] != pid]
                self.bump()
            return
        if kind == "hide":
            self.comments = [c for c in self.comments if c["id"] != a.get("id")]
            self.bump()
            return
        if a.get("step") != self.step:  # a double click, or the timer got there first
            return
        if kind == "start" and self.phase == "lobby":
            self.start(a.get("config") or {})
        elif kind == "next" and self.phase not in ("lobby", "finale"):
            self.advance()
        elif kind == "giveup" and self.phase == "ratified" and not self.agreed:
            self.lift()
        elif kind == "revealall" and self.phase == "reveal":
            self.shown = len(self.order)
            self.go("finale")
        elif kind == "time" and self.deadline:
            if self.paused is not None:
                self.paused += 30
            else:
                self.deadline = max(self.deadline, time.time()) + 30
            self.bump()
        elif kind == "pause" and self.deadline:
            if self.paused is None:
                self.paused = max(1, self.deadline - time.time())
            else:
                self.deadline, self.paused = time.time() + self.paused, None
            self.bump()
        elif kind == "again" and self.phase == "finale":
            self.reset()
            self.step += 1000
            self.bump()

    def player_act(self, pid, a):
        kind = a.get("type")
        if a.get("step") != self.step:
            raise Oops("The group has just moved on.")
        if kind == "ack" and self.phase == "veil":
            self.ballots[pid] = True
        elif kind == "vote" and self.phase in ("vote", "ratify", "finale") and isinstance(a.get("value"), bool):
            self.ballots[pid] = a["value"]
        elif kind == "pick" and self.phase == "reopen" and type(a.get("value")) is int \
                and -1 <= a["value"] < len(self.rules):
            self.ballots[pid] = a["value"]
        elif kind == "comment" and self.phase in ("discuss", "vote"):
            text = clean(a.get("text"), 240)
            if not text:
                raise Oops("Write something first.")
            rid = self.rule()["id"]
            if sum(1 for c in self.comments if c["pid"] == pid and c["rule"] == rid) >= 12:
                raise Oops("That is plenty of comments on this rule. Say the rest out loud!")
            stance = a.get("stance") if a.get("stance") in STANCES else "thought"
            self.comments.append({"id": secrets.token_hex(4), "pid": pid, "rule": rid, "text": text,
                                  "stance": stance, "round": self.round})
        else:
            raise Oops("That is not available right now.")
        self.bump()

    # ---- what each browser may see ----------------------------------------
    def effect(self, person, r):
        """How this rule's final outcome lands on this person: (score, line, score if adopted)."""
        hits = [r["effects"][t] for t in person["tags"] if t in r["effects"]]
        if not hits:
            return None
        score, yes, no = max(hits, key=lambda h: abs(h[0]))
        return (score, yes, score) if r["adopted"] else (-score, no, score)

    def total(self, person):
        return sum(e[0] for e in (self.effect(person, r) for r in self.rules) if e)

    def card(self, pid):
        p = self.players[pid]
        person = content.PEOPLE[p["person"]]
        effects = []
        for r in self.rules:
            e = self.effect(person, r)
            if e:
                effects.append({"rule": r["title"], "adopted": bool(r["adopted"]), "score": e[0], "line": e[1]})
        effects.sort(key=lambda e: -abs(e["score"]))
        said = []
        for r in self.rules:
            mine = [c for c in self.comments if c["pid"] == pid and c["rule"] == r["id"]]
            vote = r["votes"].get(pid)
            if not mine:
                continue
            e = self.effect(person, r)
            value = e[2] if e else 0  # what adopting the rule does to this person
            for c in mine:
                # Judge by what they argued; fall back on how they voted.
                side = {"for": True, "against": False}.get(c["stance"], vote)
                clash = bool(value) and side is not None and (side == (value < 0))
                said.append({"rule": r["title"], "text": c["text"], "vote": vote, "stance": c["stance"],
                             "value": value, "clash": clash})
        said.sort(key=lambda s: (not s["clash"], -abs(s["value"]), -len(s["text"])))
        against = 0
        for r in self.rules:
            e, vote = self.effect(person, r), r["votes"].get(pid)
            if e and vote is not None and vote == (e[2] < 0):
                against += 1
        return {"pid": pid, "name": p["name"], "title": person["title"], "age": person["age"],
                "income": person["income"], "story": person["story"], "values": person["values"],
                "effects": effects, "said": said, "against": against, "total": self.total(person)}

    def view(self, who):
        host = who == "host"
        here = set(self.online())
        now = time.time()
        left = self.paused if self.paused is not None else (self.deadline - now if self.deadline else None)
        v = {"v": self.version, "room": self.code, "phase": self.phase, "step": self.step, "round": self.round,
             "left": left, "paused": self.paused is not None, "closing": self.closing,
             "count": len(self.players), "answered": len(self.ballots), "pass": self.config["pass"],
             "names": self.config["names"], "unknowns": content.UNKNOWNS}
        r = self.rule() if self.phase in ("discuss", "vote", "result") else None
        if r:
            v["rule"] = {k: r[k] for k in ("id", "title", "text", "for", "against")}
            v["rule"].update(n=self.qi + 1, of=len(self.queue), history=r["history"], adopted=r["adopted"])
            if self.round > 1:
                v["rule"]["reopened"] = self.reasons.get(self.queue[self.qi], 0)
        if self.phase in ("ratify", "ratified", "reopen", "finale"):
            v["contract"] = [{"i": i, "title": x["title"], "text": x["text"], "adopted": x["adopted"],
                              "last": x["history"][-1] if x["history"] else None} for i, x in enumerate(self.rules)]
            on = {x["id"]: x["title"] for x in self.rules if x["adopted"]}
            v["tensions"] = [{"a": on[a], "b": on[b], "why": why} for a, b, why in content.TENSIONS if a in on and b in on]
            v["ratifications"] = self.ratifications
        if self.phase in ("ratified", "reveal", "finale"):
            v["agreed"] = self.agreed
        if self.phase == "finale":
            yes = sum(1 for b in self.ballots.values() if b)
            v["still"] = {"yes": yes, "no": len(self.ballots) - yes}
        if host:
            v["players"] = [{"pid": i, "name": p["name"], "here": i in here,
                             "done": i in self.ballots} for i, p in self.players.items()]
            if r:
                v["comments"] = [{"id": c["id"], "text": c["text"], "stance": c["stance"], "round": c["round"],
                                  "name": self.players[c["pid"]]["name"] if self.config["names"] else ""}
                                 for c in self.comments if c["rule"] == r["id"]][::-1]
            if self.phase == "lobby":
                v["deck"] = [{k: x[k] for k in ("id", "title", "text", "default")} for x in content.RULES]
                v["lan"] = LAN
            if self.phase == "reveal":
                v["shown"], v["of"] = self.shown, len(self.order)
                if self.shown:
                    v["card"] = self.card(self.order[self.shown - 1])
            if self.phase == "finale":
                cards = sorted((self.card(i) for i in self.players), key=lambda c: -c["income"])
                v["society"] = [dict({k: c[k] for k in ("name", "title", "income", "total", "against")},
                                     still=self.ballots.get(c["pid"])) for c in cards]
        else:
            me = self.players[who]
            v["me"] = {"name": me["name"], "answer": self.ballots.get(who)}
            if r:
                v["me"]["comments"] = [{"text": c["text"], "stance": c["stance"]} for c in self.comments
                                       if c["pid"] == who and c["rule"] == r["id"]]
            if self.phase == "finale" or (self.phase == "reveal" and who in self.order[:self.shown]):
                v["card"] = self.card(who)
        return v


def get_room(code):
    room = rooms.get(str(code or "").upper().strip())
    if not room:
        raise Oops("No game has that code. Check the shared screen.")
    return room


def create_room():
    with rooms_lock:
        if len(rooms) >= MAX_ROOMS:
            raise Oops("Too many games are running. Try again later.")
        while True:
            code = "".join(secrets.choice(CODE_LETTERS) for _ in range(4))
            if code not in rooms:
                break
        rooms[code] = room = Room(code)
    return {"room": code, "token": room.host}


def join_room(body):
    room, name = get_room(body.get("room")), clean(body.get("name"), 18)
    if not name:
        raise Oops("Type your name first.")
    with room.cond:
        for pid, p in room.players.items():
            if p["name"].lower() == name.lower():
                if pid in room.online():
                    raise Oops("Someone is already playing as %s. Add an initial?" % p["name"])
                token = secrets.token_urlsafe(18)  # same person on a new or refreshed device
                room.tokens = {t: i for t, i in room.tokens.items() if i != pid}
                room.tokens[token] = pid
                p["seen"] = time.time()
                room.bump()
                return {"room": room.code, "token": token}
        if room.phase in ("reveal", "finale"):
            raise Oops("The veil has already lifted. Join the next game.")
        if len(room.players) >= MAX_PLAYERS:
            raise Oops("This game is full.")
        pid, token = secrets.token_hex(5), secrets.token_urlsafe(18)
        p = room.players[pid] = {"name": name, "seen": time.time(), "person": None}
        room.tokens[token] = pid
        if room.phase != "lobby":
            room.deal(p)
        room.bump()
        return {"room": room.code, "token": token}


def identify(room, token):
    if token and secrets.compare_digest(token.encode(), room.host.encode()):
        return "host"
    pid = room.tokens.get(token)
    if not pid:
        raise Oops("You are not in this game any more.")
    return pid


def ticker():
    while True:
        time.sleep(0.4)
        now = time.time()
        for code, room in list(rooms.items()):
            try:
                with room.cond:
                    room.tick()
                if now - room.touched > ROOM_IDLE:
                    rooms.pop(code, None)
            except Exception as e:  # one broken game must not stop the others
                print("tick error in", code, repr(e), file=sys.stderr)


def lan_address():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))  # sends nothing; just asks which network card would be used
        return "http://%s:%d" % (s.getsockname()[0], PORT)
    except OSError:
        return ""
    finally:
        s.close()


LAN = lan_address()
FILES = {
    "/": ("player.html", "text/html"), "/host": ("host.html", "text/html"),
    "/style.css": ("style.css", "text/css"), "/common.js": ("common.js", "text/javascript"),
}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 60

    def log_message(self, *args):
        pass

    def send(self, status, body, kind="application/json"):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def guard(self, fn):
        try:
            self.send(200, fn())
        except Oops as e:
            self.send(400, {"error": str(e)})
        except (ConnectionError, TimeoutError):
            self.close_connection = True
        except Exception as e:
            print("error:", repr(e), file=sys.stderr)
            self.send(500, {"error": "Something went wrong on the server."})

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/api/state":
            return self.guard(lambda: self.state(parse_qs(url.query)))
        if url.path == "/health":
            return self.send(200, {"ok": True})
        if url.path not in FILES:
            return self.send(404, b"Not found", "text/plain")
        name, kind = FILES[url.path]
        with open(os.path.join(HERE, "static", name), "rb") as f:
            self.send(200, f.read(), kind)

    do_HEAD = do_GET

    def state(self, q):
        """Long poll: answers at once if something changed, otherwise waits for a change."""
        room = get_room(q.get("room", [""])[0])
        token = self.headers.get("X-Token", "")
        try:
            seen = int(q.get("v", ["0"])[0])
        except ValueError:
            seen = 0
        with room.cond:
            who = identify(room, token)
            self.mark(room, who)
            room.cond.wait_for(lambda: room.version != seen, POLL_SECONDS)
            who = identify(room, token)  # they may have been removed while waiting
            self.mark(room, who)
            return room.view(who)

    @staticmethod
    def mark(room, who):
        room.touched = time.time()
        if who != "host":
            room.players[who]["seen"] = time.time()

    def do_POST(self):
        try:
            size = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            size = -1
        if not 0 <= size <= 20000:
            self.close_connection = True
            return self.send(413, {"error": "That is too long."})
        raw = self.rfile.read(size)

        def run():
            try:
                body = json.loads(raw or b"{}")
            except ValueError:
                body = None
            if not isinstance(body, dict):
                raise Oops("Bad request.")
            if self.path == "/api/create":
                return create_room()
            if self.path == "/api/join":
                return join_room(body)
            if self.path == "/api/act":
                room = get_room(body.get("room"))
                with room.cond:
                    who = identify(room, self.headers.get("X-Token", ""))
                    self.mark(room, who)
                    room.host_act(body) if who == "host" else room.player_act(who, body)
                return {"ok": True}
            raise Oops("Unknown address.")
        self.guard(run)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128


if __name__ == "__main__":
    threading.Thread(target=ticker, daemon=True).start()
    print("Original Position is running.")
    print("  Shared screen:  http://localhost:%d/host" % PORT)
    if LAN:
        print("  Players on the same Wi-Fi:  %s" % LAN)
    print("Press Ctrl+C to stop.", flush=True)
    try:
        Server(("0.0.0.0", PORT), Handler).serve_forever()
    except KeyboardInterrupt:
        pass
