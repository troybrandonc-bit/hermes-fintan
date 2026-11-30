"""Fintan plugin for Hermes Agent.

Fintan is an open model that keeps learning on your own GPU (https://huggingface.co/fintanlabs). When a Hermes session
ends, this plugin looks through the Hermes skills folder and sends every new or changed SKILL.md to the Fintan server
running on this machine. Fintan learns them into its weights on its next learning run.

What it touches, for the profile the session belongs to:
  reads    <that profile's Hermes home>/skills/**/SKILL.md   (and ~/.agents/skills)
  writes   <that profile's Hermes home>/plugin-data/fintan/sent.json   (one hash per skill file: a skill is sent once)
  network  the Fintan server only, by default http://127.0.0.1:8900. A server on another machine is refused unless
           that is allowed in the settings. The full text of each skill goes to that server and is learnt there.

Settings, all optional, per profile (plugins.entries.fintan.settings in the profile's config.yaml, or
`hermes plugins config fintan`); the environment variable is used when the setting is not there:
  url            FINTAN_URL            where Fintan's front door listens (default http://127.0.0.1:8900)
  learn          FINTAN_HERMES_LEARN   start a learning run as soon as a skill was sent (default: Fintan's own schedule)
  allow_remote   FINTAN_ALLOW_REMOTE   allow a server that is not this machine
  send_existing  FINTAN_HERMES_ALL     on the first start, also send the skills that were already there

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
_CTX = None            # the plugin context Hermes hands to register(): this profile's settings are read through it


def hermes_home():
    """The Hermes home of the profile this call belongs to. One gateway serves many profiles and its environment
    only holds the home of the profile it was started with, so the home is asked from Hermes on every call
    (hermes_constants.get_hermes_home). Outside Hermes (the tests): HERMES_HOME, else ~/.hermes."""
    try:
        from hermes_constants import get_hermes_home
        return str(get_hermes_home())
    except Exception:  # noqa: BLE001 - not running inside Hermes
        return os.path.expanduser(os.environ.get("HERMES_HOME") or "~/.hermes")


def setting(key, env, default=None):
    """a setting of this profile (plugins.entries.fintan.settings.<key>), else the environment variable, else the default"""
    if _CTX is not None:
        try:
            v = _CTX.get_config(key, None)
            if v is not None and v != "":
                return v
        except Exception:  # noqa: BLE001 - no settings for this profile
            pass
    v = os.environ.get(env)
    return v if v not in (None, "") else default


def on(v):
    return v is True or str(v).strip().lower() in ("1", "true", "yes", "on")


def skill_dirs():
    return [os.path.join(hermes_home(), "skills"), os.path.expanduser("~/.agents/skills")]


def state_path():
    return os.path.join(hermes_home(), "plugin-data", NAME, "sent.json")


def fintan_url():
    """the front door's address, or None when it points off this machine and that was not allowed"""
    url = str(setting("url", "FINTAN_URL", "http://127.0.0.1:8900")).rstrip("/")
    host = urllib.parse.urlparse(url).hostname or ""
    if host not in LOCAL and not on(setting("allow_remote", "FINTAN_ALLOW_REMOTE", False)):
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
    if os.path.exists(state_path()) or on(setting("send_existing", "FINTAN_HERMES_ALL", False)):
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
        res["error"] = "the Fintan address is not on this machine; allow it with the allow_remote setting"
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
            if learn if learn is not None else on(setting("learn", "FINTAN_HERMES_LEARN", False)):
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
        lines.append("1. Fintan server: its address is not on this machine. Change the url setting, or allow it "
                     "with allow_remote (hermes plugins config fintan).")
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
            return line + "; the Fintan address is not on this machine"
        try:
            st = _get(url + "/fintan/status")
            return line + "; server at %s is up%s" % (url, ", learning now" if (st.get("learning") or {}).get("running") else "")
        except Exception:  # noqa: BLE001
            return line + "; no server answering at %s" % url
    except Exception as e:  # noqa: BLE001
        return "Fintan: %s" % str(e)[:160]


def register(ctx):
    global _CTX
    _CTX = ctx
    note_existing()
    ctx.register_hook("on_session_end", _on_session_end)
    try:
        ctx.register_command("fintan", handler=_command,
                             description="Fintan: what was sent; 'sync' sends skills now; 'learn' also starts learning")
    except Exception:  # noqa: BLE001 - a Hermes without plugin commands: the hook is enough
        pass
