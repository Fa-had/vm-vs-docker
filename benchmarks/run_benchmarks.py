#!/usr/bin/env python3
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time
from datetime import datetime
import urllib.request
import urllib.error

PROJECT = Path(__file__).resolve().parent.parent
VM = "benchmark-vm"
CONTAINER = "benchmark-container"
DISK = PROJECT / "vm/disks/benchmark-vm.qcow2"
KEY = Path.home() / ".ssh/vm_benchmark"
MIB = 1024**2
CONCURRENCY = (10, 50, 100)
REQUESTS = 5000
SETTLE = 20
CPU_SECONDS = 10
ENV = dict(os.environ, LC_ALL="C", LANG="C")
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
OUT = None
EXPECTED = None
WRITER = None
CSVFILE = None
IPS = {}


def cmd(args, timeout=120, log=None):
    args = [str(a) for a in args]
    try:
        p = subprocess.run(
            args,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=timeout,
            env=ENV,
        )
    except subprocess.TimeoutExpired as e:
        if log:
            (OUT / log).write_text(str(e.stdout or ""), encoding="utf-8")
        raise RuntimeError(f"Timed out: {shlex.join(args)}") from e
    if log:
        (OUT / log).write_text(
            "$ " + shlex.join(args) + "\n" + p.stdout, encoding="utf-8"
        )
    if p.returncode:
        raise RuntimeError(
            f"Command failed ({p.returncode}): {shlex.join(args)}\n{p.stdout}"
        )
    return p.stdout.strip()


def virsh(*args, **kw):
    return cmd(["sudo", "-n", "virsh", "-c", "qemu:///system", *args], **kw)


def docker(*args, **kw):
    return cmd(["sudo", "-n", "docker", *args], **kw)


def ssh(ip, command, **kw):
    return cmd(
        [
            "ssh",
            "-i",
            KEY,
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=5",
            "-o",
            "StrictHostKeyChecking=yes",
            f"ubuntu@{ip}",
            command,
        ],
        **kw,
    )


def guest(kind, command, **kw):
    if kind == "KVM":
        return ssh(IPS[kind], command, **kw)
    return docker("exec", CONTAINER, "sh", "-c", command, **kw)


def running(kind):
    if kind == "KVM":
        state = virsh("domstate", VM).splitlines()[0].strip()
        if state in ("running", "in shutdown"):
            return True
        if state == "shut off":
            return False
        raise RuntimeError(f"Unexpected VM state: {state}. Resolve manually.")
    return docker("inspect", "-f", "{{.State.Running}}", CONTAINER) == "true"


def address(kind):
    if kind == "KVM":
        output = virsh("domifaddr", VM, "--source", "lease", timeout=10)
        m = re.search(r"\bipv4\s+(\d+\.\d+\.\d+\.\d+)/", output)
        return m.group(1) if m else None
    result = docker(
        "inspect",
        "-f",
        "{{.NetworkSettings.Networks.bridge.IPAddress}}",
        CONTAINER,
        timeout=10,
    )
    return result if re.fullmatch(r"\d+\.\d+\.\d+\.\d+", result) else None


def http_ready(ip):
    if not ip:
        return False
    try:
        with OPENER.open(f"http://{ip}/", timeout=1) as response:
            return (
                response.status == 200 and response.read(len(EXPECTED) + 1) == EXPECTED
            )
    except (OSError, urllib.error.URLError, ValueError):
        return False


def start(kind, require_stopped=False):
    active = running(kind)
    if require_stopped and active:
        raise RuntimeError(f"{kind} must be stopped before measuring startup.")
    t0 = time.monotonic()
    if not active:
        if kind == "KVM":
            virsh("start", VM, timeout=90)
        else:
            docker("start", CONTAINER, timeout=90)
    deadline = t0 + 180
    # Refresh the address during boot; no reliance on saved IP files.
    while time.monotonic() < deadline:
        ip = address(kind)
        if http_ready(ip):
            IPS[kind] = ip
            return time.monotonic() - t0
        time.sleep(0.2)
    raise RuntimeError(f"{kind} did not serve the expected HTML in 180 seconds.")


def stop(kind):
    if not running(kind):
        return
    if kind == "KVM":
        virsh("shutdown", VM)
        deadline = time.monotonic() + 180
        while running(kind):
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    "VM did not shut down gracefully. No forced shutdown performed."
                )
            time.sleep(1)
    else:
        docker("stop", "--time", "30", CONTAINER, timeout=60)
    if running(kind):
        raise RuntimeError(f"{kind} is still running.")


