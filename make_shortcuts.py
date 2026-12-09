"""Creates text_fixer.ico and "Text Fixer" shortcuts (Desktop + Start Menu).
Run again any time: it overwrites both shortcuts.
"""
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from text_fixer import make_icon  # noqa: E402

ico = HERE / "text_fixer.ico"
make_icon(True, 256).save(ico, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])

exe = Path(sys.executable)
pythonw = exe.with_name("pythonw.exe") if exe.with_name("pythonw.exe").exists() else exe
script = HERE / "text_fixer.py"

appdata = Path(os.environ["APPDATA"])
targets = [
    Path(os.path.expandvars(r"%USERPROFILE%\Desktop")) / "Text Fixer.lnk",
    appdata / r"Microsoft\Windows\Start Menu\Programs" / "Text Fixer.lnk",
    HERE / "Text Fixer.lnk",  # .bat files can't carry their own icon; this sits next to start.bat
]
# The real Desktop may be redirected (OneDrive): ask the shell for it.
desktop = subprocess.run(["powershell", "-NoProfile", "-Command", "[Environment]::GetFolderPath('Desktop')"],
                         capture_output=True, text=True).stdout.strip()
if desktop:
    targets[0] = Path(desktop) / "Text Fixer.lnk"

for lnk in targets:
    ps = (
        "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:LNK);"
        "$s.TargetPath = $env:TGT; $s.Arguments = $env:ARGS; $s.WorkingDirectory = $env:WD;"
        "$s.IconLocation = $env:ICO; $s.Description = 'Fix English text in any text box'; $s.Save()"
    )
    env = dict(os.environ, LNK=str(lnk), TGT=str(pythonw), ARGS=f'"{script}"', WD=str(HERE), ICO=f"{ico},0")
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True, env=env)
    print("created", lnk)
