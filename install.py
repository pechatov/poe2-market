#!/usr/bin/env python3
"""Build from a clean Exile UI commit, then switch the local installation."""
import argparse
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parent
DATA = Path(os.getenv("XDG_DATA_HOME", Path.home() / ".local/share")) / "exile-ui"
LAUNCHER = Path.home() / ".local/bin/poe2-exile-ui"
REPO = "https://github.com/Lailloken/Exile-UI.git"
PIN = (ROOT / "upstream-revision").read_text().strip()
AHK = "autohotkey/AutoHotkeyU64.exe"
OCR = "tessdata/eng.traineddata"
AHK_HASH = "effdea83c6b7a1dc2ce9e9d40e91dfd59bed9fcbd580903423648b7ca97d9696"
OCR_HASH = "7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2"
ZIP_HASH = "6f3663f7cdd25063c8c8728f5d9b07813ced8780522fd1f124ba539e2854215f"


def run(*argv, **kwargs):
    return subprocess.run(argv, check=True, **kwargs)


def dependencies():
    for name in ("git", "curl", "tesseract", "xdotool", "xprop", "pgrep"):
        if not shutil.which(name):
            sys.exit(f"Missing dependency: {name}")
    if sys.version_info < (3, 12):
        sys.exit("Python 3.12+ required")
    import requests
    from PIL import ImageFont
    ImageFont.truetype("DejaVuSans-Bold.ttf", 14)


def download(url, dest):
    run("curl", "-fsSL", "--retry", "2", "--max-time", "120", "-o", dest, url)


def matches(path, digest):
    return path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == digest


def runtime(stage):
    for name, digest in ((AHK, AHK_HASH), (OCR, OCR_HASH)):
        dest = stage / name
        dest.parent.mkdir(exist_ok=True)
        if matches(DATA / name, digest):
            shutil.copyfile(DATA / name, dest)
        elif name == AHK:
            archive = stage.parent / "ahk.zip"
            download("https://www.autohotkey.com/download/1.1/AutoHotkey_1.1.37.02.zip", archive)
            if not matches(archive, ZIP_HASH):
                sys.exit("Unexpected AutoHotkey archive checksum")
            with zipfile.ZipFile(archive) as z:
                dest.write_bytes(z.read(dest.name))
        else:
            download("https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/main/eng.traineddata", dest)
        if not matches(dest, digest):
            sys.exit(f"Checksum mismatch: {name}")


def checkout(app, repo, revision):
    # GitHub archives omit Act Decoder maps via export-ignore.
    run("git", "init", "-q", app)
    run("git", "-C", app, "fetch", "-q", "--depth=1", "--no-tags", "--", repo, revision)
    head = run("git", "-C", app, "rev-parse", "FETCH_HEAD", stdout=subprocess.PIPE, text=True)
    if head.stdout.strip() != revision:
        sys.exit("Unexpected Exile UI revision")
    run("git", "-C", app, "-c", "core.autocrlf=false", "checkout", "-q", "--detach", revision)
    shutil.rmtree(app / ".git")
    if any(p.is_symlink() for p in app.rglob("*")):
        sys.exit("Review upstream symlinks before installing")
    decoder = app / "img/GUI/act-decoder"
    files = json.loads((decoder / "file-list 2.json").read_text(encoding="utf-8-sig"))
    if not files or not all((decoder / "zones 2" / key).is_file() for key in files):
        sys.exit("Incomplete Act Decoder maps")
    run(sys.executable, "-B", ROOT / "integration/patch.py", app)


def preserve(old, app):
    # Keep user content out of the patcher's recursive AHK rewrites.
    for pattern in ("ini", "ini 2", "exports", "add-ons", "cheat-sheets*",
                    "img/Recognition*", "img/GUI/skill-tree*", "img/GUI/vaal street*",
                    "modules/hotkeys?custom*", "data/global/leagues*.json",
                    "data/global/?stash-ninja??prices*", "img/*.json", "img/*.jpg"):
        for source in old.glob(pattern):
            dest = app / source.relative_to(old)
            if source.is_dir():
                shutil.copytree(source, dest, dirs_exist_ok=True, symlinks=True)
            else:
                shutil.copy2(source, dest, follow_symlinks=False)


def write_ini(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-16", newline="\r\n")


def presets(app):
    for source in (ROOT / "config").glob("ini*/*.ini"):
        dest = app / source.relative_to(ROOT / "config")
        if not dest.exists():
            write_ini(dest, source.read_text())
    guide = app / "ini 2/leveling guide.ini"
    if not guide.exists():
        path = app / "data/english/[leveltracker] default guide 2.json"
        acts = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(acts, list) or len(acts) != 7:
            sys.exit("Review the new campaign guide format")
        lines = ["[Info]", "custom=0", "optionals=1", "[Guide]"]
        for i, act in enumerate(acts, 1):
            pages = json.dumps([page for page in act if page], ensure_ascii=False, separators=(",", ":"))
            lines.append(f'act{i}="{pages}"')
        write_ini(guide, "\n".join(lines + ["[progress]", "pages=0", ""]))
    sample = app / "img/Recognition (1440p)/GUI/runeshaping 2.bmp"
    if not sample.exists():
        sample.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / "config" / sample.name, sample)
    (app / "data/log.txt").touch()