def check_other_workloads():
    vms = set(virsh("list", "--name").splitlines()) - {VM, ""}
    containers = set(docker("ps", "--format", "{{.Names}}").splitlines()) - {
        CONTAINER,
        "",
    }
    if vms or containers:
        raise RuntimeError(
            f"Other active VMs/containers: {sorted(vms | containers)}. Stop them yourself if safe."
        )


def preflight():
    global EXPECTED
    EXPECTED = (PROJECT / "web/index.html").read_bytes()
    config_hash = hashlib.sha256((PROJECT / "web/nginx.conf").read_bytes()).hexdigest()
    if not DISK.is_file() or not KEY.is_file():
        raise RuntimeError("Missing expected VM disk or SSH private key.")
    check_other_workloads()
    info = virsh("dominfo", VM, log="preflight-vm.txt")
    if not re.search(r"^CPU\(s\):\s+2\s*$", info, re.M) or not re.search(
        r"^Max memory:\s+2097152 KiB\s*$", info, re.M
    ):
        raise RuntimeError("VM must have 2 vCPUs and 2048 MiB maximum RAM.")
    virsh("dumpxml", VM, log="preflight-vm.xml.txt")
    inspect = json.loads(docker("inspect", CONTAINER, log="preflight-container.txt"))[0]
    hc = inspect["HostConfig"]
    if (hc["NanoCpus"], hc["Memory"], hc["MemorySwap"]) != (
        2_000_000_000,
        2 * MIB * 1024,
        2 * MIB * 1024,
    ):
        raise RuntimeError("Docker CPU/memory/swap limits do not match the plan.")
    if inspect.get("Mounts"):
        raise RuntimeError(
            "Unexpected container mounts; disk footprint would omit them."
        )
    versions = {}
    for kind in ("KVM", "Docker"):
        print(f"Checking {kind} ...", flush=True)
        start(kind)
        if kind == "KVM":
            # HTTP can become ready before sshd. Preserve SSH host-key checking.
            deadline = time.monotonic() + 60
            while True:
                try:
                    guest(kind, "true", timeout=10)
                    break
                except RuntimeError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(2)
        versions[kind] = guest(
            kind, "dpkg-query -W nginx sysbench", log=f"preflight-{kind}-versions.txt"
        )
        got = guest(kind, "sha256sum /etc/nginx/nginx.conf").split()[0]
        if got != config_hash:
            raise RuntimeError(f"{kind} Nginx configuration hash mismatch.")
        guest(
            kind,
            "nginx -v; sysbench --version; cat /etc/os-release; uname -r",
            log=f"preflight-{kind}-os.txt",
        )
        print(
            f"  PASS: HTTP content and Nginx configuration, IP {IPS[kind]}", flush=True
        )
    if versions["KVM"] != versions["Docker"]:
        raise RuntimeError(
            f"Package version mismatch:\nVM: {versions['KVM']}\nDocker: {versions['Docker']}"
        )
    if guest("KVM", "nproc").strip() != "2":
        raise RuntimeError("Guest does not see 2 CPUs.")
    for name, args in [
        ("host-cpu", ["lscpu"]),
        ("host-memory", ["free", "-h"]),
        ("host-kernel", ["uname", "-a"]),
        ("host-storage", ["df", "-hT"]),
        ("host-os", ["cat", "/etc/os-release"]),
        ("apachebench-version", ["ab", "-V"]),
    ]:
        cmd(args, log=name + ".txt")
    docker("version", log="docker-version.txt")
    virsh("version", log="libvirt-version.txt")
    (OUT / "methodology.json").write_text(
        json.dumps(
            dict(
                date=datetime.now().astimezone().isoformat(),
                website_sha256=hashlib.sha256(EXPECTED).hexdigest(),
                nginx_config_sha256=config_hash,
                package_versions=versions,
                requests=REQUESTS,
                concurrency=CONCURRENCY,
                cpu_seconds=CPU_SECONDS,
                idle_settle_seconds=SETTLE,
                memory="Host PSS of QEMU process vs sum of container processes; excludes shared infrastructure and kernel allocations",
                disk="QCOW2 allocated bytes vs Docker reported image size + writable layer; different accounting conventions",
                startup="Monotonic time from start CLI invocation to first successful HTTP 200 with identical body; includes IP lookup and polling, no image pulls or provisioning",
                networking="Host to direct private IP on libvirt and Docker bridge networks",
                order="KVM first on odd runs, Docker first on even runs; other environment stopped",
            ),
            indent=2,
        )
        + "\n"
    )
    print(
        "PREFLIGHT PASSED: identical versions, content, configuration and planned limits.",
        flush=True,
    )


