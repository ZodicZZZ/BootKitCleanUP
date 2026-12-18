
import os
import sys
import ctypes
import subprocess
import winreg
import shutil
import json
from datetime import datetime
from pathlib import Path

# ============================================================
# BOOTGUARD - WINDOWS BOOTKIT INSPECTOR
# ============================================================

VERSION = "1.0"
REPORT_DIR = Path("BootGuard_Reports")

# ANSI COLORS
class C:
    RESET = "\033[0m"
    RED = "\033[91m"
    GREEN = "\033[92m"
    YELLOW = "\033[93m"
    BLUE = "\033[94m"
    CYAN = "\033[96m"
    MAGENTA = "\033[95m"
    WHITE = "\033[97m"
    BOLD = "\033[1m"
    GRAY = "\033[90m"


def enable_colors():
    if os.name == "nt":
        try:
            ctypes.windll.kernel32.SetConsoleMode(
                ctypes.windll.kernel32.GetStdHandle(-11), 7
            )
        except Exception:
            pass


def log(message, color=C.WHITE):
    print(f"{color}{message}{C.RESET}")


def section(title):
    print()
    log("=" * 65, C.BLUE)
    log(f"  {title}", C.BOLD + C.CYAN)
    log("=" * 65, C.BLUE)


def run_command(command, timeout=30):
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout,
            errors="replace",
            shell=False
        )
        return result.stdout.strip(), result.stderr.strip(), result.returncode
    except Exception as e:
        return "", str(e), -1


def is_admin():
    try:
        return ctypes.windll.shell32.IsUserAnAdmin() != 0
    except Exception:
        return False


def powershell(script, timeout=45):
    return run_command([
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy", "RemoteSigned",
        "-Command", script
    ], timeout)


# ============================================================
# FINDINGS / REPORTING
# ============================================================

FINDINGS = []


def finding(category, severity, title, details):
    item = {
        "category": category,
        "severity": severity,
        "title": title,
        "details": details
    }
    FINDINGS.append(item)

    colors = {
        "INFO": C.CYAN,
        "LOW": C.GREEN,
        "MEDIUM": C.YELLOW,
        "HIGH": C.RED,
        "CRITICAL": C.BOLD + C.RED
    }

    color = colors.get(severity, C.WHITE)

    log(f"\n[{severity}] {title}", color)
    log(f"  Category : {category}", C.GRAY)

    for line in str(details).splitlines():
        log(f"  {line}", C.WHITE)


# ============================================================
# 1. SYSTEM INFORMATION
# ============================================================

def scan_system():
    section("SYSTEM INFORMATION")

    log(f"Computer : {os.environ.get('COMPUTERNAME', 'Unknown')}")
    log(f"Windows  : {sys.getwindowsversion()}")
    log(f"Python   : {sys.version.split()[0]}")
    log(f"Admin    : {is_admin()}")

    finding(
        "SYSTEM",
        "INFO",
        "System information collected",
        f"Windows version: {sys.getwindowsversion()}"
    )


# ============================================================
# 2. BOOT CONFIGURATION
# ============================================================

def scan_bcd():
    section("BOOT CONFIGURATION DATABASE")

    output, error, code = run_command(["bcdedit.exe", "/enum", "all"])

    if code != 0:
        finding("BOOT", "MEDIUM", "BCD inspection failed",
                error or output or "Could not access BCD.")
        return

    suspicious = [
        "unknown",
        "\\temp\\",
        "\\users\\public\\",
        "\\appdata\\local\\temp\\"
    ]

    for line in output.splitlines():
        stripped = line.strip()

        if not stripped:
            continue

        if any(x in stripped.lower() for x in suspicious):
            finding(
                "BOOT",
                "HIGH",
                "Unusual BCD entry",
                stripped
            )

    log(output, C.GRAY)

    finding(
        "BOOT",
        "INFO",
        "BCD inspection completed",
        "Review the displayed boot entries for unexpected paths or loaders."
    )


# ============================================================
# 3. SECURE BOOT
# ============================================================

def scan_secure_boot():
    section("SECURE BOOT STATUS")

    output, error, code = powershell(
        "Confirm-SecureBootUEFI"
    )

    if code == 0:
        if output.lower() == "true":
            finding(
                "SECURITY", "LOW",
                "Secure Boot enabled",
                "UEFI Secure Boot reports enabled."
            )
        elif output.lower() == "false":
            finding(
                "SECURITY", "MEDIUM",
                "Secure Boot disabled",
                "Secure Boot is not enabled."
            )
        else:
            finding("SECURITY", "INFO", "Secure Boot result",
                    output)
    else:
        finding(
            "SECURITY",
            "INFO",
            "Secure Boot status unavailable",
            error or output or "System may use legacy BIOS or deny access."
        )


