# Fintan for Hermes Agent

Hermes writes skills as it works. This plugin sends them to Fintan, and Fintan learns them into its weights.

## What it does

[Fintan](https://huggingface.co/fintanlabs) is an open model that keeps learning on your own GPU. It is Qwen3.5
underneath, and there is a 9B and a 4B.

When a Hermes session ends, the plugin looks through the Hermes skills folder and sends every new or changed skill to
the Fintan server on the same machine. Fintan learns them on its next learning run. A skill is sent once, and again
only if it changes.

Hermes ships with about 45 skills of its own. Those, and any others already in the folder when you install the plugin,
are noted and not sent. Only skills written or changed after that go across.

We tested the idea on Fintan-9B with two Hermes skills, each asked for 8 times in ways that never name the skill:

| | Before learning | After |
|---|---|---|
| Release notes written the way the skill says | 0 of 8 | 8 of 8 |
| Incident summaries in the skill's five lines | 0 of 8 | 6 of 8 |

2 of 2,000 ordinary requests were sent to the skill update by mistake.

## Quick start

**1. Start Fintan** (once, on the machine Hermes runs on; it needs an NVIDIA GPU):

```
pip install -U huggingface_hub
hf download fintanlabs/Fintan-4B --local-dir fintan-4b
cd fintan-4b
bash scripts/serve_vllm.sh
```

The model page ([Fintan-4B](https://huggingface.co/fintanlabs/Fintan-4B),
[Fintan-9B](https://huggingface.co/fintanlabs/Fintan-9B)) lists what to install first and which card each one needs.

**2. Add the plugin to Hermes:**

```
hermes plugins install troybrandonc-bit/hermes-fintan
hermes plugins enable fintan
```

That is all. Hermes keeps using whatever model it already uses, and Fintan runs next to it. In Hermes, `/fintan setup`
shows what is in place and what is still to do.

**3. Optional: use Fintan as the model Hermes talks to.** Hermes needs a context of at least 64,000 tokens and Fintan
starts with 4,096, so start it with a longer one:

```
sed -i 's/--max-model-len 4096/--max-model-len 65536/' scripts/serve_vllm.sh
bash scripts/serve_vllm.sh
```

Then tell Hermes where it is (`/fintan setup` prints these with the right model name):

```
hermes config set model.provider custom
hermes config set model.base_url http://127.0.0.1:8900/v1
hermes config set model.default fintan-4b
hermes config set model.context_length 65536
```

We ran it that way with Fintan-4B on one 48 GB card. We have not tried the long context on a smaller card.

## Use

Nothing to do. Skills go across when a session ends.

| Command | What it does |
|---|---|
| `/fintan` | How many skills are on record, how many are waiting, and whether the server is up |
| `/fintan setup` | What is in place and what is still to do, with the exact commands |
| `/fintan sync` | Send new and changed skills now |
| `/fintan learn` | Send them and start a learning run straight away |
| `/fintan all` | Send every skill in the folder, also the ones that were there before the plugin |

## Settings

All optional, and separate for each Hermes profile. Set them with `hermes plugins config fintan`, or in the profile's
`config.yaml` under `plugins.entries.fintan.settings`. If a setting is not there, the environment variable is used.

| Setting | Environment variable | Default | What it does |
|---|---|---|---|
| `url` | `FINTAN_URL` | `http://127.0.0.1:8900` | Where Fintan listens |
| `learn` | `FINTAN_HERMES_LEARN` | off | Starts a learning run as soon as a skill was sent. Otherwise Fintan learns on its own schedule |
| `allow_remote` | `FINTAN_ALLOW_REMOTE` | off | Allows a Fintan server on another machine |
| `send_existing` | `FINTAN_HERMES_ALL` | off | On the first start, also sends the skills that were already there |

## What it touches

- Reads `SKILL.md` files in the skills folder of the profile the session belongs to, and in `~/.agents/skills`.
- Sends the full text of each new or changed skill to the Fintan server, where it is learnt into the model's weights.
- Writes one file in that profile's home, `plugin-data/fintan/sent.json`, with a hash per skill so nothing is sent
  twice.
- Talks to the Fintan server and nothing else. By default that is this machine, and an address on another machine is
  refused unless `allow_remote` is on.
- Standard library only, no dependencies. If Fintan is not running, nothing happens and the skills wait.

## Tests

```
python tests/test_plugin.py
```

This runs the plugin against a stand-in for Fintan's server. No model and no Hermes needed.

## Status

Early, and made by one person. If something breaks, open an issue here.

Checked with Hermes Agent 0.23.5 on 30 November 2026: it passes `hermes plugins validate` and `hermes plugins doctor`,
and in a real session a skill added after the plugin was installed reached Fintan when the session ended. With several
profiles, each profile's own skills and settings are used.

MIT licence.
