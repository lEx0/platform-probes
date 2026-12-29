"""What an App can read by numeric repository id, and what it can see of branch rules."""
import base64, json, os, subprocess, tempfile, time, urllib.error, urllib.request

API = "https://api.github.com"
REPO = os.environ["GITHUB_REPOSITORY"]
SHA = os.environ["GITHUB_SHA"]
log = []


def call(token, method, path, body=None):
    req = urllib.request.Request(API + path, method=method, data=None if body is None else json.dumps(body).encode())
    req.add_header("Authorization", "Bearer " + token)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, dict(r.headers), json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), json.loads(e.read() or b"null")


def show(name, value):
    log.append(f"## {name}\n{json.dumps(value, indent=1)[:5000]}")


def jwt():
    enc = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=")
    now = int(time.time())
    head = enc(b'{"alg":"RS256","typ":"JWT"}') + b"." + enc(json.dumps({"iat": now - 60, "exp": now + 540, "iss": os.environ["APP_ID"]}).encode())
    with tempfile.NamedTemporaryFile("w") as f:
        f.write(os.environ["APP_KEY"])
        f.flush()
        sig = subprocess.run(["openssl", "dgst", "-sha256", "-sign", f.name], input=head, capture_output=True, check=True).stdout
    return (head + b"." + enc(sig)).decode()


app = jwt()
s, h, repo = call(os.environ["LOG_TOKEN"], "GET", f"/repos/{REPO}")
rid = repo["id"]
s, h, me = call(app, "GET", "/app")
show("GET /app", [s, {k: me.get(k) for k in ("id", "slug", "permissions", "events")}])
s, h, one = call(app, "GET", f"/repositories/{rid}/installation")
show("installation by repository id", [s, one.get("id"), one.get("permissions"), one.get("repository_selection"), one.get("message")])
s, h, named = call(app, "GET", f"/repos/{REPO}/installation")
show("installation by name", [s, named.get("id")])
s, h, many = call(app, "GET", "/app/installations?per_page=100")
show("installations", [s, len(many)])
inst = named["id"]


def token(perms):
    s, h, t = call(app, "POST", f"/app/installations/{inst}/access_tokens", {"repository_ids": [rid], "permissions": perms})
    show(f"token {perms}", [s, sorted(k for k in t if k != "token"), t.get("permissions"), t.get("expires_at"), t.get("message")])
    return t.get("token", "")


read = token({"contents": "read", "pull_requests": "read", "checks": "read", "metadata": "read"})
write = token({"checks": "write", "pull_requests": "write", "contents": "read"})

s, h, r = call(read, "GET", "/installation/repositories?per_page=100")
show("installation repositories", [s, r.get("total_count"), [x["id"] for x in r.get("repositories", [])]])
s, h, r = call(read, "GET", f"/repositories/{rid}")
show("repository by id", [s, r.get("node_id"), r.get("visibility"), r.get("default_branch"), r.get("permissions")])
s, h, pulls = call(read, "GET", f"/repositories/{rid}/pulls?state=open&per_page=5")
show("pulls by id", [s, [p["number"] for p in pulls] if s == 200 else pulls])
s, h, user = call(read, "GET", f"/user/{repo['owner']['id']}")
show("user by id", [s, user.get("id") == repo["owner"]["id"]])
s, h, r = call(read, "GET", f"/repositories/{rid}/collaborators/{user.get('login')}/permission")
show("permission", [s, r.get("permission"), r.get("role_name"), (r.get("user") or {}).get("id") == repo["owner"]["id"], r.get("message"), h.get("X-Accepted-GitHub-Permissions")])
s, h, r = call(read, "GET", f"/repositories/{rid}/collaborators/octocat/permission")
show("permission of a stranger", [s, r.get("permission"), r.get("role_name"), r.get("message")])
s, h, r = call(read, "POST", f"/repositories/{rid}/check-runs", {"name": "refused", "head_sha": SHA})
show("a missing right", [s, r.get("message"), {k: v for k, v in h.items() if "permission" in k.lower() or "ratelimit" in k.lower()}])