# ============================================================
# 4. EFI SYSTEM PARTITION
# ============================================================

def scan_efi():
    section("EFI SYSTEM PARTITION")

    script = """
    Get-Partition |
    Where-Object { $_.IsSystem -or $_.Type -eq 'System' } |
    Select-Object DiskNumber, PartitionNumber, DriveLetter,
                  Type, Size, IsSystem |
    ConvertTo-Json -Compress
    """

    output, error, code = powershell(script)

    if code != 0 or not output:
        finding(
            "EFI",
            "MEDIUM",
            "EFI partition discovery unavailable",
            error or output or "No system partition returned."
        )
        return

    try:
        partitions = json.loads(output)
        if isinstance(partitions, dict):
            partitions = [partitions]

        for part in partitions:
            details = json.dumps(part, indent=2)

            finding(
                "EFI",
                "INFO",
                "System partition discovered",
                details
            )

            letter = part.get("DriveLetter")

            if letter:
                root = Path(f"{letter}:\\EFI")

                if root.exists():
                    log(f"EFI directory: {root}", C.CYAN)

                    for item in root.iterdir():
                        log(f"  {item}", C.WHITE)

                    finding(
                        "EFI",
                        "INFO",
                        "EFI directory listed",
                        f"Directory: {root}"
                    )
                else:
                    log("EFI directory not accessible.", C.YELLOW)
            else:
                log(
                    "EFI partition has no drive letter. "
                    "Not mounting it automatically.",
                    C.YELLOW
                )

    except Exception as e:
        finding("EFI", "MEDIUM", "EFI parsing error", str(e))


# ============================================================
# 5. BOOT-START DRIVERS
# ============================================================

def scan_drivers():
    section("BOOT-START AND SYSTEM-START DRIVERS")

    script = """
    Get-CimInstance Win32_SystemDriver |
    Where-Object { $_.StartMode -in @('Boot', 'System') } |
    Select-Object Name, DisplayName, State, StartMode,
                  PathName, ServiceType |
    ConvertTo-Json -Compress
    """

    output, error, code = powershell(script)

    if code != 0 or not output:
        finding(
            "DRIVERS", "MEDIUM",
            "Driver enumeration failed",
            error or output
        )
        return

    try:
        drivers = json.loads(output)

        if isinstance(drivers, dict):
            drivers = [drivers]

        log(f"Found {len(drivers)} boot/system-start drivers.", C.CYAN)

        for driver in drivers:
            name = driver.get("Name", "Unknown")
            path = driver.get("PathName") or "Unknown"
            mode = driver.get("StartMode", "Unknown")
            state = driver.get("State", "Unknown")

            suspicious = False
            reasons = []

            lower = path.lower()

            if "\\temp\\" in lower:
                suspicious = True
                reasons.append("Driver path contains Temp")

            if "\\appdata\\" in lower:
                suspicious = True
                reasons.append("Driver path contains AppData")

            if "\\users\\public\\" in lower:
                suspicious = True
                reasons.append("Driver path contains Public profile")

            severity = "MEDIUM" if suspicious else "INFO"

            finding(
                "DRIVERS",
                severity,
                f"Driver: {name}",
                f"Start mode: {mode}\n"
                f"State: {state}\n"
                f"Path: {path}\n"
                f"Observations: {', '.join(reasons) if reasons else 'No basic path heuristic triggered.'}"
            )

    except Exception as e:
        finding("DRIVERS", "MEDIUM", "Driver parsing failed", str(e))


# ============================================================
# 6. REGISTRY PERSISTENCE
# ============================================================

