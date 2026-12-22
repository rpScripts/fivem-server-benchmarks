#!/usr/bin/env python3
"""Measures the official txAdmin recipes on an isolated FXServer test bed (Linux host, root).

  fxtest-recipes run <basic|esx|qbox> <n>   one fresh install: recipe, first boot, 10 idle minutes; writes RESULTS/<recipe>-<n>/
  fxtest-recipes all                        three runs of each recipe, Qbox runs an hour apart (GitHub API limit)
  fxtest-recipes stop                       after a crash: removes its containers and the temporary GitHub gate

Start it as a unit, so an ssh drop does not end it: systemd-run --unit fxtest-recipes /srv/fxtest/bin/fxtest-recipes all

Drives txAdmin's own setup API, so the recipe engine, the database step and the first start are txAdmin's. It uses the
test bed's containers' names and addresses: it holds /srv/fxtest/lock, so no pack runs beside it, and refuses while one does.
Only recipes from RECIPES run: the temporary gate reaches GitHub (egress/nginx-recipes.conf).
"""
import fcntl, hashlib, http.cookiejar, ipaddress, json, os, re, secrets, shutil, signal, subprocess, sys, time, urllib.request

BASE = "/srv/fxtest"
WORK, RESULTS = f"{BASE}/work/recipes", f"{BASE}/work/recipes-results"
ARTIFACT = "38435"  # Cfx.re's recommended build on 2026-12-22; packs keep their own (fxtest-pack)
FX_DIR = f"{BASE}/fx-{ARTIFACT}"
FX_IP, DB_IP, GATE_IP = "172.31.250.20", "172.31.250.10", "172.31.250.3"
NAMES = ["fxtest-fx", "fxtest-db", "fxtest-gate-recipes"]
RECIPES = {
    "basic": "https://raw.githubusercontent.com/citizenfx/txAdmin-recipes/refs/heads/main/default-fivem/recipe.yaml",
    "esx": "https://raw.githubusercontent.com/esx-framework/ESX-recipes/legacy/recipe.yaml",
    "qbox": "https://raw.githubusercontent.com/Qbox-project/txAdminRecipe/refs/heads/main/qbox.yaml",
}
USER = "bench"
IDLE = 600
SAFE = ["--runtime", "runsc", "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--read-only", "--log-driver", "local"]


def docker(*a, check=True, env=None, stdin=None):
    r = subprocess.run(["docker", *a], capture_output=True, text=True, input=stdin, env={**os.environ, **(env or {})})
    if check and r.returncode:
        raise RuntimeError(f"docker {a[0]}: {r.stderr.strip()[:500]}")
    return r.stdout


def stop():
    for n in NAMES:
        docker("rm", "-f", n, check=False)


def redact(s, known):
    """The results are published: no secret, no address, nothing that names the licence's owner."""
    for x in known:
        s = s.replace(x, "[secret]")
    s = re.sub(r"[\w-]+\.users\.cfx\.re", "[owner].users.cfx.re", s)
    s = re.sub(r"(cfx\.re/join/)\w+", r"\1[code]", s)
    s = re.sub(r"\bcfxk_\w+", "[secret]", s)

    def ip(m):
        try:
            return m[0] if ipaddress.ip_address(m[0]).is_private else "[ip]"
        except ValueError:
            return m[0]
    return re.sub(r"(?<![\d.])\d{1,3}(?:\.\d{1,3}){3}(?![\d.])", ip, s)


def ansi(s):
    return re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", s)


def console():
    r = subprocess.run(["docker", "logs", "-t", "fxtest-fx"], capture_output=True)
    return ansi((r.stdout + r.stderr).decode(errors="replace"))


def stamp(line):
    m = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)\.(\d+)Z", line)
    return time.mktime(time.strptime(m[1] + " UTC", "%Y-%m-%dT%H:%M:%S %Z")) - time.timezone + float("0." + m[2]) if m else None


class Tx:
    """txAdmin's web API: password login, then the session cookie and CSRF token."""

    def __init__(self):
        self.base = f"http://{FX_IP}:40120"
        self.op = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.csrf = ""

    def call(self, path, body=None, timeout=60):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data, {"Content-Type": "application/json", "x-txadmin-csrftoken": self.csrf})
        with self.op.open(req, timeout=timeout) as r:
            return json.loads(r.read())

    def post(self, path, body, timeout=60):
        r = self.call(path, body, timeout)
        if not r.get("success"):
            raise RuntimeError(f"{path}: {str(r)[:400]}")
        return r


