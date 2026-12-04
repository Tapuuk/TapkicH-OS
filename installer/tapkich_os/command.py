"""`tapkich`: the one command for tweaking a TapkicH-OS system (like Omarchy's `omarchy`).

New areas are added as subcommands here. Run `tapkich help`.
"""
from __future__ import annotations

import os
import subprocess
import sys
import textwrap

from . import appinstall, caelestia, defaults

HELP_WIDTH = 78
HELP_COLUMN = 32                                      # where the descriptions start

HELP_COMMANDS = [
    ("tapkich update [--yes]", "Update everything: TapkicH-OS, system packages (pacman), AUR packages (paru), "
                               "Caelestia's dotfiles, Flatpak"),
    ("tapkich doctor", "Check the graphics driver, Vulkan, Gaming Mode, Secure Boot, Flathub and disk space"),
    ("tapkich gamemode", "Switch to Gaming Mode: Steam's console-style session, like SteamOS (also the gamepad "
                         "button in Caelestia's power menu). Steam's \"Switch to Desktop\" comes back."),
    ("tapkich keys", "Your keyboard shortcuts, read from your current config"),
    ("tapkich install [<app>]", "Install an optional app (the list is below); without a name it prints the list"),
    ("tapkich default [<app>]", "Make an app your default browser, terminal or file manager (the list is below): "
                                "in Caelestia's settings, its keys and for links from other apps"),
    ("tapkich secureboot status", "Secure Boot, and what anti-cheat (Epic EAC for Linux) needs: TPM, kernel settings"),
    ("tapkich secureboot setup", "Turn Secure Boot on with our own keys, keeping Microsoft's (Windows keeps starting)"),
    ("tapkich secureboot refresh", "The same as tapkich-boot-update (kept for older scripts)"),
    ("tapkich secureboot check", "The same as tapkich-secureboot-check"),
    ("tapkich fortnite", "Restart into \"TapkicH-OS Fortnite\", the boot that Fortnite's anti-cheat accepts (also in the "
                         "boot menu). The next restart is the normal one again"),
    ("tapkich fortnite setup", "Add that boot: Omarchy's signed kernel in the boot menu, and its key in the firmware. `remove` "
                               "removes it"),
    ("tapkich-boot-update", "Recompute the boot menu's file hashes, enroll its config into Limine and sign the boot "
                            "files (updates do it for you). --check only reports, --force redoes everything. The "
                            "menu itself is /etc/tapkich-os/limine.conf, the settings /etc/tapkich-os/boot.conf"),
    ("tapkich-secureboot-check", "Before turning Secure Boot on: is every boot file signed and in step? (read-only)"),
    ("tapkich restore windows", "Put Windows back in the firmware's boot list and in TapkicH-OS's boot menu. "
     "Options: --check (only look), --yes (no questions), --remove-stale (drop entries whose partition is gone), "
     "--disk /dev/xxx --part N (with more than one Windows)"),
    ("tapkich bootloader timeout", "Show the boot menu countdown; add 0 to 60 (seconds) to set it, or `no` to wait "
                                   "for you"),
    ("tapkich help", "This help (also: tapkich --help, tapkich -h, or just tapkich)"),
]


def _help_head(width: int = HELP_WIDTH) -> str:
    lines = ["tapkich: tweak your TapkicH-OS system", ""]
    column = HELP_COLUMN if width - HELP_COLUMN >= 30 else 6   # a narrow terminal: descriptions under the commands
    for cmd, desc in HELP_COMMANDS:
        wrapped = textwrap.wrap(desc, width - column, break_on_hyphens=False)
        head = f"  {cmd}"
        if len(head) + 2 > column:                    # a long command: the description starts on the next line
            lines.append(head)
            head = ""
        lines.append(f"{head:<{column}}{wrapped[0]}")
        lines += [" " * column + w for w in wrapped[1:]]
    return "\n".join(lines) + "\n\nOptional apps:\n"


HELP_TAIL = """
The desktop is Caelestia shell: its settings, wallpapers and colours are in
its own menus and the `caelestia` command.
"""


def help_text(width: int = HELP_WIDTH) -> str:
    tail = "\n" + "\n".join(textwrap.fill(p, width, break_on_hyphens=False) for p in HELP_TAIL.strip().split("\n\n")) + "\n"
    return (_help_head(width) + appinstall.help_lines(width) + "\n\nDefault apps (tapkich default <name>):\n"
            + defaults.help_lines(width) + "\n" + tail)


HELP = help_text()


def _width() -> int:
    """The help's width: 78 columns, or less in a narrower terminal (wider lines would wrap and run into the next)."""
    import shutil
    return max(30, min(HELP_WIDTH, shutil.get_terminal_size((HELP_WIDTH + 2, 24)).columns - 1))


def _notify(text: str) -> None:
    print(f"tapkich gamemode: {text}", file=sys.stderr)          # on a TTY or over SSH notify-send shows nothing
    subprocess.run(["notify-send", "-a", "TapkicH-OS", "Gaming Mode", text], check=False)


