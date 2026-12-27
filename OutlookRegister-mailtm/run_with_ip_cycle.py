"""
Pre-run launcher for OutlookRegister.

Loop:
  1. Airplane ON  → wait
  2. Airplane OFF → wait for mobile data
  3. Run main.py
  4. When main.py exits → check accounts.txt count
  5. Stop when accounts.txt reaches ACCOUNT_LIMIT
     otherwise repeat from step 1

If main.py does not finish within ROUND_TIMEOUT_SEC,
the whole process tree is killed and the loop automatically
starts the next round (IP cycle + main.py again).

Stop early with Ctrl+C.
Requires: adb in PATH, phone USB-debugging authorized.
"""
import subprocess
import sys
import time
import os
import signal

# --- timings (seconds) ---
AIRPLANE_ON_SEC = 3
AIRPLANE_OFF_WAIT_SEC = 6

# if main.py does not finish within this time → kill everything and restart loop
ROUND_TIMEOUT_SEC = 6 * 60  # 5 minutes  ← change this if you want longer

# stop when Results/accounts.txt has this many non-empty lines
ACCOUNT_LIMIT = 5550

# paths
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
MAIN_PY = os.path.join(SCRIPT_DIR, "main.py")
if not os.path.isfile(MAIN_PY):
    MAIN_PY = os.path.join(os.getcwd(), "main.py")

# accounts.txt is written by main.py into Results/
RESULTS_DIR = os.path.join(os.path.dirname(MAIN_PY) if os.path.isfile(MAIN_PY) else SCRIPT_DIR, "Results")
ACCOUNTS_FILE = os.path.join(RESULTS_DIR, "accounts.txt")


def count_accounts(path=ACCOUNTS_FILE):
    """Count non-empty lines in accounts.txt."""
    if not os.path.isfile(path):
        return 0
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return sum(1 for line in f if line.strip())
    except Exception:
        return 0


def adb(*args, timeout=15):
    try:
        r = subprocess.run(
            ["adb", *args],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return r.stdout.strip(), r.stderr.strip(), r.returncode
    except FileNotFoundError:
        return "", "adb not found in PATH", 1
    except Exception as e:
        return "", str(e), 1


def is_connected():
    out, err, code = adb("devices")
    if code != 0:
        return False
    return any(line.strip().endswith("\tdevice") for line in out.splitlines()[1:])


def get_status():
    out, _, code = adb("shell", "cmd", "connectivity", "airplane-mode")
    if code == 0:
        low = out.lower()
        if "enabled" in low:
            return "ON"
        if "disabled" in low:
            return "OFF"
    out, _, code = adb("shell", "settings", "get", "global", "airplane_mode_on")
    if code == 0 and out in ("0", "1"):
        return "ON" if out == "1" else "OFF"
    return "UNKNOWN"


def set_airplane_mode(enable: bool) -> bool:
    if not is_connected():
        print("[ADB] Phone not connected. Enable USB Debugging and authorize this PC.")
        return False

    action = "enable" if enable else "disable"
    value = "1" if enable else "0"
    state = "true" if enable else "false"

    # Modern (Android 10+)
    _, _, code = adb("shell", "cmd", "connectivity", "airplane-mode", action)
    if code == 0:
        time.sleep(0.5)
        return True

    # Classic fallback
    adb("shell", "settings", "put", "global", "airplane_mode_on", value)
    adb(
        "shell", "am", "broadcast",
        "-a", "android.intent.action.AIRPLANE_MODE",
        "--ez", "state", state,
    )
    time.sleep(0.5)
    return True


def cycle_ip():
    """Airplane ON → wait → OFF → wait for data."""
    print(f"\n[IP] Airplane ON for {AIRPLANE_ON_SEC}s ...")
    if not set_airplane_mode(True):
        return False
    time.sleep(AIRPLANE_ON_SEC)

    print(f"[IP] Airplane OFF, waiting {AIRPLANE_OFF_WAIT_SEC}s for network ...")
    if not set_airplane_mode(False):
        return False
    time.sleep(AIRPLANE_OFF_WAIT_SEC)

    status = get_status()
    print(f"[IP] Airplane status now: {status}")
    return status != "ON"


def kill_process_tree(pid: int):
    """Force-kill the process and all its children (works on Windows + Linux)."""
    if sys.platform == "win32":
        # /F = force, /T = kill process tree
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            capture_output=True,
            timeout=10,
        )
    else:
        try:
            os.killpg(os.getpgid(pid), signal.SIGKILL)
        except Exception:
            try:
                os.kill(pid, signal.SIGKILL)
            except Exception:
                pass