def cgroup(name):
    cid = docker("inspect", "-f", "{{.Id}}", name).strip()
    d = f"/sys/fs/cgroup/system.slice/docker-{cid}.scope"
    cpu = int(re.search(r"usage_usec (\d+)", open(f"{d}/cpu.stat").read())[1])
    stat = dict(l.split() for l in open(f"{d}/memory.stat"))
    # Like `docker stats`: without the file cache the kernel can drop at any time.
    return cpu, int(open(f"{d}/memory.current").read()) - int(stat["inactive_file"]), int(open(f"{d}/memory.peak").read())


def processes(name):
    """Resident memory per process as the guest sees it: [{pid, ppid, rss_kb, cmd}]."""
    sh = 'for p in /proc/[0-9]*; do [ -r $p/status ] || continue; echo "${p#/proc/}|$(awk \'/^PPid/{a=$2} /^VmRSS/{b=$2} END{print a"|"b}\' $p/status)|$(tr "\\0" " " < $p/cmdline | cut -c1-90)"; done'
    rows = [l.split("|", 3) for l in docker("exec", name, "sh", "-c", sh).splitlines() if l.count("|") == 3]
    return [{"pid": int(a), "ppid": int(b or 0), "rss_kb": int(c), "cmd": d} for a, b, c, d in rows if c]


def tree_mb(path):
    return round(int(subprocess.run(["du", "-s", "--block-size=1K", path], capture_output=True, text=True).stdout.split()[0]) / 1024, 1)


def sql(q, pw):
    return docker("exec", "-i", "-e", "MYSQL_PWD", "fxtest-db", "mariadb", "-uroot", "-N", env={"MYSQL_PWD": pw}, stdin=q).strip()


def github_quota():
    with urllib.request.urlopen("https://api.github.com/rate_limit", timeout=20) as r:
        c = json.load(r)["resources"]["core"]
    return c["remaining"], c["reset"]


def started(since):
    out = {}
    for l in console().splitlines():
        m = re.search(r"Started resource (\S+)", l)
        if m and (stamp(l) or 0) >= since - 1:
            out.setdefault(m[1], stamp(l))
    return out


