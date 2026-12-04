"""The "TapkicH-OS Fortnite" boot: one that Fortnite's anti-cheat (Epic EAC for Linux) accepts.

EAC wants a boot loader and kernel signed by a key Epic recognizes, and by no other key. Ours is not one, Omarchy's is.
So this keeps Omarchy's signed systemd-boot and kernel beside our own boot files, with the same system on top:
  - The files live in their own folder on our ESP and start from their own firmware entry: Limine does not verify and
    measure what it loads the way EAC needs. Its menu item (and `tapkich fortnite`) only tells the firmware to start
    that entry once (BootNext), as Windows' item does. The next restart is the normal boot menu again.
  - The packages are unpacked outside pacman's database: Omarchy's kernel and NVIDIA module need exact versions that
    would hold back `pacman -Syu`. Each one is checked against Omarchy's package key (data/omarchy/) first.
  - The modules folder has no `pkgbase` file, so Arch's mkinitcpio hook never makes a preset for this kernel.
"""
from __future__ import annotations

import glob
import hashlib
import http.client
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request

from . import bootloader, bootupdate, detect, restore, secureboot, system
from . import secureboot_setup as sb

REPO = "https://pkgs.omarchy.org/{}/x86_64/"
CHANNELS = ("stable", "rc", "edge")                     # the first one that has everything is used
DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "omarchy")
KEYRING = os.path.join(DATA, "omarchy.gpg")
CA_CERT = secureboot.OMARCHY_CA
KERNEL, LOADER = "linux-omarchy", "systemd-boot-omarchy-signed"
NVIDIA_MODULES = {"nvidia-utils": "linux-omarchy-nvidia-open", "nvidia-580xx-utils": "linux-omarchy-nvidia-580xx"}

LABEL = "TapkicH-OS Fortnite"           # the firmware entry and Limine's menu item, which finds it by this name
MENU_ITEM = [f"/{LABEL}",
             "    comment: Omarchy's kernel: a bit slower, but Fortnite works",
             "    protocol: efi_boot_entry",
             f"    entry: {LABEL}",
             ""]
BOOT = "/boot"
ESP_DIR = bootupdate.FORTNITE_DIR
LOADER_FILE = "systemd-bootx64.efi"
ENTRY = "loader/entries/tapkich-fortnite.conf"
MODULES = "/usr/lib/modules"
STATE = "/var/lib/tapkich-os/fortnite.state"
ESP_MARGIN = 16 * 1024 * 1024

REQUIRED = ("lockdown=integrity", "iommu.passthrough=0", "intel_iommu=on", "module.sig_enforce=1",
            "sysctl.kernel.kexec_load_disabled=1")
REPLACED = {o.split("=")[0] for o in REQUIRED} | {"iommu", "amd_iommu", "lsm", "security", "sysctl/kernel/kexec_load_disabled"}

LOADER_CONF = """# Written by `tapkich fortnite setup`
default tapkich-fortnite.conf
timeout 0
editor no
auto-entries no
auto-firmware no
secure-boot-enroll off
"""

USAGE = """usage: tapkich fortnite [--yes] | setup [--yes] | remove
  (no option)  restart into the Fortnite boot, once
  setup        install it: Omarchy's signed kernel and boot loader, and its key in the firmware
  remove       remove it again"""


class FortniteError(RuntimeError):
    pass


def _run(cmd: list, check: bool = True) -> str:
    p = subprocess.run(cmd, capture_output=True, text=True)
    if check and p.returncode != 0:
        raise FortniteError(f"{' '.join(cmd)} failed: {(p.stderr or p.stdout).strip()[-400:]}")
    return p.stdout


def cmdline(normal: str) -> str:
    """The normal start's kernel options, with the ones EAC checks set the way it wants them."""
    tokens = normal.split()
    sep = tokens.index("--") if "--" in tokens else len(tokens)
    kernel_opts = [o for o in tokens[:sep] if o.split("=")[0] not in REPLACED]
    return " ".join(kernel_opts + list(REQUIRED) + tokens[sep:])


def entry(version: str, options: str) -> str:
    return (f"title {LABEL}\nversion {version}\nlinux /{ESP_DIR}/{version}/vmlinuz\n"
            f"initrd /{ESP_DIR}/{version}/initramfs.img\noptions {options}\n")


# ---------------------------------------------------------------- Omarchy's packages