def run_main():
    if not os.path.isfile(MAIN_PY):
        print(f"[ERR] main.py not found at: {MAIN_PY}")
        return 1

    print(f"[RUN] Starting: {MAIN_PY}  (timeout={ROUND_TIMEOUT_SEC}s)")

    # Use Popen so we can kill the whole tree on timeout
    kwargs = {
        "cwd": os.path.dirname(MAIN_PY) or ".",
    }
    if sys.platform != "win32":
        # create new process group on Linux/mac so we can kill the group
        kwargs["preexec_fn"] = os.setsid

    proc = subprocess.Popen([sys.executable, MAIN_PY], **kwargs)

    try:
        returncode = proc.wait(timeout=ROUND_TIMEOUT_SEC)
        print(f"[RUN] main.py exited with code {returncode}")
        return returncode
    except subprocess.TimeoutExpired:
        print(f"[RUN] main.py timed out after {ROUND_TIMEOUT_SEC}s — killing process tree and restarting loop")
        kill_process_tree(proc.pid)
        # give it a moment to die
        try:
            proc.wait(timeout=5)
        except Exception:
            pass
        return -1


def main():
    print("=" * 50)
    print(" OutlookRegister + Airplane IP cycle")
    print(f" ON={AIRPLANE_ON_SEC}s  OFF wait={AIRPLANE_OFF_WAIT_SEC}s  then main.py")
    print(f" Round timeout: {ROUND_TIMEOUT_SEC}s (auto-kill + restart if stuck)")
    print(f" Stop when accounts.txt >= {ACCOUNT_LIMIT}")
    print(f" Accounts file: {ACCOUNTS_FILE}")
    print(" Ctrl+C to stop early")
    print("=" * 50)

    if not is_connected():
        print("[ADB] No device. Plug phone, enable USB debugging, allow this PC.")
        sys.exit(1)

    n = count_accounts()
    print(f"[ADB] Connected. Airplane: {get_status()} | accounts: {n}/{ACCOUNT_LIMIT}")

    if n >= ACCOUNT_LIMIT:
        print(f"[DONE] Already at limit ({n} >= {ACCOUNT_LIMIT}). Nothing to do.")
        sys.exit(0)

    round_n = 0
    try:
        while True:
            n = count_accounts()
            if n >= ACCOUNT_LIMIT:
                print(f"\n[DONE] Reached account limit: {n}/{ACCOUNT_LIMIT}")
                break

            round_n += 1
            print(f"\n{'=' * 50}")
            print(f" ROUND {round_n}  |  accounts so far: {n}/{ACCOUNT_LIMIT}")
            print("=" * 50)

            ok = cycle_ip()
            if not ok:
                print("[IP] Cycle failed (phone disconnected or airplane stuck ON). Retry in 10s...")
                time.sleep(10)
                continue

            run_main()

            n = count_accounts()
            print(f"[LOOP] accounts now: {n}/{ACCOUNT_LIMIT}")
            if n >= ACCOUNT_LIMIT:
                print(f"[DONE] Reached account limit: {n}/{ACCOUNT_LIMIT}")
                break

            print("[LOOP] Next IP cycle in 3s...")
            time.sleep(3)

    except KeyboardInterrupt:
        print("\n[STOP] Ctrl+C — loop stopped.")
        try:
            if is_connected() and get_status() == "ON":
                print("[IP] Turning airplane OFF before exit...")
                set_airplane_mode(False)
        except Exception:
            pass
        n = count_accounts()
        print(f"[STOP] Final accounts: {n}/{ACCOUNT_LIMIT}")
        sys.exit(0)

    # leave airplane off
    try:
        if is_connected() and get_status() == "ON":
            set_airplane_mode(False)
    except Exception:
        pass
    print(f"[FINISH] Stopped at {count_accounts()}/{ACCOUNT_LIMIT} accounts.")


if __name__ == "__main__":
    main()