def gamemode() -> int:
    """Switch to the Gaming Mode session (gaming.py): the next automatic login becomes Gaming Mode, then this desktop
    session ends. Open windows close as with logging out."""
    import shutil
    from . import gaming
    if not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):         # a TTY or SSH: the switch would end that session
        print("Gaming Mode starts from the desktop session (the power-menu button or this command there).",
              file=sys.stderr)
        return 1
    if not shutil.which("steam"):
        _notify("Steam is not installed.")
        return 1
    if not (os.path.isfile(f"{gaming.SESSIONS_DIR}/{gaming.GAMING_SESSION}") and shutil.which("gamescope-session-plus")):
        _notify("The Gaming Mode session is not installed.")
        return 1
    if subprocess.run(["sudo", "-n", gaming.SWITCH, "gaming"]).returncode != 0:
        _notify("Could not switch to Gaming Mode (session switch refused).")
        return 1
    for cmd in gaming.enter_commands(True, os.environ.get("XDG_SESSION_ID")):
        subprocess.run(cmd, check=False)
    return 0


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("help", "-h", "--help"):
        print(help_text(_width()))
        return 0
    cmd = args[0]
    if (cmd in ("keys", "doctor", "gamemode") and len(args) > 1) or (cmd == "secureboot" and args[1:2] == ["status"]
                                                                      and len(args) > 2):
        print(f"tapkich {' '.join(args[:2]) if cmd == 'secureboot' else cmd}: takes no options (see `tapkich help`)",
              file=sys.stderr)
        return 2
    if cmd == "install":
        return appinstall.install(args[1:])
    if cmd == "default":
        return defaults.default(args[1:])
    if cmd == "gamemode":
        return gamemode()
    if cmd == "keys":
        print(caelestia.key_list())
        return 0
    if cmd == "update":
        from . import update
        return update.main(args[1:])
    if cmd == "doctor":
        from . import doctor
        return doctor.main()
    if cmd == "secureboot_setup" or (cmd == "secureboot" and args[1:2] in (["setup"], ["refresh"])):
        sub = ["setup", *args[1:]] if cmd == "secureboot_setup" else args[1:]
        if os.geteuid() != 0:                         # the keys and the boot partition belong to root
            here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            os.execvp("sudo", ["sudo", "env", f"PYTHONPATH={here}", "PYTHONDONTWRITEBYTECODE=1", sys.executable, "-P", "-m", "tapkich_os.command",
                               "secureboot", *sub])
        from . import secureboot_setup
        return secureboot_setup.main(sub)
    if cmd == "secureboot" and args[1:2] == ["check"]:
        if len(args) > 2:
            print("tapkich secureboot check: takes no options (see `tapkich help`)", file=sys.stderr)
            return 2
        if os.geteuid() != 0:                         # the boot partition and the keys are root-only
            here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            os.execvp("sudo", ["sudo", "env", f"PYTHONPATH={here}", "PYTHONDONTWRITEBYTECODE=1", sys.executable, "-P", "-m", "tapkich_os.command",
                               *args])
        from . import bootupdate
        return bootupdate.main(["--secure-boot-check"])
    if cmd == "fortnite":
        if os.geteuid() != 0:                         # the boot partition and the firmware's boot list need root
            here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            os.execvp("sudo", ["sudo", "env", f"PYTHONPATH={here}", "PYTHONDONTWRITEBYTECODE=1", sys.executable, "-P", "-m", "tapkich_os.command",
                               *args])
        from . import fortnite
        return fortnite.main(args[1:])
    if cmd == "restore":
        if args[1:2] != ["windows"]:
            print("usage: tapkich restore windows [--check] [--yes] [--remove-stale] [--disk /dev/xxx --part N]\n"
                  "  windows   put Windows back in the firmware's boot list and in TapkicH-OS's boot menu")
            return 2
        if os.geteuid() != 0:                         # reading the disks and writing the boot list need root
            here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            os.execvp("sudo", ["sudo", "env", f"PYTHONPATH={here}", "PYTHONDONTWRITEBYTECODE=1", sys.executable, "-P", "-m", "tapkich_os.command",
                               *args])
        from . import restore
        return restore.main(args[2:])
    if cmd == "bootloader":
        from . import bootloader
        if args[1:2] != ["timeout"]:
            return bootloader.main(args[1:])          # prints the usage
        if os.geteuid() != 0:                         # the boot partition is root-only, and so is the refresh
            here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            os.execvp("sudo", ["sudo", "env", f"PYTHONPATH={here}", "PYTHONDONTWRITEBYTECODE=1", sys.executable, "-P", "-m", "tapkich_os.command",
                               *args])
        return bootloader.main(args[1:])
    if cmd == "secureboot" and args[1:2] in (["status"], []):
        from .secureboot import evaluate, read_state, render
        print(render(evaluate(read_state("/"))))
        return 0
    print(f"tapkich: unknown command {' '.join(args)!r}\n")
    print(help_text(_width()))
    return 2


if __name__ == "__main__":
    sys.exit(main())