def record(run, kind, metric, value, unit, concurrency="", method=""):
    WRITER.writerow(
        dict(
            run=run,
            environment=kind,
            metric=metric,
            concurrency=concurrency,
            value=f"{value:.6f}",
            unit=unit,
            method=method,
        )
    )
    CSVFILE.flush()
    os.fsync(CSVFILE.fileno())
    print(
        f"  {metric}{' @ ' + str(concurrency) if concurrency else ''}: {value:.3f} {unit}",
        flush=True,
    )


def pss(pid):
    raw = cmd(["sudo", "-n", "cat", f"/proc/{pid}/smaps_rollup"])
    m = re.search(r"^Pss:\s+(\d+)\s+kB", raw, re.M)
    if not m:
        raise RuntimeError(f"Cannot read PSS for PID {pid}")
    return int(m.group(1)) / 1024, raw


def memory(run, kind, prefix):
    if kind == "KVM":
        pid = cmd(["sudo", "-n", "cat", f"/run/libvirt/qemu/{VM}.pid"]).strip()
        if not pid.isdigit():
            raise RuntimeError("Unexpected QEMU PID file content.")
        processes = [pid]
        method = "QEMU process PSS"
        virsh("dommemstat", VM, log=prefix + "-guest-memory.txt")
    else:
        raw = docker("top", CONTAINER, "-eo", "pid", log=prefix + "-processes.txt")
        processes = [
            line.strip() for line in raw.splitlines()[1:] if line.strip().isdigit()
        ]
        method = "Sum of container processes PSS"
        docker("stats", "--no-stream", CONTAINER, log=prefix + "-docker-stats.txt")
    if not processes:
        raise RuntimeError("No environment processes found.")
    total, logs = 0.0, []
    for pid in processes:
        value, raw = pss(pid)
        total += value
        logs.append(f"PID {pid}\n{raw}\n")
    (OUT / (prefix + "-pss.txt")).write_text("\n".join(logs))
    record(run, kind, "idle_memory_pss", total, "MiB", method=method)


def disk(run, kind, prefix):
    if kind == "KVM":
        st = DISK.stat()
        value = st.st_blocks * 512
        method = "Allocated QCOW2 file bytes (512-byte stat blocks)"
        (OUT / (prefix + "-disk.txt")).write_text(
            f"allocated_bytes={value}\napparent_bytes={st.st_size}\n"
        )
    else:
        image_id = docker("inspect", "-f", "{{.Image}}", CONTAINER)
        size = int(docker("image", "inspect", "-f", "{{.Size}}", image_id))
        rw = int(docker("inspect", "--size", "-f", "{{.SizeRw}}", CONTAINER))
        value = size + rw
        method = "Docker reported image bytes plus writable layer bytes"
        (OUT / (prefix + "-disk.txt")).write_text(
            f"image_id={image_id}\nimage_reported_bytes={size}\nwritable_layer_bytes={rw}\n"
        )
    record(run, kind, "disk_footprint", value / MIB, "MiB", method=method)


def number(text, pattern):
    m = re.search(pattern, text, re.M)
    if not m:
        raise RuntimeError(f"Missing measurement matching {pattern}. Inspect raw log.")
    return float(m.group(1))


def cpu(run, kind, prefix):
    result = guest(
        kind,
        f"LC_ALL=C sysbench cpu --cpu-max-prime=20000 --threads=2 --time={CPU_SECONDS} --events=0 run",
        timeout=60,
        log=prefix + "-cpu.txt",
    )
    record(
        run,
        kind,
        "cpu_throughput",
        number(result, r"^\s*events per second:\s+([\d.]+)"),
        "events/s",
        method="sysbench CPU, 2 threads, prime 20000, 10 seconds",
    )