def parse_desc(text: str) -> dict:
    """One package's `desc` file in a pacman database: {"NAME": [...], "DEPENDS": [...], ...}"""
    out, key = {}, None
    for line in text.splitlines():
        if line.startswith("%") and line.endswith("%") and len(line) > 2:
            key = line[1:-1]
            out[key] = []
        elif line and key is not None:
            out[key].append(line)
        else:
            key = None
    return out


def installed_nvidia() -> tuple:
    """(package, version without the release number) of NVIDIA's driver; ("", "") when it is not installed."""
    for name in NVIDIA_MODULES:
        m = re.match(rf"{name} (\S+)-[^-]+$", _run(["pacman", "-Q", name], check=False).strip())
        if m:
            return name, m.group(1)
    return "", ""


def pick(packages: dict, nvidia: tuple) -> list:
    """The packages to install from one channel ({name: desc}), or [] when it lacks one or its NVIDIA module is for
    another driver version."""
    names = [KERNEL, LOADER] + ([NVIDIA_MODULES[nvidia[0]]] if nvidia[0] else [])
    if any(n not in packages for n in names):
        return []
    chosen = [packages[n] for n in names]
    if nvidia[0]:
        needs = chosen[2].get("DEPENDS", [])
        if "=".join(nvidia) not in needs or f"{KERNEL}={chosen[0]['VERSION'][0]}" not in needs:
            return []
    return chosen


def _download(url: str, path: str) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "tapkich-fortnite"})
    with urllib.request.urlopen(req, timeout=60) as r, open(path, "wb") as f:
        shutil.copyfileobj(r, f, 1 << 20)


def find_packages(nvidia: tuple, tmp: str) -> tuple:
    """(repository URL, packages) of the first channel that fits this machine."""
    for channel in CHANNELS:
        url, folder = REPO.format(channel), os.path.join(tmp, channel)
        os.makedirs(folder)
        _download(url + "omarchy.db", folder + ".db")
        _run(["bsdtar", "-xf", folder + ".db", "-C", folder])
        packages = {}
        for path in glob.glob(folder + "/*/desc"):
            with open(path) as f:
                desc = parse_desc(f.read())
            packages[desc["NAME"][0]] = desc
        if chosen := pick(packages, nvidia):
            return url, chosen
    if nvidia[0]:
        raise FortniteError(f"Omarchy has no signed kernel for your NVIDIA driver ({nvidia[1]}) right now. Its driver is "
                            "usually a few days behind Arch's: try again later.")
    raise FortniteError("Omarchy's repository does not have the signed kernel and boot loader right now.")