def run(recipe, n):
    if not os.path.ismount(f"{BASE}/work"):
        sys.exit("the work image is not mounted")
    if any(x in docker("ps", "-a", "--format", "{{.Names}}").split() for x in NAMES[:2]):
        sys.exit("the test bed is in use (fxtest-fx or fxtest-db exists)")
    out, d = f"{RESULTS}/{recipe}-{n}", f"{WORK}/{recipe}-{n}"
    if os.path.exists(f"{out}/result.json"):
        sys.exit(f"{out} exists")
    shutil.rmtree(out, ignore_errors=True)
    shutil.rmtree(d, ignore_errors=True)
    for p, uid in ((f"{d}/tx", 65534), (f"{d}/db", 999), (out, 0)):
        os.makedirs(p)
        os.chown(p, uid, uid)
    url = RECIPES[recipe]
    text = urllib.request.urlopen(url, timeout=30).read().decode()
    root_pw, db_pw, tx_pw = (secrets.token_hex(16) for _ in range(3))
    key = re.search(r'^SV_LICENSEKEY="?([^"\n]+)', open(f"{BASE}/secrets/license.env").read(), re.M)[1]
    hashed = subprocess.run(["perl", "-e", 'my $p = <STDIN>; print crypt($p, q($2a$10$) . $ARGV[0])', secrets.token_hex(11)], input=tx_pw, capture_output=True, text=True).stdout
    if not hashed.startswith("$2a$"):
        sys.exit("this host's crypt() has no bcrypt")
    known, quota = (key, db_pw, tx_pw, root_pw, hashed), github_quota()
    try:
        docker("run", "-d", "--name", "fxtest-gate-recipes", *SAFE, "--network", f"name=fxtest-int,ip={GATE_IP}", "--network", "fxtest-out",
               "-e", f"GATE_IP={GATE_IP}", "--sysctl", "net.ipv4.ip_unprivileged_port_start=0", "--tmpfs", "/tmp:rw,size=32m",
               "--memory", "256m", "--cpus", "0.5", "--pids-limit", "64", "-v", f"{BASE}/egress/nginx-recipes.conf:/etc/fxtest/nginx.conf:ro", "fxtest-egress:1")
        docker("run", "-d", "--name", "fxtest-db", *SAFE, "--network", f"name=fxtest-int,ip={DB_IP}", "--user", "999:999", "--tmpfs", "/tmp:rw,size=512m",
               "--tmpfs", "/run/mysqld:rw,size=8m,uid=999,gid=999", "--memory", "1536m", "--cpus", "1", "--pids-limit", "256",
               "-e", "MARIADB_ROOT_PASSWORD", "-v", f"{d}/db:/var/lib/mysql", "mariadb:10.11", "--skip-name-resolve", env={"MARIADB_ROOT_PASSWORD": root_pw})
        for _ in range(60):
            try:
                sql("select 1", root_pw)
                break
            except RuntimeError:
                time.sleep(2)
        time.sleep(5)  # the image restarts the server once after its first init
        sql(f"CREATE USER 'fivem'@'%' IDENTIFIED BY '{db_pw}'; GRANT ALL PRIVILEGES ON `bench`.* TO 'fivem'@'%'", root_pw)
        db_before = tree_mb(f"{d}/db")

        with open(f"{d}/resolv.conf", "w") as fh:
            fh.write(f"nameserver {GATE_IP}\n")
        env = {"TXHOST_DATA_PATH": "/srv/txData", "TXHOST_DEFAULT_ACCOUNT": f"{USER}::{hashed}", "HOME": "/tmp"}
        docker("run", "-d", "-i", "--name", "fxtest-fx", *SAFE, "--network", f"name=fxtest-int,ip={FX_IP}", "-v", f"{d}/resolv.conf:/etc/resolv.conf:ro",
               "--user", "65534:65534", "--tmpfs", "/tmp:rw,nosuid,size=512m,mode=1777", "--pids-limit", "2048", "--memory", "6g", "--memory-swap", "6g",
               "--cpus", "2.5", "--log-opt", "max-size=200m", *[x for k in env for x in ("-e", k)], "-v", f"{FX_DIR}:/opt/fx:ro",
               "-v", f"{d}/tx:/srv/txData:rw", "-w", "/srv/txData", "--entrypoint", "/opt/fx/run.sh", "debian:bookworm-slim", env=env)
        tx, t0 = Tx(), time.time()
        while True:
            try:
                r = tx.call("/auth/password", {"username": USER, "password": tx_pw}, 5)
                break
            except OSError:
                if time.time() - t0 > 180:
                    raise
                time.sleep(1)
        if "csrfToken" not in r:
            raise RuntimeError(f"login: {str(r)[:300]}")
        tx.csrf = r["csrfToken"]
        txadmin_up = round(time.time() - t0, 1)

        dest = "/srv/txData/server"
        tx.post("/setup/save", {"type": "popular", "name": "Recipe benchmark", "isTrustedSource": "true", "recipeURL": url, "targetPath": dest, "deploymentID": f"bench_{recipe}"})
        tx.post("/deployer/recipe/confirmRecipe", {"recipe": text})
        v = {"svLicense": key}
        if "connect_database" in text:
            v |= {"dbDelete": "false", "dbHost": DB_IP, "dbPort": "3306", "dbUsername": "fivem", "dbPassword": db_pw, "dbName": "bench"}
        began = time.time()
        tx.post("/deployer/recipe/setVariables", v)
        while True:
            time.sleep(1)
            s = tx.call("/deployer/status")
            if s.get("status") != "running" or time.time() - began > 3600:
                break
        recipe_s = round(time.time() - began, 1)
        log = s.get("log", "")
        with open(f"{out}/deployer.log", "w") as fh:
            fh.write(redact(ansi(log if isinstance(log, str) else "\n".join(map(str, log))), known))
        res = {"recipe": recipe, "run": n, "artifact": ARTIFACT, "date": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(began)), "recipe_url": url,
               "recipe_sha256": hashlib.sha256(text.encode()).hexdigest(), "status": s.get("status"), "txadmin_up_s": txadmin_up, "recipe_s": recipe_s,
               "github_quota_before": quota[0], "github_quota_after": github_quota()[0]}
        if s.get("status") == "done":
            srv = f"{d}/tx/server"
            if os.path.realpath(f"{srv}/server.cfg") != f"{srv}/server.cfg":  # container-written, read as root
                raise RuntimeError("server.cfg is a link")
            cfg = open(f"{srv}/server.cfg").read()
            # The only change to the recipe's config: do not list the test server publicly.
            boot = time.time()
            tx.post("/deployer/recipe/commit", {"serverCFG": cfg + '\nsv_master1 ""\n'}, 120)
            last_new, names = time.time(), {}
            while time.time() - boot < 1200:
                time.sleep(5)
                now = started(boot)
                if len(now) > len(names):
                    names, last_new = now, time.time()
                if names and time.time() - last_new > 60:
                    break
            ready = max(names.values()) if names else None
            if not ready:
                res["status"] = "installed, no resource started"
            if ready:
                time.sleep(max(0, ready + IDLE - time.time()))
                a = {c: cgroup(c) for c in NAMES[:2]}
                ta = time.time()
                time.sleep(60)
                b, dt = {c: cgroup(c) for c in NAMES[:2]}, time.time() - ta
                for c, k in (("fxtest-fx", "fx"), ("fxtest-db", "db")):
                    res |= {f"{k}_cpu_pct_of_core": round((b[c][0] - a[c][0]) / dt / 1e4, 1), f"{k}_container_mb": round(b[c][1] / 2**20), f"{k}_container_peak_mb": round(b[c][2] / 2**20)}
                    p = processes(c)
                    res |= {f"{k}_rss_mb": round(sum(x["rss_kb"] for x in p) / 1024), f"{k}_processes": p}
                names = started(boot)  # again after the idle time: a late resource moves the end of the boot
                res |= {"resources_started": len(names), "boot_s": round(max(names.values()) - boot, 1)}
            res |= {"server_folder_mb": tree_mb(srv), "db_growth_mb": round(tree_mb(f"{d}/db") - db_before, 1),
                    "db_tables": int(sql("select count(*) from information_schema.tables where table_schema='bench'", root_pw)),
                    "started": sorted(names)}
        lines = redact(console(), known)
        res["console_errors"] = sorted({re.sub(r"^\S+Z\s+", "", l).strip()[:240] for l in lines.splitlines() if re.search(r"Couldn't start resource|Couldn't find resource|Could not find dependency|SCRIPT ERROR|Failed to|doesn't exist", l)})
        with open(f"{out}/console.log", "w") as fh:
            fh.write(lines)
        gate = docker("logs", "fxtest-gate-recipes")
        with open(f"{out}/egress.log", "w") as fh:
            fh.write(redact(gate, known))
        res["download_mb"] = round(sum(int(m) for m in re.findall(r"EGRESS tls \S*github\S* 443 -> \S+ 200 (\d+)", gate)) / 2**20, 1)
        with open(f"{out}/result.json", "w") as fh:
            fh.write(redact(json.dumps(res, indent=1), known))
        print(json.dumps({k: v for k, v in res.items() if not isinstance(v, (list, dict))}), flush=True)
        return res["status"] == "done"
    finally:
        stop()
        shutil.rmtree(d, ignore_errors=True)


