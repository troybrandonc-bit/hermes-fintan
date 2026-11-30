"""Fintan plugin for Hermes Agent.

Fintan is an open model that keeps learning on your own GPU (https://huggingface.co/fintanlabs). When a Hermes session
ends, this plugin looks through the Hermes skills folder and sends every new or changed SKILL.md to the Fintan server
running on this machine. Fintan learns them into its weights on its next learning run.

What it touches:
  reads    <HERMES_HOME>/skills/**/SKILL.md   (and ~/.agents/skills)
  writes   <HERMES_HOME>/plugin-data/fintan/sent.json   (one hash per skill file, so a skill is sent once)
  network  FINTAN_URL only, by default http://127.0.0.1:8900. A server on another machine is refused unless
           FINTAN_ALLOW_REMOTE=1 is set.

Settings, all optional (environment variables):
  FINTAN_URL            where Fintan's front door listens (default http://127.0.0.1:8900)
  FINTAN_HERMES_LEARN   1 = start a learning run as soon as a skill was sent (default: Fintan learns on its own schedule)
  FINTAN_ALLOW_REMOTE   1 = allow a FINTAN_URL that is not this machine

Standard library only. If Fintan is not running, nothing happens.
"""
import glob
import hashlib
import json
import os
import re
import urllib.parse
import urllib.request

NAME = "fintan"
LOCAL = ("127.0.0.1", "localhost", "::1")
TIMEOUT = 20
HEAD = re.compile(r"\s*---\s*\n(.*?)\n---\s*\n(.*)\Z", re.S)


def hermes_home():
    return os.path.expanduser(os.environ.get("HERMES_HOME") or "~/.hermes")


def skill_dirs():
    return [os.path.join(hermes_home(), "skills"), os.path.expanduser("~/.agents/skills")]


def state_path():
    return os.path.join(hermes_home(), "plugin-data", NAME, "sent.json")


def fintan_url():
    """the front door's address, or None when it points off this machine and that was not allowed"""
    url = (os.environ.get("FINTAN_URL") or "http://127.0.0.1:8900").rstrip("/")
    host = urllib.parse.urlparse(url).hostname or ""
    if host not in LOCAL and os.environ.get("FINTAN_ALLOW_REMOTE") != "1":
        return None
    return url


def read_skill(path):
    """-> (name, description, instructions) from a SKILL.md"""
    with open(path, encoding="utf-8", errors="replace") as h:
        text = h.read()
    name = os.path.basename(os.path.dirname(path))
    desc, body = "", text
    m = HEAD.match(text)
    if m:
        head, body = m.group(1), m.group(2)
        for line in head.splitlines():
            k, _, v = line.partition(":")
            if k.strip() == "name" and v.strip():
                name = v.strip().strip("\"'")
            elif k.strip() == "description" and v.strip():
                desc = v.strip().strip("\"'")
    return name, desc, body.strip()


def _post(url, body):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"},
                                 method="POST")
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return json.loads(r.read() or b"{}")


def _get(url):
    with urllib.request.urlopen(url, timeout=TIMEOUT) as r:
        return json.loads(r.read() or b"{}")


def _load_state():
    try:
        with open(state_path(), encoding="utf-8") as h:
            return json.load(h)
    except (OSError, ValueError):
        return {}


def changed_skills(state):
    """[(path, hash)] of every SKILL.md that was not sent yet in this form"""
    out = []
    for d in skill_dirs():
        for p in sorted(glob.glob(os.path.join(d, "**", "SKILL.md"), recursive=True)):
            try:
                with open(p, "rb") as h:
                    digest = hashlib.sha256(h.read()).hexdigest()
            except OSError:
                continue
            if state.get(p) != digest:
                out.append((p, digest))
    return out


def _save_state(state):
    os.makedirs(os.path.dirname(state_path()), exist_ok=True)
    with open(state_path(), "w", encoding="utf-8") as h:
        json.dump(state, h, indent=1)


def note_existing():
    """First start: the skills already in the folder (Hermes ships with many) are noted, not sent, so that only
    skills written or changed from now on go to Fintan. -> how many were noted, or None when this is not the first start."""
    if os.path.exists(state_path()) or os.environ.get("FINTAN_HERMES_ALL") == "1":
        return None
    try:
        state = {path: digest for path, digest in changed_skills({})}
        _save_state(state)
        return len(state)
    except OSError:
        return None