def fetch(url: str, desc: dict, tmp: str) -> str:
    name = desc["FILENAME"][0]
    path = os.path.join(tmp, "package")
    _download(url + urllib.parse.quote(name), path)
    _download(url + urllib.parse.quote(name) + ".sig", path + ".sig")
    with open(path, "rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != desc["SHA256SUM"][0]:
            raise FortniteError(f"{name} did not download correctly")
    _run(["gpgv", "--keyring", KEYRING, path + ".sig", path])
    return path


def read_state() -> dict:
    return bootupdate.read_kv(STATE)


def install_packages(log) -> dict:
    """Download and unpack Omarchy's packages unless they are the installed ones. Returns the new state."""
    old = read_state()
    nvidia = installed_nvidia()
    nvidia_val = "=".join(nvidia) if nvidia[0] else ""
    old_kernel = old.get("kernel", "")
    with tempfile.TemporaryDirectory(prefix="tapkich-fortnite-", dir="/var/tmp") as tmp:
        url, packages = find_packages(nvidia, tmp)
        want = " ".join(p["FILENAME"][0] for p in packages)
        if (old.get("packages") == want and old.get("nvidia", "") == nvidia_val and old_kernel
                and all(os.path.isfile(f"{MODULES}/{old_kernel}/{f}") for f in ("vmlinuz", LOADER_FILE))):
            return old
        tree = os.path.join(tmp, "tree")
        os.makedirs(tree)
        for p in packages:
            log(f"  downloading {p['NAME'][0]} {p['VERSION'][0]} from Omarchy ...")
            _run(["bsdtar", "-xf", fetch(url, p, tmp), "-C", tree, "--exclude", "*/pkgbase", "usr/lib"])
        versions = os.listdir(tree + MODULES)
        if len(versions) != 1:
            raise FortniteError(f"unexpected kernel folders in Omarchy's packages: {', '.join(versions)}")
        kernel = versions[0]
        shutil.move(f"{tree}/usr/lib/systemd/boot/efi/{LOADER_FILE}.signed", f"{tree}{MODULES}/{kernel}/{LOADER_FILE}")
        target = f"{MODULES}/{kernel}"
        shutil.rmtree(target + ".new", ignore_errors=True)
        shutil.copytree(tree + target, target + ".new", symlinks=True)
        shutil.rmtree(target, ignore_errors=True)
        os.rename(target + ".new", target)
    _run(["depmod", kernel])
    return {"packages": want, "kernel": kernel, "nvidia": nvidia_val}


# ---------------------------------------------------------------- the boot files

def _put(source: str, rel: str) -> None:
    """Copy a file to the ESP, in place only once it is complete."""
    target = os.path.join(BOOT, rel)
    if shutil.disk_usage(BOOT).free < os.path.getsize(source) + ESP_MARGIN:
        raise FortniteError(f"not enough free space on the boot partition for {os.path.basename(source)}")
    with open(source, "rb") as f:
        bootupdate._replace(target, f.read(), "wb")


def publish(state: dict, log) -> None:
    """Put the boot loader, kernel and a fresh initramfs on the ESP, and the menu entry last."""
    kernel = state["kernel"]
    folder = f"{MODULES}/{kernel}"
    with open(CA_CERT, "rb") as f:
        ca = f.read()
    for name in (LOADER_FILE, "vmlinuz"):
        if bootupdate.signature_status(f"{folder}/{name}", ca) != "ok":
            raise FortniteError(f"{name} does not carry Omarchy's signature")
    normal = bootupdate._first_linux_entry(bootupdate.split_entries(bootupdate.read_source(bootupdate.Machine("/")))[1])
    if not normal.get("cmdline"):
        raise FortniteError(f"no TapkicH-OS entry in /{bootupdate.SOURCE}")
    log("  building its initramfs ...")
    with tempfile.TemporaryDirectory(prefix="tapkich-fortnite-", dir="/var/tmp") as tmp:
        image = os.path.join(tmp, "initramfs.img")
        _run(["mkinitcpio", "-k", kernel, "-g", image, "--nopost"])      # sbctl's post hook would add our signature
        files = [(image, f"{ESP_DIR}/{kernel}/initramfs.img"),
                 (f"{folder}/vmlinuz", f"{ESP_DIR}/{kernel}/vmlinuz"),
                 (f"{folder}/{LOADER_FILE}", f"{ESP_DIR}/{LOADER_FILE}")]
        extra = peak = 0
        for src, rel in files:
            sz = os.path.getsize(src)
            target = os.path.join(BOOT, rel)
            old_sz = os.path.getsize(target) if os.path.isfile(target) else 0
            peak = max(peak, extra + sz)
            extra += sz - old_sz
        free = shutil.disk_usage(BOOT).free
        if free < peak + ESP_MARGIN:
            raise FortniteError(f"not enough free space on the boot partition: {(peak + ESP_MARGIN) // 2**20} MiB needed, "
                                f"{free // 2**20} MiB free")
        kernel_dir = f"{BOOT}/{ESP_DIR}/{kernel}"
        created_dir = not os.path.exists(kernel_dir)
        try:
            for src, rel in files:
                _put(src, rel)
            bootupdate._replace(f"{BOOT}/loader/loader.conf", LOADER_CONF)
            bootupdate._replace(f"{BOOT}/{ENTRY}", entry(kernel, cmdline(normal["cmdline"])))
            bootupdate._replace(STATE, "".join(f"{k}={v}\n" for k, v in state.items()))
        except BaseException:
            if created_dir:
                shutil.rmtree(kernel_dir, ignore_errors=True)
            raise
    for old in glob.glob(f"{BOOT}/{ESP_DIR}/*/"):
        if os.path.basename(old.rstrip("/")) != kernel:
            shutil.rmtree(old, ignore_errors=True)
    for old in glob.glob(f"{MODULES}/*-omarchy*"):
        if os.path.basename(old) not in (kernel, os.uname().release):
            shutil.rmtree(old, ignore_errors=True)


def refresh(log=print) -> None:
    if not os.path.isdir(f"{BOOT}/EFI/limine"):
        raise FortniteError("/boot is not the TapkicH-OS boot partition (is it mounted?)")
    publish(install_packages(log), log)
    ensure_entry()
    bootupdate.update(bootupdate.Machine("/", log=log))


# ---------------------------------------------------------------- the firmware: Omarchy's key and the boot entry

def _db_certs() -> set:
    return set(secureboot.efi_x509_certs(secureboot._efivar("/", "db", secureboot.EFI_SECURITY_DB) or b""))


def enroll(assume_yes: bool, log) -> bool:
    """Omarchy's certificate in the firmware's key database, next to ours and Microsoft's."""
    with open(CA_CERT, "rb") as f:
        ca = f.read()
    if sb.setup(assume_yes=assume_yes, custom_ca=ca, log=log) != 0:
        return False
    before = _db_certs()
    if ca in before:
        return True
    log("\n  Omarchy's key has to be added to the firmware's Secure Boot keys.\n" + sb.BITLOCKER_WARNING)
    if not assume_yes and not sb._ask("Add it now?", default=True):
        return False
    wrote_ca = not os.path.exists(sb.CUSTOM_CA)
    os.makedirs(os.path.dirname(sb.CUSTOM_CA), exist_ok=True)
    with open(sb.CUSTOM_CA, "wb") as f:
        f.write(ca)
    unlocked = sb._unlock_key_variables(log=log)
    try:
        _run(["sbctl", "enroll-keys", "--append", "--partial", "db", "--custom"])
    except FortniteError as e:
        if wrote_ca and os.path.exists(sb.CUSTOM_CA):
            os.remove(sb.CUSTOM_CA)
        log(f"  {e}\n\n{sb.ENROLL_FAILED}")
        return False
    finally:
        sb._lock_key_variables(unlocked, log=log)
    after = _db_certs()
    if before - after:
        raise FortniteError("a certificate disappeared from the firmware's key database. Turn Secure Boot off before "
                            "restarting, then reset the keys in the firmware settings.")
    if ca not in after:
        if wrote_ca and os.path.exists(sb.CUSTOM_CA):
            os.remove(sb.CUSTOM_CA)
        log(f"  Omarchy's key did not appear in the firmware's key database.\n\n{sb.ENROLL_FAILED}")
        return False
    return True


def _boot_entries() -> tuple:
    text = _run(["efibootmgr", "-v"])
    return detect.parse_efibootmgr(text), restore.parse_bootorder(text)


def _esp() -> tuple:
    node = _run(["findmnt", "-nro", "SOURCE", "-t", "vfat", BOOT]).split()[-1]
    return node, _run(["lsblk", "-ndo", "PARTUUID", node]).strip().lower()


def ensure_entry() -> str:
    """The number of our firmware boot entry, made when it is missing (some firmware drops entries when Secure Boot is
    switched). It goes at the end of the boot order: some boards ignore BootNext for an entry that is not in it."""
    node, uuid = _esp()

    def ours(entries):
        return [e.bootnum.upper() for e in entries if e.label == LABEL and e.partuuid == uuid]

    entries, order = _boot_entries()
    if not ours(entries):
        disk, part = system.parse_disk_and_part(node)
        _run(["efibootmgr", "--create-only", "--disk", disk, "--part", str(part), "--label", LABEL,
              "--loader", "\\" + f"{ESP_DIR}/{LOADER_FILE}".replace("/", "\\")])
        entries, order = _boot_entries()
    if not ours(entries):
        raise FortniteError("the firmware did not keep the new boot entry")
    number = ours(entries)[0]
    if number not in order:
        _run(restore.order_command(order, number))
    return number


def with_menu_item(text: str, on: bool) -> str:
    """limine.conf with our menu item before Windows' ones, or without it."""
    head, entries = bootupdate.split_entries(text.rstrip("\n"))
    entries = [e for e in entries if e[0] != LABEL]
    if on:
        if entries and entries[-1][1][-1].strip():
            entries[-1][1].append("")
        at = next((i for i, (title, _) in enumerate(entries) if title.startswith("Windows")), len(entries))
        entries.insert(at, (LABEL, MENU_ITEM))
    return "\n".join(head + [line for _, lines in entries for line in lines]).rstrip("\n") + "\n"


def set_menu_item(on: bool) -> None:
    _, error = bootloader.rewrite(lambda text: with_menu_item(text, on))
    if error:
        raise FortniteError(error)


# ---------------------------------------------------------------- the command

def _has_tpm2() -> bool:
    try:
        with open("/sys/class/tpm/tpm0/tpm_version_major") as f:
            return f.read().strip() == "2"
    except OSError:
        return False


def setup(assume_yes: bool, log=print) -> int:
    log("Fortnite boot setup\n")
    if not _has_tpm2():
        log("  No TPM found: turn on TPM 2.0 (fTPM / PTT) in the firmware settings first.")
        return 1
    if not os.path.isdir(f"{BOOT}/EFI/limine"):
        raise FortniteError("/boot is not the TapkicH-OS boot partition (is it mounted?)")
    with tempfile.TemporaryDirectory(prefix="tapkich-fortnite-", dir="/var/tmp") as tmp:
        find_packages(installed_nvidia(), tmp)
    if not enroll(assume_yes, log):
        return 1
    refresh(log)
    set_menu_item(True)
    log(f"\n  Done. Make sure Secure Boot is on in the firmware settings, then pick \"{LABEL}\" in the boot menu\n"
        "  (or run `tapkich fortnite`) whenever you want to play. Every other start is the normal one.\n"
        "  Epic's launcher: `tapkich install epic-games`")
    return 0


def start(assume_yes: bool, log=print) -> int:
    state = read_state()
    if not state.get("kernel"):
        log("The Fortnite boot is not set up yet: run `tapkich fortnite setup`.")
        return 1
    if os.uname().release == state["kernel"]:
        log("This is the Fortnite boot already. `tapkich secureboot status` shows what the anti-cheat checks.")
        return 0
    if not bootupdate.secure_boot_on():
        log("Secure Boot is off, and Fortnite needs it. Turn it on in the firmware settings "
            "(`systemctl reboot --firmware-setup`).")
        return 1
    with open(CA_CERT, "rb") as f:
        ca = f.read()
    if ca not in _db_certs():
        log("Omarchy's key is not in the firmware's Secure Boot keys: run `tapkich fortnite setup`.")
        return 1
    nvidia = installed_nvidia()
    if (("=".join(nvidia)) if nvidia[0] else "") != state.get("nvidia", ""):
        log("The NVIDIA driver changed since the Fortnite boot was made; updating it ...")
        refresh(log)
    number = ensure_entry()                             # some firmware drops it when Secure Boot is switched
    if not assume_yes and not sb._ask("Restart into the Fortnite boot now?", default=True):
        return 1
    _run(["efibootmgr", "--bootnext", number])
    if subprocess.run(["systemctl", "reboot"]).returncode != 0:
        _run(["efibootmgr", "--delete-bootnext"], check=False)
        return 1
    return 0


def remove(log=print) -> int:
    kernel = read_state().get("kernel")
    running = os.uname().release
    if "-omarchy" in running or (kernel and running == kernel):
        log("This is the Fortnite boot: restart first, then remove it.")
        return 1
    set_menu_item(False)
    _, uuid = _esp()
    for e in _boot_entries()[0]:
        if e.label == LABEL and e.partuuid == uuid:
            _run(restore.remove_command(e))
    for path in [f"{BOOT}/{ESP_DIR}", *glob.glob(f"{MODULES}/*-omarchy*")]:
        shutil.rmtree(path, ignore_errors=True)
    for path in (f"{BOOT}/{ENTRY}", f"{BOOT}/loader/loader.conf", STATE, sb.CUSTOM_CA):
        if os.path.exists(path):
            os.remove(path)
    log("The Fortnite boot is removed. Omarchy's key stays in the firmware until you reset the Secure Boot keys.")
    return 0


def main(args: list) -> int:
    flags = [a for a in args if a == "--yes"]
    command = [a for a in args if a != "--yes"]
    if command not in ([], ["setup"], ["remove"], ["update"]):
        print(USAGE, file=sys.stderr)
        return 2
    try:
        if command == ["setup"]:
            return setup(bool(flags))
        if command == ["remove"]:
            return remove()
        if command == ["update"]:
            if not read_state().get("kernel"):
                print("The Fortnite boot is not set up yet: run `tapkich fortnite setup`.")
                return 1
            refresh()
            return 0
        return start(bool(flags))
    except (FortniteError, bootupdate.BootUpdateError, restore.RestoreError, system.ApplyError,
            http.client.HTTPException, OSError) as e:
        print(f"tapkich fortnite: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Stopped.", file=sys.stderr)
        return 130
