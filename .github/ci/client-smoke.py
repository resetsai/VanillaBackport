"""Run the packaged JARs in disposable NeoForge clients on a virtual display."""
from pathlib import Path
import hashlib
import os
import re
import shutil
import subprocess
import time

from minecraft_launcher_lib.command import get_minecraft_command
from minecraft_launcher_lib.mod_loader import get_mod_loader

home = Path(os.environ["RUNNER_TEMP"]) / "client"
home.mkdir(exist_ok=True)
java = os.environ["JAVA_HOME"] + "/bin/java"
version = "21.1.269"
loader = get_mod_loader("neoforge")
print("Installing Minecraft 1.21.1 and NeoForge", version, flush=True)
for attempt in range(3):
    try:
        version_id = loader.install("1.21.1", home, loader_version=version, java=java,
                                    callback={"setStatus": lambda s: print(s, flush=True) if not s.startswith("Download") else None})
        break
    except Exception as exc:
        if isinstance(exc, subprocess.CalledProcessError):
            for buf in (exc.stdout, exc.stderr):
                if buf:
                    print(buf.decode(errors="replace")[-3000:])
        if attempt == 2:
            raise
        print("Retrying installer", type(exc).__name__, flush=True)
        time.sleep(4)

def xdo(*args):
    return subprocess.check_output(["xdotool", *args], text=True, timeout=8).strip()

def screen(window):
    import io
    from PIL import Image, ImageOps
    raw = subprocess.check_output(["import", "-window", window, "png:-"], timeout=12)
    im = Image.open(io.BytesIO(raw)).convert("RGB")
    pixels = ImageOps.grayscale(im).point(lambda n: 0 if n > 207 else 255, mode='1')
    stream = io.BytesIO()
    pixels.resize((im.width*2, im.height*2), Image.Resampling.NEAREST).save(stream, "PNG")
    out = subprocess.run(["tesseract", "stdin", "stdout", "--psm", "11"], capture_output=True, input=stream.getvalue(), timeout=12)
    print("Screen:", out.stdout.decode(errors="replace")[:600].replace("\n", " "), flush=True)

def play_demo():
    windows = xdo("search", "--onlyvisible", "--name", "Minecraft").splitlines()
    for window in windows:
        geometry = xdo("getwindowgeometry", "--shell", window)
        width = int(re.search(r"WIDTH=(\d+)", geometry)[1])
        height = int(re.search(r"HEIGHT=(\d+)", geometry)[1])
        if width < 600 or height < 400:
            continue
        print("Demo client ready", width, height, xdo("getwindowname", window), flush=True)
        xdo("windowfocus", window)
        screen(window)
        xdo("mousemove", "--window", window, str(width // 2), str(height // 4 + 116))
        time.sleep(0.5)
        xdo("mousedown", "1")
        time.sleep(0.35)
        xdo("mouseup", "1")
        return window
    raise RuntimeError("Demo client window not found")

def test(extra):
    label = "with-TerraBlender" if extra else "required-only"
    print("::group::Smoke test", label, flush=True)
    mods = home / "mods"
    mods.mkdir(exist_ok=True)
    for jar in [*Path("dist").glob("*.jar"), *extra]:
        print(jar.name, hashlib.sha256(jar.read_bytes()).hexdigest(), flush=True)
        shutil.copy2(jar, mods / jar.name)
    (home / "options.txt").write_text(
        "version:3955\nonboardAccessibility:false\nshowAutosaveIndicator:false\n"
        "guiScale:2\nrenderDistance:4\nsimulationDistance:5\nmaxFps:30\n"
        "enableVsync:false\nfullscreen:false\nlang:en_us\n")
    options = {
        "username": "SmokeTest", "uuid": "00000000000040008000000000000001", "token": "0",
        "executablePath": java, "demo": True, "launcherName": "CI",
        "jvmArguments": ["-Xmx5G", "-Xms512M", "-Djava.awt.headless=false",
                         "-Dforge.logging.console.level=info", "-Dfml.earlyprogresswindow=false",
                         "-Dfml.disableVersionCheck=true", "-Dorg.lwjgl.opengl.Display.allowSoftwareOpenGL=true"],
    }
    cmd = get_minecraft_command(version_id, home, options)
    if "--demo" not in cmd:
        cmd.append("--demo")
    log = home / (label + ".log")
    with log.open("w") as output:
        client = subprocess.Popen(cmd, cwd=home, stdout=output, stderr=subprocess.STDOUT)
    start = time.monotonic()
    shown = clicked = None
    joined = False
    attempted_key = False
    retried = False
    try:
        while time.monotonic() - start < 175:
            text = log.read_text(errors="replace")
            if client.poll() is not None:
                raise RuntimeError(f"Client exited with {client.returncode}")
            if "joined the game" in text or "logged in with entity id" in text:
                time.sleep(7)
                joined = True
                break
            if shown is None and ("textures/atlas/gui.png-atlas" in text or "textures/atlas/blocks.png-atlas" in text):
                shown = time.monotonic()
            if shown and not clicked and time.monotonic() - shown > 16:
                window = play_demo()
                clicked = time.monotonic()
            if clicked and "Starting integrated minecraft server" not in text and "Preparing spawn area" not in text:
                if not attempted_key and time.monotonic() - clicked > 15:
                    screen(window)
                    xdo("key", "Tab")
                    time.sleep(0.5)
                    xdo("key", "Return")
                    attempted_key = True
                if not retried and time.monotonic() - clicked > 35:
                    window = play_demo()
                    retried = True
                if time.monotonic() - clicked > 65:
                    screen(window)
                    break
            if "Crash report saved" in text or "Failed to complete lifecycle event" in text:
                break
            time.sleep(2)
        text = log.read_text(errors="replace")
        if not joined or client.poll() is not None:
            raise RuntimeError("Client failed to enter the test world")
        assert "vanillabackport" in text.lower() and "platform" in text.lower()
        if extra:
            assert "terrablender" in text.lower()
        print("PASS", label, "entered the demo world", flush=True)
    finally:
        if client.poll() is None:
            client.terminate()
            try:
                client.wait(timeout=20)
            except subprocess.TimeoutExpired:
                client.kill()
                client.wait()
        text = log.read_text(errors="replace")
        for line in text.splitlines():
            if any(w in line.lower() for w in ("vanillabackport", "platform-neoforge", "terrablender", "joined the game", "logged in with", "error]", "fatal]")):
                print(line[:400])
        print(text[-5000:])
        for file in (home / "crash-reports").glob("*.txt"):
            print(file.read_text(errors="replace")[:4500])
        print("::endgroup::", flush=True)

errors = []
try:
    test([])
except Exception as exc:
    errors.append(exc)
optional = list(Path("optional").glob("TerraBlender-neoforge-*.jar"))
if optional:
    assert len(optional)==1
    assert hashlib.sha256(optional[0].read_bytes()).hexdigest() == "0404455c726e854d87fa8df196b8de73ef71836dd8feb11c40a71f31da878724"
    try:
        test(optional)
    except Exception as exc:
        errors.append(exc)
if errors:
    raise ExceptionGroup("NeoForge runtime test failures", errors)
