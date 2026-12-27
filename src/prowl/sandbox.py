"""Run a test from the pull request with no network, no secrets and nowhere else to write."""
import os
import shutil
import subprocess
import sys
import tempfile

from . import ReviewError, memory, processes
from .checkout import INSTALLED_DEPENDENCIES

TIMEOUT = 180
OUTPUT_LIMIT = 20000
# Where language toolchains live under a home folder. Everything else in it stays unreadable.
TOOLCHAINS = [
    ".nvm/versions", ".pyenv", ".rustup/toolchains", ".rustup/settings.toml", ".cargo/bin",
    ".cargo/registry", ".cargo/git", ".bun/bin", ".deno/bin", ".volta", ".asdf", ".local/share/uv",
    ".local/share/mise", ".local/share/fnm", "go/bin", "go/pkg/mod", "miniconda3", "anaconda3", "miniforge3",
]

# Tests get an empty home folder, so tools need telling where their real files are.
TOOL_HOMES = {
    "RUSTUP_HOME": ".rustup", "CARGO_HOME": ".cargo", "GOMODCACHE": "go/pkg/mod", "PYENV_ROOT": ".pyenv",
    "VOLTA_HOME": ".volta", "ASDF_DATA_DIR": ".asdf", "MISE_DATA_DIR": ".local/share/mise",
}
FILE_LIMIT = 2 * 1024 * 1024  # in blocks of 512 bytes, so 1 GB


def readable_paths(extra):
    home = os.path.realpath(os.path.expanduser("~"))
    wanted = [os.path.join(home, t) for t in TOOLCHAINS]
    wanted += [p for p in os.environ.get("PATH", "").split(os.pathsep) if os.path.isabs(p)]
    found = {os.path.realpath(p) for p in wanted + list(extra) if os.path.exists(p)}
    return home, sorted(p for p in found if not home.startswith(p.rstrip("/") + "/") and p != home)


def mac_profile(folder, home, readable):
    def q(path):
        return '"' + path.replace("\\", "\\\\").replace('"', '\\"') + '"'

    allowed = "\n  ".join(f"(subpath {q(p)})" for p in readable + [folder])
    return f"""(version 1)
(deny default)
(allow process-fork process-exec file-map-executable)
(allow signal process-info* (target same-sandbox))
(allow sysctl-read)
(allow ipc-posix-sem)
(allow mach-lookup
  (global-name "com.apple.system.opendirectoryd.libinfo")
  (global-name "com.apple.system.notification_center")
  (global-name "com.apple.system.logger"))
(allow file-read-metadata)
(allow file-read*)
(deny file-read-data (subpath "/Users") (subpath "/Volumes") (subpath {q(home)})
  (subpath "/private/var/folders") (subpath "/private/tmp") (subpath "/private/var/tmp")
  (subpath "/Library/Keychains"))
(allow file-read* file-read-data
  {allowed})
(deny file-read* file-read-data (subpath {q(os.path.realpath(memory.ROOT))}))
(allow file-write* (subpath {q(folder)})
  (literal "/dev/null") (literal "/dev/zero") (literal "/dev/dtracehelper"))
(allow file-ioctl (literal "/dev/dtracehelper"))
"""


def bwrap():
    """Its full path, found with Prowl's own PATH. A test's PATH starts with folders the pull request can
    fill, and a fake `bwrap` there would run with no sandbox at all."""
    path = shutil.which("bwrap", path=os.pathsep.join(
        p for p in os.environ.get("PATH", "").split(os.pathsep) if os.path.isabs(p)))
    if not path:
        raise ReviewError("I need a sandbox to run tests safely: a Mac, or Linux with `bwrap` installed.")
    return path


def wrap(command, folder, cwd, readable):
    home, paths = readable_paths(readable)
    shell = ["/bin/sh", "-c", f"ulimit -f {FILE_LIMIT}\n{command}"]
    if sys.platform == "darwin":
        return ["/usr/bin/sandbox-exec", "-p", mac_profile(folder, home, paths)] + shell
    args = [bwrap(), "--unshare-all", "--die-with-parent", "--new-session",
            "--ro-bind", "/", "/", "--proc", "/proc", "--dev", "/dev"]
    for private in {home, "/home", "/root", "/tmp", "/run", "/var/tmp", "/mnt", "/media"}:
        if os.path.isdir(private) and not os.path.islink(private):
            args += ["--tmpfs", private]
    for path in paths:
        args += ["--ro-bind", path, path]
    remembered = os.path.realpath(memory.ROOT)  # last, because it can be outside the home folder
    if os.path.isdir(remembered):
        args += ["--tmpfs", remembered]
    return args + ["--bind", folder, folder, "--chdir", cwd] + shell


def require():
    if sys.platform == "darwin" and os.path.exists("/usr/bin/sandbox-exec"):
        return
    if not sys.platform.startswith("linux"):
        raise ReviewError("I need a sandbox to run tests safely: a Mac, or Linux with `bwrap` installed.")
    bwrap()