RUN_KEYS = [
    (winreg.HKEY_LOCAL_MACHINE,
     r"SOFTWARE\Microsoft\Windows\CurrentVersion\Run"),

    (winreg.HKEY_LOCAL_MACHINE,
     r"SOFTWARE\Microsoft\Windows\CurrentVersion\RunOnce"),

    (winreg.HKEY_CURRENT_USER,
     r"SOFTWARE\Microsoft\Windows\CurrentVersion\Run"),

    (winreg.HKEY_CURRENT_USER,
     r"SOFTWARE\Microsoft\Windows\CurrentVersion\RunOnce"),

    (winreg.HKEY_LOCAL_MACHINE,
     r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Run")
]


def scan_registry():
    section("REGISTRY PERSISTENCE")

    for hive, key_path in RUN_KEYS:
        log(f"\nInspecting: {key_path}", C.CYAN)

        try:
            with winreg.OpenKey(hive, key_path) as key:
                count = winreg.QueryInfoKey(key)[1]

                for i in range(count):
                    name, value, _ = winreg.EnumValue(key, i)

                    log(f"  {name} = {value}", C.WHITE)

                    lower = str(value).lower()

                    suspicious = any(x in lower for x in [
                        "\\temp\\",
                        "\\appdata\\local\\temp\\",
                        "\\users\\public\\"
                    ])

                    finding(
                        "REGISTRY",
                        "MEDIUM" if suspicious else "INFO",
                        f"Startup entry: {name}",
                        f"Key: {key_path}\nValue: {value}"
                    )

        except FileNotFoundError:
            log("  Key does not exist.", C.GRAY)

        except PermissionError:
            finding("REGISTRY", "MEDIUM",
                    "Registry access denied", key_path)

        except Exception as e:
            log(f"  Error: {e}", C.RED)


# ============================================================
# 7. STARTUP FOLDERS
# ============================================================

def scan_startup():
    section("STARTUP FOLDERS")

    locations = [
        Path(os.environ.get("APPDATA", "")) /
        "Microsoft/Windows/Start Menu/Programs/Startup",

        Path(os.environ.get("PROGRAMDATA", "")) /
        "Microsoft/Windows/Start Menu/Programs/Startup"
    ]

    for folder in locations:
        log(f"\n{folder}", C.CYAN)

        if not folder.exists():
            log("  Not found.", C.GRAY)
            continue

        for item in folder.iterdir():
            finding(
                "STARTUP",
                "INFO",
                f"Startup item: {item.name}",
                f"Path: {item}"
            )


# ============================================================
# 8. DEFENDER STATUS
# ============================================================

def scan_defender():
    section("MICROSOFT DEFENDER STATUS")

    script = """
    Get-MpComputerStatus |
    Select-Object AMServiceEnabled, AntivirusEnabled,
                  RealTimeProtectionEnabled,
                  AntivirusSignatureLastUpdated,
                  AntivirusSignatureVersion |
    ConvertTo-Json -Compress
    """

    output, error, code = powershell(script)

    if code == 0 and output:
        try:
            data = json.loads(output)

            for key, value in data.items():
                log(f"{key}: {value}", C.CYAN)

            if data.get("RealTimeProtectionEnabled") is False:
                finding(
                    "DEFENDER", "HIGH",
                    "Real-time protection disabled",
                    "Microsoft Defender reports real-time protection is disabled."
                )
            else:
                finding(
                    "DEFENDER", "INFO",
                    "Defender status collected",
                    json.dumps(data, indent=2)
                )

        except Exception:
            log(output, C.WHITE)
    else:
        finding(
            "DEFENDER", "MEDIUM",
            "Defender status unavailable",
            error or output
        )


# ============================================================
# REPORT GENERATION
# ============================================================

def save_report():
    section("GENERATING REPORT")

    REPORT_DIR.mkdir(exist_ok=True)

    filename = REPORT_DIR / (
        "BootGuard_" +
        datetime.now().strftime("%Y%m%d_%H%M%S") +
        ".txt"
    )

    counts = {}

    for item in FINDINGS:
        severity = item["severity"]
        counts[severity] = counts.get(severity, 0) + 1

    with open(filename, "w", encoding="utf-8") as f:
        f.write("BOOTGUARD SCAN REPORT\n")
        f.write("=" * 65 + "\n")
        f.write(f"Date: {datetime.now()}\n")
        f.write(f"Version: {VERSION}\n\n")

        f.write("SUMMARY\n")
        f.write(json.dumps(counts, indent=2))
        f.write("\n\nFINDINGS\n")

        for item in FINDINGS:
            f.write("-" * 65 + "\n")
            f.write(f"Category: {item['category']}\n")
            f.write(f"Severity: {item['severity']}\n")
            f.write(f"Title: {item['title']}\n")
            f.write(f"Details:\n{item['details']}\n\n")

    log(f"Report saved: {filename.resolve()}", C.GREEN)


# ============================================================
# DEFENDER OFFLINE CLEANUP
# ============================================================

def defender_offline_scan():
    section("DEFENDER OFFLINE SCAN")

    if not is_admin():
        log("Administrator privileges are required.", C.RED)
        return

    log(
        "This requests Microsoft Defender Offline scanning.",
        C.YELLOW
    )

    log(
        "Windows may restart and scan before normal startup.",
        C.YELLOW
    )

    log(
        "Save your work before continuing.",
        C.YELLOW
    )

    confirm = input(
        "\nType OFFLINE to authorize the restart request: "
    )

    if confirm != "OFFLINE":
        log("Operation cancelled.", C.GRAY)
        return

    output, error, code = powershell(
        "Start-MpWDOScan",
        timeout=60
    )

    if code == 0:
        log("Offline scan request submitted.", C.GREEN)
        log("Follow the Windows restart and scanning process.", C.CYAN)
    else:
        log("Offline scan request failed.", C.RED)
        log(error or output)


# ============================================================
# SCAN ENGINE
# ============================================================

def full_scan():
    global FINDINGS
    FINDINGS = []

    section("BOOTGUARD FULL SYSTEM INSPECTION")

    tasks = [
        ("System information", scan_system),
        ("Boot configuration", scan_bcd),
        ("Secure Boot", scan_secure_boot),
        ("EFI partition", scan_efi),
        ("Boot-start drivers", scan_drivers),
        ("Registry persistence", scan_registry),
        ("Startup folders", scan_startup),
        ("Microsoft Defender", scan_defender)
    ]

    for name, task in tasks:
        log(f"\n[>] Starting {name}...", C.MAGENTA)

        try:
            task()
            log(f"[+] Completed {name}", C.GREEN)
        except Exception as e:
            log(f"[!] Failed {name}: {e}", C.RED)

    section("SCAN SUMMARY")

    counts = {}

    for item in FINDINGS:
        severity = item["severity"]
        counts[severity] = counts.get(severity, 0) + 1

    for severity in ["CRITICAL", "HIGH", "MEDIUM", "LOW", "INFO"]:
        log(f"{severity:12} : {counts.get(severity, 0)}", C.YELLOW)

    log(
        "\nImportant: Findings are heuristic observations, "
        "not confirmed bootkit detections.",
        C.YELLOW
    )

    save_report()


# ============================================================
# USER INTERFACE
# ============================================================

def banner():
    os.system("cls")

    log(r"""
 ____              _   ____                      _
| __ )  ___   ___ | |_|Guard|_   _  __ _ _ __ __| |
|  _ \ / _ \ / _ \| __|_  /| | | |/ _` | '__/ _` |
| |_) | (_) | (_) | |_ / / | |_| | (_| | | | (_| |
|____/ \___/ \___/ \__/___| \__,_|\__,_|_|  \__,_|
    """, C.CYAN + C.BOLD)

    log("          BOOTKIT INSPECTOR & CLEANUP", C.GREEN)
    log(f"                    Version {VERSION}", C.GRAY)
    log("-" * 65, C.BLUE)

    log(f"Administrator: {'YES' if is_admin() else 'NO'}",
        C.GREEN if is_admin() else C.YELLOW)


def menu():
    while True:
        banner()

        print()
        log("[1] Full system inspection", C.GREEN)
        log("[2] Boot configuration inspection", C.CYAN)
        log("[3] EFI partition inspection", C.CYAN)
        log("[4] Boot-start driver inspection", C.CYAN)
        log("[5] Registry persistence inspection", C.CYAN)
        log("[6] Microsoft Defender status", C.CYAN)
        log("[7] Microsoft Defender Offline cleanup", C.YELLOW)
        log("[8] Save current report", C.BLUE)
        log("[0] Exit", C.RED)

        choice = input("\nBootGuard > ").strip()

        if choice == "1":
            full_scan()
        elif choice == "2":
            scan_bcd()
            save_report()
        elif choice == "3":
            scan_efi()
            save_report()
        elif choice == "4":
            scan_drivers()
            save_report()
        elif choice == "5":
            scan_registry()
            save_report()
        elif choice == "6":
            scan_defender()
            save_report()
        elif choice == "7":
            defender_offline_scan()
        elif choice == "8":
            save_report()
        elif choice == "0":
            log("Exiting BootGuard.", C.GREEN)
            break
        else:
            log("Invalid selection.", C.RED)

        input("\nPress ENTER to return to menu...")


if __name__ == "__main__":
    if os.name != "nt":
        print("BootGuard requires Windows.")
        sys.exit(1)

    enable_colors()
    menu()