Q = json.load(open("probes/queries.json"))
s, h, bot = call(read, "GET", f"/users/{me['slug']}%5Bbot%5D")
show("account of the App", [s, bot.get("id"), bot.get("login"), bot.get("type")])


def ask(name, **v):
    s, h, r = call(read, "POST", "/graphql", {"query": Q[name], "variables": v})
    return s, r


s, r = ask("pullsQuery", repo=repo["node_id"], after=None)
conn = r["data"]["node"]["pullRequests"]
show("pullsQuery", [s, r.get("errors"), conn["pageInfo"], base64.b64decode(conn["pageInfo"]["endCursor"].split(":")[-1] + "==").hex(), [[p["number"], p["updatedAt"], p["author"], p["headRepository"]] for p in conn["nodes"]]])
for n in [p["number"] for p in conn["nodes"]]:
    s, r = ask("threadsQuery", repo=repo["node_id"], number=n, after=None)
    t = r["data"]["node"]["pullRequest"]["reviewThreads"]
    show(f"threads of {n}", [s, r.get("errors"), len(t["nodes"]), t["pageInfo"]["hasNextPage"], t["nodes"][:1]])
    if t["nodes"]:
        s, r = ask("commentsQuery", thread=t["nodes"][0]["id"], after=None)
        show("comments of a thread", [s, r.get("errors"), len(r["data"]["node"]["comments"]["nodes"])])
s, r = ask("pullQuery", repo=repo["node_id"], number=999999)
show("no such pull request", [s, r])
for ref in ("main", "base-status", "base-approve", "base-classic", "claude/project-thread-1ftzx9", "nothing-here"):
    s, r = ask("rulesQuery", repo=repo["node_id"], ref="refs/heads/" + ref)
    show(f"rulesQuery {ref}", [s, r])
s, h, r = call(read, "GET", f"/repositories/{rid}/branches/claude%2Fproject-thread-1ftzx9")
show("branch with a slash", [s, r.get("name")])
env = {"PATH": os.environ["PATH"], "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.extraHeader",
       "GIT_CONFIG_VALUE_0": "Authorization: Basic " + base64.b64encode(f"x-access-token:{read}".encode()).decode()}
g = subprocess.run(["git", "ls-remote", "--", f"https://github.com/{repo['full_name']}.git", "refs/pull/1/head"], capture_output=True, text=True, env=env, cwd="/tmp")
show("git", [g.returncode, g.stdout])

# The life of a check, by repository id.
name = "reads-probe"
s, h, c = call(write, "POST", f"/repositories/{rid}/check-runs", {"name": name, "head_sha": SHA, "status": "in_progress", "output": {"title": "t", "summary": "s"}})
show("check created", [s, c.get("status"), c.get("conclusion"), (c.get("app") or {}).get("id"), c.get("message")])
s, h, r = call(write, "GET", f"/repositories/{rid}/commits/{SHA}/check-runs?check_name={name}&filter=latest&app_id={me['id']}")
show("check found at once", [s, r.get("total_count"), [x["id"] == c.get("id") for x in r.get("check_runs", [])]])
s, h, r = call(write, "PATCH", f"/repositories/{rid}/check-runs/{c.get('id')}", {"status": "completed", "conclusion": "neutral", "output": {"title": "t", "summary": "s"}})
show("check finished", [s, r.get("status"), r.get("conclusion")])

text = "\n".join(log)
for secret in (app, read, write):
    if secret:
        text = text.replace(secret, "[token]")
print(text)
parts = [text[i:i + 60000] for i in range(0, len(text), 60000)]
call(os.environ["LOG_TOKEN"], "POST", f"/repos/{REPO}/check-runs", {"name": "probe-log reads", "head_sha": SHA, "status": "completed", "conclusion": "neutral",
     "output": {"title": "log", "summary": parts[0], "text": parts[1] if len(parts) > 1 else ""}})