def all_runs():
    for n in (1, 2, 3):
        for r in ("qbox", "basic", "esx"):
            if os.path.exists(f"{RESULTS}/{r}-{n}/result.json"):
                continue
            left, reset = github_quota()
            if left < (60 if r == "qbox" else 10):  # start each Qbox run on a full quota, as a new user's address has
                time.sleep(max(0, reset - time.time()) + 10)
            try:
                run(r, n)
            except Exception as e:  # no result.json: the next `all` repeats it
                print(f"{r}-{n} failed: {type(e).__name__}: {str(e)[:300]}", flush=True)


if __name__ == "__main__":
    a = sys.argv[1:]
    for sig in (signal.SIGTERM, signal.SIGHUP):  # so `finally` removes the containers and the gate
        signal.signal(sig, lambda *_: sys.exit("stopped"))
    lock = open(f"{BASE}/lock", "a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit("the test bed is in use (fxtest-pack or fxtest-recipes)")
    if len(a) == 3 and a[0] == "run" and a[1] in RECIPES and a[2].isdigit():
        run(a[1], int(a[2]))
    elif a == ["all"]:
        all_runs()
    elif a == ["stop"]:
        if "fxtest-gate-recipes" in docker("ps", "-a", "--format", "{{.Names}}").split():  # without its gate the containers are a pack's
            stop()
    else:
        sys.exit(__doc__)