def migrate_prices(old, new):
    # The original timer called the client with a LAN URL embedded in its source.
    if (old / "prices.url").is_file():
        shutil.copyfile(old / "prices.url", new / "prices.url")
    elif (old / "favours_prices.py").is_file():
        code = (old / "favours_prices.py").read_text()
        match = re.search(r'os.environ.get\("POE_PRICES_URL", "(http://[0-9.]+:30126/v1/prices)"\)', code)
        if match:
            (new / "prices.url").write_text(match[1] + "\n")


def prepare(stage, repo, revision):
    app = stage / "app"
    checkout(app, repo, revision)
    shutil.copytree(ROOT / "integration", stage / "integration",
                    ignore=shutil.ignore_patterns("__pycache__", ".*", "*.pyc", "prices.url"))
    migrate_prices(DATA / "integration", stage / "integration")
    preserve(DATA / "app", app)
    presets(app)
    runtime(stage)
    leagues = app / "data/global/leagues 2.json"
    if not leagues.exists():
        temp = stage.parent / "leagues.json"
        try:
            download("https://raw.githubusercontent.com/Lailloken/Exile-UI/refs/heads/misc/leagues%202.json", temp)
            if json.loads(temp.read_text())["sc"]["trade"]["standard"] != "Standard":
                raise ValueError
            temp.replace(leagues)
        except (subprocess.CalledProcessError, ValueError, TypeError, KeyError):
            print("Refresh leagues in Exile UI settings.", file=sys.stderr)
    (stage / "source-commit.txt").write_text(revision + "\n")
    print(f"Prepared {revision}")


def ensure_closed():
    pattern = r"([A]utoHotkeyU64.exe.*(Exile UI|launch|watch-overlay)\.ahk|[P]athOfExile(Steam|_x64Steam)?\.exe|[/]bin/poe2-exile-ui( |$))"
    if subprocess.run(["pgrep", "-if", "-u", str(os.getuid()), pattern], stdout=subprocess.DEVNULL).returncode != 1:
        sys.exit("Close Path of Exile and Exile UI before installing, or use --check.")


def activate(stage):
    ensure_closed()
    DATA.mkdir(exist_ok=True)
    LAUNCHER.parent.mkdir(parents=True, exist_ok=True)
    backup = DATA.parent / "exile-ui-backups" / datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    backup.mkdir(parents=True)
    print(f"Backup: {backup}", flush=True)
    if LAUNCHER.exists() or LAUNCHER.is_symlink():
        shutil.copy2(LAUNCHER, backup / LAUNCHER.name, follow_symlinks=False)
    swapped = []
    with tempfile.TemporaryDirectory(dir=LAUNCHER.parent) as temp:
        launcher = Path(temp) / LAUNCHER.name
        shutil.copy2(ROOT / "bin" / LAUNCHER.name, launcher)
        try:
            for source in sorted(stage.iterdir()):
                dest = DATA / source.name
                if dest.exists() or dest.is_symlink():
                    dest.rename(backup / source.name)
                swapped.append(dest)
                source.rename(dest)
            launcher.replace(LAUNCHER)
        except BaseException:
            for dest in reversed(swapped):
                if dest.exists():
                    dest.rename(stage / dest.name)
                old = backup / dest.name
                if old.exists() or old.is_symlink():
                    old.rename(dest)
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", default=PIN, help="full Exile UI commit SHA")
    parser.add_argument("--repo", default=REPO, help="upstream Git URL or local Git repository")
    parser.add_argument("--check", action="store_true", help="prepare in a temporary directory and discard")
    args = parser.parse_args()
    if not re.fullmatch("[0-9a-f]{40}", args.ref):
        parser.error("--ref requires a full lowercase commit SHA")
    os.umask(0o077)
    dependencies()
    if args.check:
        with tempfile.TemporaryDirectory() as temp:
            prepare(Path(temp) / "data", args.repo, args.ref)
        return
    ensure_closed()
    DATA.parent.mkdir(parents=True, exist_ok=True)
    with (DATA.parent / ".exile-ui.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with tempfile.TemporaryDirectory(dir=DATA.parent) as temp:
            stage = Path(temp) / "data"
            prepare(stage, args.repo, args.ref)
            activate(stage)
    print(f'Steam launch options: "{LAUNCHER}" %command%')


if __name__ == "__main__":
    main()
