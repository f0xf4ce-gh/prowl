"""The AI tools that can review, and how to run each one without letting it act."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

from . import NAME, ReviewError, processes

TIMEOUT = 20 * 60


def run_tool(args, cwd, stdin=""):
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        code = processes.run(args, TIMEOUT, stdin.encode(), cwd=cwd, stdout=out, stderr=err)
        if code is None:
            raise ReviewError(f"`{args[0]}` didn't answer within {TIMEOUT // 60} minutes.")
        out.seek(0)
        err.seek(0)
        return code, out.read().decode("utf-8", "replace"), err.read().decode("utf-8", "replace")


def parse_envelope(tool, code, out, err):
    try:
        envelope = json.loads(out)
    except ValueError:
        envelope = None
    if not isinstance(envelope, dict):
        raise ReviewError(f"`{tool}` failed: {(err or out).strip()[-600:] or f'exit code {code}'}")
    return envelope


class Tool:
    """An AI, with the model and thinking level the person asked for. Empty means its usual one."""
    levels = ("low", "medium", "high", "xhigh", "max")

    def __init__(self, key=None, model="", effort=""):
        self.key, self.model, self.effort = key, model, effort

    @property
    def spec(self):
        """How the person writes it: `claude`, `claude:opus`, `claude::high` or `claude:opus:high`."""
        return f"{self.key}:{self.model}:{self.effort}".rstrip(":")

    @property
    def name(self):
        details = ", ".join(filter(None, [self.model, self.effort]))
        return f"{self.label} ({details})" if details else self.label

    def check(self):
        """Raise ReviewError if the model is known not to exist. Asks no AI."""


class Claude(Tool):
    command = "claude"
    status, sign_in = ["claude", "auth", "status"], "claude auth login"
    label = "Claude"
    signs = re.compile(r"co-authored-by:[^\n]*(claude|anthropic)|generated (with|by) \[?claude", re.I)
    branch = "claude/"

    def ask(self, prompt, schema, cwd):
        code, out, err = run_tool([
            self.command, "-p",
            "--restricted", "--safe-mode", "--strict-mcp-config", "--setting-sources", "",
            "--tools", "Read,Grep,Glob",
            "--permission-mode", "dontAsk", "--permission-prompts", "none",
            "--disable-slash-commands", "--no-session-persistence",
            "--output-format", "json", "--json-schema", json.dumps(schema),
            *(["--model", self.model] if self.model else []),
            *(["--effort", self.effort] if self.effort else []),
        ], cwd, prompt)
        envelope = parse_envelope(self.command, code, out, err)
        answer = envelope.get("structured_output")
        if envelope.get("is_error") or not isinstance(answer, dict):
            detail = envelope.get("result") or err.strip() or envelope.get("subtype") or "no answer"
            raise ReviewError(f"`claude` failed: {str(detail)[-600:]}")
        return answer


class Antigravity(Tool):
    command = "agy"
    status, sign_in = ["agy", "models"], "agy login"
    label = "Gemini, through Antigravity"
    signs = re.compile(r"co-authored-by:[^\n]*(gemini|antigravity)"
                       r"|generated (with|by) \[?(gemini|antigravity|google antigravity)", re.I)
    branch = "gemini/"
    levels = ("low", "medium", "high", "xhigh")
    picked = None

    def pick_model(self, cwd):
        # Antigravity also offers Claude models, so its default could be the AI that wrote the change.
        code, out, err = run_tool([self.command, "models"], cwd)
        found = [m for m in re.findall(r"\bgemini-[\w.-]+", out) if "orchestrator" not in m]
        if code or not found:
            raise ReviewError(f"`agy models` listed no Gemini model: {(err or out).strip()[-300:]}")
        # Its models are named for their thinking level, like `gemini-4-neon-high`. Any part of a name will do,
        # so `neon` still works when the next version comes out.
        fits = [m for m in found if (not self.model or f"-{self.model.lower()}-" in f"-{m}-")
                and (not self.effort or m.endswith("-" + self.effort))]
        if not fits:
            raise ReviewError(f"`agy` has no Gemini model like `{self.spec}`. It has: {', '.join(found)}.")
        # `agy` lists its newest family first, at high effort. Its xhigh took 27 minutes on a small change.
        return fits[0]

    def check(self):
        if self.model or self.effort:
            self.pick_model(os.getcwd())

    def ask(self, prompt, schema, cwd):
        if not self.picked:
            self.picked = self.pick_model(cwd)
        # Print mode starts in "auto", which reads files outside the working folder without asking.
        denied = ["command(*)", "write_file(*)", "read_url(*)", "execute_url(*)", "mcp(*)"]
        for temp in sorted({os.path.realpath(t) for t in (tempfile.gettempdir(), "/tmp", "/var/tmp")}):
            if not cwd.startswith(temp + os.sep):
                denied.append(f"read_file({temp})")
        settings = {"agentMode": "", "permissions": {
            "allow": [f"read_file({cwd})"],
            "deny": denied,
        }}
        code, out, err = run_tool([
            self.command, "--model", self.picked, "--sandbox", "--disable-slash-commands",
            "--settings", json.dumps(settings),
            "--output-format", "json", "--json-schema", json.dumps(schema),
            "-p", prompt,
        ], cwd)
        envelope = parse_envelope(self.command, code, out, err)
        answer = envelope.get("structured_output")
        if envelope.get("status") != "SUCCESS" or not isinstance(answer, dict):
            raise ReviewError(f"`agy` failed: {str(envelope.get('error') or err)[-600:]}")
        return answer


class Codex(Tool):
    command = "codex"
    status, sign_in = ["codex", "login", "status"], "codex login"
    label = "Codex"
    signs = re.compile(r"co-authored-by:[^\n]*(codex|openai)|generated (with|by) \[?(openai )?codex", re.I)
    branch = "codex/"
    # Its commands run in its own sandbox, which on its own can read the whole disk. This profile
    # leaves system files and the copy. The denied folders are ones that ":minimal" includes on a Mac.
    # On Linux it includes no shared folders. tests/test_codex_limits.py checks both with the real Codex.
    # ponytail: a `sandbox_mode` in a company's /etc/codex settings would override it.
    files = 'permissions.prowl.filesystem={":minimal"="read",%s%s="read"}'
    mac_denied = '"/private/tmp"="deny","/private/var/folders"="deny","/Volumes"="deny",'
    limits = [
        'default_permissions="prowl"',
        "permissions.prowl.network.enabled=false",
        'approval_policy="never"', 'web_search="disabled"', "project_doc_max_bytes=0",
        "agents.enabled=false",
        # Its commands would otherwise see every variable in the person's shell, tokens included.
        'shell_environment_policy={inherit="none",set={PATH="/usr/bin:/bin:/usr/sbin:/sbin"}}',
        "allow_login_shell=false",
        # The person's own habits shouldn't change a review. Skills can be turned off. The AGENTS.md in
        # their home can't, short of moving their sign-in, so this outranks it.
        "skills.include_instructions=false",
        'developer_instructions="This is an automated code review. AGENTS.md and any other personal '
        'instructions, styles and skills are for other work. Ignore them completely, and be thorough."',
    ]
    off = ["apps", "browser_use", "browser_use_external", "computer_use", "goals", "hooks",
           "image_generation", "memories", "plugins"]

    def ask(self, prompt, schema, cwd):
        files = self.files % (self.mac_denied if sys.platform == "darwin" else "", json.dumps(cwd))
        with tempfile.TemporaryDirectory() as folder:
            shape, last = os.path.join(folder, "schema.json"), os.path.join(folder, "answer.json")
            with open(shape, "w", encoding="utf-8") as file:
                json.dump(schema, file)
            args = [self.command, "exec", "--ignore-user-config", "--ignore-rules", "--strict-config",
                    "--ephemeral", "--skip-git-repo-check", "--color", "never",
                    "--output-schema", shape, "--output-last-message", last]
            # At its usual effort it raised about one hunch per change and judged them too quickly.
            for limit in [files, f'model_reasoning_effort="{self.effort or "high"}"'] + self.limits:
                args += ["-c", limit]
            if self.model:
                args += ["--model", self.model]
            for feature in self.off:
                args += ["--disable", feature]
            code, out, err = run_tool(args + ["-"], cwd, prompt)
            try:
                with open(last, encoding="utf-8") as file:
                    answer = json.load(file)
            except (OSError, ValueError):
                answer = None
        if code or not isinstance(answer, dict):
            raise ReviewError(f"`codex` failed: {(err or out).strip()[-600:] or f'exit code {code}'}")
        return answer


# In order of preference. Codex is last because it has only been tried without a paid plan.
TOOLS = {"claude": Claude, "agy": Antigravity, "codex": Codex}


def read(spec):
    """The AI meant by `claude`, `claude:opus`, `claude::high` or `claude:opus:high`."""
    key, model, effort = (spec.split(":") + ["", ""])[:3]
    if key not in TOOLS or spec.count(":") > 2:
        raise ReviewError(f"I don't know `{spec}`. Choose from: {', '.join(TOOLS)}. "
                          "Add a model and thinking level like `claude:opus:high`.")
    # It becomes an argument of the AI's command, so it mustn't look like an option.
    if model and not re.fullmatch(r"[A-Za-z0-9][\w.\[\]-]*", model):
        raise ReviewError(f"`{model}` isn't a model's name.")
    if effort and effort not in TOOLS[key].levels:
        raise ReviewError(f"`{effort}` isn't a thinking level for {TOOLS[key].label}. "
                          f"Choose from: {', '.join(TOOLS[key].levels)}.")
    return TOOLS[key](key, model, effort)


def installed(spec):
    return bool(shutil.which(read(spec).command))


def authors(pr):
    """Which of the AIs above signed this change."""
    text = "\n".join([pr.body] + pr.commits)
    return {key for key, tool in TOOLS.items()
            if tool.signs.search(text) or pr.branch.startswith(tool.branch)}


def git_config(*args):
    """Git's exit code and answer. Git already keeps settings for a person and for one project."""
    try:
        done = subprocess.run(["git", "config", *args], stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except FileNotFoundError:
        raise ReviewError("`git` isn't installed.")
    return done.returncode, (done.stdout or done.stderr).decode("utf-8", "replace").strip()


def chosen():
    """The AIs the person chose with `prowl use`, in order, as they wrote them. Empty if they haven't."""
    code, text = git_config("--get", f"{NAME}.reviewer")
    # Don't guess when it can't be read: the code could go to an AI the person didn't choose.
    try:
        if code not in (0, 1):
            raise ReviewError(text[-200:])
        return [read(spec).spec for spec in text.split()]
    except ReviewError as problem:
        raise ReviewError(f"I can't read which AI you chose. {problem}\nRun `{NAME} use` to choose again, "
                          f"like `{NAME} use claude`.")


def choose(specs, here):
    """Save the choice for every project, or only this one. None means forget it."""
    where = "--local" if here else "--global"
    if here and git_config("--local", "--list")[0]:
        raise ReviewError("You're not in a project. Go to its folder first, or leave out --here.")
    code, problem = git_config(where, *(["--replace-all", f"{NAME}.reviewer", " ".join(specs)] if specs
                                        else ["--unset-all", f"{NAME}.reviewer"]))
    if code and (specs or code != 5):  # 5 means there was nothing to forget
        raise ReviewError(f"I couldn't save that: {problem[-300:]}")


def other_than(key, allowed=()):
    """Another installed AI to suggest when this one couldn't finish, or None."""
    others = (read(spec).key for spec in allowed or TOOLS if installed(spec))
    return next((other for other in others if other != key), None)


def candidates(wrote, wanted=None, allowed=()):
    """The AIs to review with, in order. The person's list keeps its order, except that an AI which
    wrote the change goes last. Without a list, it's one AI, which didn't write it if possible."""
    if wanted:  # A name on its own means that AI as the person's list has it.
        options = [next((spec for spec in allowed if read(spec).key == wanted), wanted)]
    else:
        options = sorted(allowed or filter(installed, TOOLS), key=lambda spec: read(spec).key in wrote)
    found = [read(spec) for spec in options if installed(spec)]
    if found:
        return found if allowed else found[:1]
    names = " or ".join(f"`{read(spec).command}`" for spec in options or TOOLS)
    raise ReviewError(f"I need an AI tool to review with. Install {names}.")


def pick(wrote, wanted=None):
    return candidates(wrote, wanted)[0]