def check(work):
    """Stop before reviewing if the sandbox can't run anything: every hunch would look unproven."""
    source = tempfile.mkdtemp(prefix="check-", dir=work)
    code, output = run_test(source, "check.txt", "sandbox works", "cat check.txt", work, {})
    if code != 0 or output.strip() != "sandbox works":
        raise ReviewError(f"The sandbox can't run tests here: {output.strip()[-300:] or code}")


def remove(folder):
    """Delete it, even if a test made some of it unreadable."""
    shutil.rmtree(folder, ignore_errors=True)
    if os.path.lexists(folder):
        subprocess.run(["chmod", "-R", "u+rwX", folder], stderr=subprocess.DEVNULL)
        shutil.rmtree(folder, ignore_errors=True)


def environment(project, home, temp, dependencies):
    """What a test can see. Nothing from the person's own environment except where programs are."""
    folders = [""] + sorted({os.path.dirname(place) for place in dependencies} - {""})
    # Otherwise a Python test can import a copy of the project that's installed on this computer.
    imports = [os.path.join(project, folder, src) for folder in folders for src in ("src", "")]
    installed = [os.path.join(project, place, ".bin" if place.endswith("node_modules") else "bin")
                 for place in sorted(dependencies, key=lambda place: place.count(os.sep))]
    path = [p for p in os.environ.get("PATH", "/usr/bin:/bin").split(os.pathsep) if os.path.isabs(p)]
    # Linux tests see only real folders, so a folder reached through a link is listed both ways.
    path += [real for real in map(os.path.realpath, path) if real not in path]
    real_home = os.path.expanduser("~")
    tools = {name: os.path.join(real_home, place) for name, place in TOOL_HOMES.items()
             if os.path.isdir(os.path.join(real_home, place))}
    return {**tools, "PYTHONPATH": os.pathsep.join(p.rstrip(os.sep) for p in imports if os.path.isdir(p)),
            "PATH": os.pathsep.join(installed + path), "HOME": home, "TMPDIR": temp,
            "CARGO_NET_OFFLINE": "true", "GOPROXY": "off", "GOTOOLCHAIN": "local",
            "LANG": "en_US.UTF-8", "CI": "1", "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1"}


def add_test(project, test_path, test_code):
    """Write the test into the copy. This runs outside the sandbox, so the path can't be trusted."""
    target = os.path.join(project, os.path.normpath(test_path))
    parent = os.path.realpath(os.path.dirname(target))
    # casefold, because a Mac treats `Node_Modules` and `node_modules` as the same folder
    parts = os.path.relpath(target, project).casefold().split(os.sep)
    if (parent != project and not parent.startswith(project + os.sep)) or \
            set(parts) & set(INSTALLED_DEPENDENCIES):
        raise ReviewError("The test file would be written outside the copied project.")
    try:
        os.makedirs(parent, exist_ok=True)
        with open(target, "x", encoding="utf-8") as file:
            file.write(test_code)
    except OSError as problem:
        raise ReviewError(f"The test file couldn't be created: {problem.strerror}")


def run_test(source, test_path, test_code, command, work, dependencies):
    """Copy `source`, add the test, run it. Returns (exit code or None, output).
    `dependencies` maps each folder's place in the project to the real one."""
    # Beside `work`, never in it: an AI can be reading `work` while a hostile test makes links here.
    runs = os.path.realpath(work) + "-runs"
    os.makedirs(runs, exist_ok=True)
    folder = tempfile.mkdtemp(prefix="run-", dir=runs)
    try:
        project = os.path.join(folder, "project")
        shutil.copytree(source, project, symlinks=True)
        # Before linking, so that the test can't be written through a link into real dependencies.
        add_test(project, test_path, test_code)
        for place, real in dependencies.items():
            link = os.path.join(project, place)
            parent = os.path.dirname(link)
            # Checkout already turns links into plain text. This doesn't rely on it.
            if os.path.realpath(parent) != os.path.normpath(parent):
                continue
            if os.path.isdir(parent) and not os.path.lexists(link):
                os.symlink(real, link)
        home, temp = os.path.join(folder, "home"), os.path.join(folder, "tmp")
        os.mkdir(home)
        os.mkdir(temp)
        env = environment(project, home, temp, dependencies)
        with tempfile.TemporaryFile() as out:
            code = processes.run(wrap(command, folder, project, dependencies.values()), TIMEOUT,
                                 cwd=project, env=env, stdout=out, stderr=subprocess.STDOUT)
            size = out.seek(0, os.SEEK_END)
            out.seek(0)
            text = out.read(OUTPUT_LIMIT)
            if size > OUTPUT_LIMIT:
                out.seek(max(OUTPUT_LIMIT, size - OUTPUT_LIMIT))
                text += b"\n[...]\n" + out.read(OUTPUT_LIMIT)
            return code, text.decode("utf-8", "replace")
    finally:
        remove(folder)
