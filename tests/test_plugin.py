"""The plugin against a stand-in for Fintan's front door. No model, no Hermes needed:  python tests/test_plugin.py"""
import importlib.util
import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("fintan_plugin", os.path.join(HERE, "..", "__init__.py"))
P = importlib.util.module_from_spec(spec)
spec.loader.exec_module(P)

GOT = []
R = []


class Door(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        GOT.append((self.path, body))
        self._send({"accepted": True} if self.path == "/fintan/teach" else {"started": True})

    def do_GET(self):
        self._send({"data": [{"id": "fintan-4b"}]} if self.path == "/v1/models" else {"learning": {"running": False}})

    def _send(self, obj):
        data = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


class Ctx(object):
    def __init__(self):
        self.hooks, self.commands = {}, {}

    def register_hook(self, name, fn):
        self.hooks[name] = fn

    def register_command(self, name, handler=None, description=""):
        self.commands[name] = handler


def check(name, cond, detail=""):
    R.append(bool(cond))
    print("  [%s] %-74s %s" % ("PASS" if cond else "FAIL", name, str(detail)[:80]))


def skill(home, cat, name, text):
    d = os.path.join(home, "skills", cat, name)
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "SKILL.md"), "w", encoding="utf-8") as h:
        h.write(text)


def main():
    srv = HTTPServer(("127.0.0.1", 0), Door)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    home = tempfile.mkdtemp()
    os.environ["HERMES_HOME"] = home
    # the plugin also reads ~/.agents/skills: the test gets a home of its own, so it never reads or posts the real
    # skills of whoever runs it (found by the Hermes catalog review)
    own_home = tempfile.mkdtemp()
    os.environ["HOME"] = own_home
    os.environ["USERPROFILE"] = own_home
    os.environ["FINTAN_URL"] = "http://127.0.0.1:%d" % srv.server_address[1]
    os.environ.pop("FINTAN_HERMES_LEARN", None)
    os.environ.pop("FINTAN_ALLOW_REMOTE", None)
    os.environ.pop("FINTAN_HERMES_ALL", None)
    check("the test reads only folders of its own", all(d.startswith((home, own_home)) for d in P.skill_dirs()), P.skill_dirs())
    skill(home, "bundled", "old-one", "A skill that was there before the plugin.\n")
    ctx = Ctx()
    P.register(ctx)
    check("registers the session-end hook and the /fintan command", "on_session_end" in ctx.hooks and "fintan" in ctx.commands)
    check("a skill that was there before the plugin is noted, not sent", len(P._load_state()) == 1 and not GOT, P._load_state())
    skill(home, "writing", "release-notes", "---\nname: release-notes\ndescription: How we write release notes\n---\n\nStart with what changed for users.\n")
    skill(home, "ops", "incident", "No head here.\nFive lines: what, when, who, impact, next.\n")
    ctx.hooks["on_session_end"](session_id="s1", completed=True, interrupted=False, model="m", platform="cli")
    teach = [b for p, b in GOT if p == "/fintan/teach"]
    check("session end sends both skills as kind 'skills'", len(teach) == 2 and all(b["kind"] == "skills" for b in teach), len(teach))
    check("the head's name and description are read", any(b["source"] == "hermes:release-notes" and "How we write release notes" in b["text"] for b in teach))
    check("a skill with no head is named after its folder", any(b["source"] == "hermes:incident" for b in teach))
    check("no learning run was started by itself", not any(p == "/fintan/learn" for p, _b in GOT))
    n = len(GOT)
    ctx.hooks["on_session_end"]()
    check("an unchanged skill is not sent again", len(GOT) == n, len(GOT) - n)
    skill(home, "ops", "incident", "No head here.\nSix lines now.\n")
    out = ctx.commands["fintan"]()
    check("/fintan says one skill is waiting and the server is up", "1 waiting" in out and "is up" in out, out)
    out = ctx.commands["fintan"]("learn")
    check("/fintan learn sends the changed skill and starts learning",
          "incident" in out and "learning started" in out and GOT[-1][0] == "/fintan/learn", out)
    check("the record of what was sent sits in the plugin's own data folder",
          os.path.exists(os.path.join(home, "plugin-data", "fintan", "sent.json")))
    out = ctx.commands["fintan"]("setup")
    check("/fintan setup says the server is up and gives the Hermes commands",
          "up at http://127.0.0.1" in out and "hermes config set model.base_url" in out and "65536" in out, out[:120])
    os.environ["FINTAN_URL"] = "http://example.com:8900"
    skill(home, "ops", "new-one", "Something new.\n")
    n = len(GOT)
    r = P.sync()
    check("a server on another machine is refused", r["error"] and not r["sent"] and len(GOT) == n, r["error"])
    os.environ["FINTAN_URL"] = "http://127.0.0.1:9"
    r = P.sync()
    check("no server running: an error is reported, nothing is raised, the skill stays waiting",
          r["error"] and not r["sent"] and len(P.changed_skills(P._load_state())) == 1, r["error"])
    os.environ["FINTAN_URL"] = "http://127.0.0.1:%d" % srv.server_address[1]
    n = len(GOT)
    out = ctx.commands["fintan"]("all")
    check("/fintan all sends every skill, also the one noted at the start", "old-one" in out and len(GOT) - n == 4, out)
    # two profiles in one process: the home is asked from Hermes on every call (found by the catalog review)
    import types
    home_a, home_b = tempfile.mkdtemp(), tempfile.mkdtemp()
    now = {"home": home_a}
    fake = types.ModuleType("hermes_constants")
    fake.get_hermes_home = lambda: now["home"]
    sys.modules["hermes_constants"] = fake
    skill(home_a, "a", "skill-of-a", "Profile A's skill.\n")
    P.note_existing()                                    # profile A's first start: its skill is noted
    now["home"] = home_b
    P.note_existing()                                    # profile B's first start
    skill(home_b, "b", "skill-of-b", "Profile B's skill.\n")
    n = len(GOT)
    P.sync()
    sent_b = [b["source"] for p, b in GOT[n:] if p == "/fintan/teach"]
    check("a session ending in profile B sends B's new skill and nothing of A's", sent_b == ["hermes:skill-of-b"], sent_b)
    rec_a = os.path.join(home_a, "plugin-data", "fintan", "sent.json")
    rec_b = os.path.join(home_b, "plugin-data", "fintan", "sent.json")
    check("B's record is in B's home and A's record is untouched",
          os.path.exists(rec_b) and "skill-of-b" in open(rec_b).read() and "skill-of-b" not in open(rec_a).read())
    del sys.modules["hermes_constants"]

    class WithSettings(Ctx):                             # the profile's settings come before the environment
        def get_config(self, key, default=None):
            return {"url": "http://127.0.0.1:9"}.get(key, default)
    P.register(WithSettings())
    check("the profile's url setting is used before FINTAN_URL", P.fintan_url() == "http://127.0.0.1:9", P.fintan_url())
    P._CTX = None
    srv.shutdown()
    print("PLUGIN: %d of %d checks pass" % (sum(R), len(R)))
    return 0 if all(R) else 1


if __name__ == "__main__":
    sys.exit(main())