def sync(learn=None, everything=False):
    """Send new and changed skills to Fintan. -> {"sent": [names], "learning": reply or None, "error": text or None}.
    everything=True sends every skill in the folder again, also the ones noted at the first start. Never raises."""
    res = {"sent": [], "learning": None, "error": None}
    url = fintan_url()
    if url is None:
        res["error"] = "FINTAN_URL is not on this machine; set FINTAN_ALLOW_REMOTE=1 to allow it"
        return res
    note_existing()
    state = {} if everything else _load_state()
    try:
        for path, digest in changed_skills(state):
            name, desc, body = read_skill(path)
            text = "Skill: %s\n%s\n\n%s" % (name, desc, body) if desc else "Skill: %s\n\n%s" % (name, body)
            reply = _post(url + "/fintan/teach", {"kind": "skills", "text": text, "source": "hermes:" + name})
            if reply.get("accepted", True):
                state[path] = digest
                res["sent"].append(name)
        if res["sent"]:
            if everything:
                state = dict(_load_state(), **state)
            _save_state(state)
            if learn if learn is not None else os.environ.get("FINTAN_HERMES_LEARN") == "1":
                res["learning"] = _post(url + "/fintan/learn", {})
    except Exception as e:  # noqa: BLE001 - Fintan not running, or it refused: say so, never break the session
        res["error"] = "%s: %s" % (type(e).__name__, str(e)[:160])
    return res


def _on_session_end(**kwargs):
    sync()


def setup_text():
    """what is in place and what is still to do, with the exact commands"""
    url = fintan_url()
    lines = ["Fintan setup"]
    model = None
    if url is None:
        lines.append("1. Fintan server: FINTAN_URL is not on this machine. Unset it, or set FINTAN_ALLOW_REMOTE=1.")
    else:
        try:
            _get(url + "/fintan/status")
            try:
                model = (_get(url + "/v1/models").get("data") or [{}])[0].get("id")
            except Exception:  # noqa: BLE001
                model = None
            lines.append("1. Fintan server: up at %s%s." % (url, " (model %s)" % model if model else ""))
        except Exception:  # noqa: BLE001
            lines.append("1. Fintan server: nothing answering at %s. Download fintanlabs/Fintan-4B or Fintan-9B from "
                         "Hugging Face and run `bash scripts/serve_vllm.sh` in its folder." % url)
    state = _load_state()
    waiting = changed_skills(state)
    lines.append("2. Skills: %d on record, %d waiting. They go to Fintan when a session ends, or now with /fintan sync."
                 % (len(state), len(waiting)))
    lines.append("3. Optional, to use Fintan as the model Hermes talks to: Hermes needs a context of 64,000 tokens, so "
                 "start Fintan with `--max-model-len 65536` (in scripts/serve_vllm.sh), then run:")
    for k, v in (("model.provider", "custom"), ("model.base_url", (url or "http://127.0.0.1:8900") + "/v1"),
                 ("model.default", model or "fintan-4b"), ("model.context_length", "65536")):
        lines.append("   hermes config set %s %s" % (k, v))
    return "\n".join(lines)


def _command(*args, **kwargs):
    """/fintan            what was sent and what Fintan is doing
       /fintan setup      what is in place and what is still to do, with the commands
       /fintan sync       send new and changed skills now
       /fintan learn      send them and start a learning run
       /fintan all        send every skill in the folder, also the ones that were there before the plugin"""
    words = " ".join(str(a) for a in args if isinstance(a, str)).split()
    what = words[0].lower() if words else "status"
    try:
        if what == "setup":
            return setup_text()
        if what in ("sync", "learn", "all"):
            r = sync(learn=(what == "learn"), everything=(what == "all"))
            if r["error"]:
                return "Fintan: could not reach it (%s)" % r["error"]
            return "Fintan: sent %s%s" % (", ".join(r["sent"]) or "nothing new",
                                          "; learning started" if r["learning"] is not None else "")
        url = fintan_url()
        state = _load_state()
        waiting = [os.path.basename(os.path.dirname(p)) for p, _d in changed_skills(state)]
        line = "Fintan: %d skills on record, %d waiting%s" % (len(state), len(waiting),
                                                                 (" (%s)" % ", ".join(waiting[:8])) if waiting else "")
        if url is None:
            return line + "; FINTAN_URL is not on this machine"
        try:
            st = _get(url + "/fintan/status")
            return line + "; server at %s is up%s" % (url, ", learning now" if (st.get("learning") or {}).get("running") else "")
        except Exception:  # noqa: BLE001
            return line + "; no server answering at %s" % url
    except Exception as e:  # noqa: BLE001
        return "Fintan: %s" % str(e)[:160]


def register(ctx):
    note_existing()
    ctx.register_hook("on_session_end", _on_session_end)
    try:
        ctx.register_command("fintan", handler=_command,
                             description="Fintan: what was sent; 'sync' sends skills now; 'learn' also starts learning")
    except Exception:  # noqa: BLE001 - a Hermes without plugin commands: the hook is enough
        pass