def ab_test(kind, n, c, log):
    out = cmd(
        ["ab", "-q", "-n", str(n), "-c", str(c), "-s", "30", f"http://{IPS[kind]}/"],
        timeout=180,
        log=log,
    )
    complete = number(out, r"^Complete requests:\s+(\d+)")
    failed = number(out, r"^Failed requests:\s+(\d+)")
    non2xx = re.search(r"^Non-2xx responses:\s+(\d+)", out, re.M)
    if complete != n or failed != 0 or (non2xx and int(non2xx.group(1)) != 0):
        raise RuntimeError(
            f"Invalid HTTP benchmark: {log}. Check complete, failed and non-2xx requests."
        )
    length = number(out, r"^Document Length:\s+(\d+)")
    if length != len(EXPECTED):
        raise RuntimeError(f"Unexpected response length: {log}")
    return out


def web(run, kind, prefix):
    ab_test(kind, 100, 10, prefix + "-web-warmup.txt")
    for c in CONCURRENCY:
        out = ab_test(kind, REQUESTS, c, prefix + f"-web-c{c}.txt")
        record(
            run,
            kind,
            "web_throughput",
            number(out, r"^Requests per second:\s+([\d.]+)"),
            "requests/s",
            c,
            "ApacheBench, 5000 requests, no keep-alive",
        )
        record(
            run,
            kind,
            "web_mean_latency",
            number(out, r"^Time per request:\s+([\d.]+)\s+\[ms\]\s+\(mean\)\s*$"),
            "ms",
            c,
            "ApacheBench first Time per request (mean)",
        )
        record(
            run,
            kind,
            "web_p95_latency",
            number(out, r"^\s*95%\s+([\d.]+)"),
            "ms",
            c,
            "ApacheBench 95th percentile",
        )
        time.sleep(2)


def main():
    global OUT, WRITER, CSVFILE
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="Preflight only; leaves both environments running",
    )
    parser.add_argument(
        "--runs",
        type=int,
        default=5,
        choices=range(1, 6),
        help="Repetitions (default 5)",
    )
    args = parser.parse_args()
    if os.geteuid() == 0:
        raise RuntimeError("Run as your normal Debian user, not sudo python3.")
    subprocess.run(["sudo", "-v"], check=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    OUT = PROJECT / "results" / (("check-" if args.check else "experiment-") + stamp)
    OUT.mkdir(parents=True, exist_ok=False)
    print(f"Output folder: {OUT}", flush=True)
    preflight()
    if args.check:
        print("Check only: both environments remain running.", flush=True)
        return
    stop("KVM")
    stop("Docker")
    CSVFILE = (OUT / "raw_results.csv").open("w", newline="", encoding="utf-8")
    try:
        WRITER = csv.DictWriter(
            CSVFILE,
            fieldnames=[
                "run",
                "environment",
                "metric",
                "concurrency",
                "value",
                "unit",
                "method",
            ],
        )
        WRITER.writeheader()
        CSVFILE.flush()
        for run in range(1, args.runs + 1):
            order = ("KVM", "Docker") if run % 2 else ("Docker", "KVM")
            for kind in order:
                # Refresh sudo credentials between trials; never run the script itself as root.
                subprocess.run(["sudo", "-v"], check=True)
                check_other_workloads()
                other = "Docker" if kind == "KVM" else "KVM"
                if running(other):
                    raise RuntimeError(
                        f"Other benchmark environment {other} is running."
                    )
                print(f"\n=== Run {run}/{args.runs}: {kind} ===", flush=True)
                prefix = f"run-{run:02d}-{kind}"
                time.sleep(3)
                elapsed = start(kind, require_stopped=True)
                record(
                    run,
                    kind,
                    "startup_time",
                    elapsed,
                    "s",
                    method="Start CLI to validated HTTP 200",
                )
                print(f"  Idle stabilization: {SETTLE} seconds", flush=True)
                time.sleep(SETTLE)
                memory(run, kind, prefix)
                disk(run, kind, prefix)
                cpu(run, kind, prefix)
                web(run, kind, prefix)
                stop(kind)
        (OUT / "COMPLETE.txt").write_text(
            f"Completed {args.runs} repetitions per environment.\n"
        )
        print(f"\nALL TESTS PASSED. CSV and logs: {OUT}", flush=True)
        print("Both benchmark environments are now stopped.", flush=True)
    finally:
        CSVFILE.close()


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt) as exc:
        print(
            f"\nSTOPPED: {exc}\nPartial results (if any): {OUT}\nNo completed data was deleted. Inspect the error; the current environment may still be running.",
            file=sys.stderr,
            flush=True,
        )
        sys.exit(1)
