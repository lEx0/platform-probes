"""What GraphQL tells about a merge queue. It reads queues of busy public repositories and changes nothing."""
import base64, json, os, subprocess, tempfile, time, urllib.error, urllib.request

API = "https://api.github.com"
REPO = os.environ["GITHUB_REPOSITORY"]
SHA = os.environ["GITHUB_SHA"]
log = []


def call(token, method, path, body=None):
    req = urllib.request.Request(API + path, method=method, data=None if body is None else json.dumps(body).encode())
    req.add_header("Authorization", "Bearer " + token)
    req.add_header("Accept", "application/vnd.github+json")
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def show(name, value):
    log.append(f"## {name}\n{json.dumps(value, indent=None)[:6000]}")


def jwt():
    enc = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=")
    now = int(time.time())
    head = enc(b'{"alg":"RS256","typ":"JWT"}') + b"." + enc(json.dumps({"iat": now - 60, "exp": now + 540, "iss": os.environ["APP_ID"]}).encode())
    with tempfile.NamedTemporaryFile("w") as f:
        f.write(os.environ["APP_KEY"])
        f.flush()
        sig = subprocess.run(["openssl", "dgst", "-sha256", "-sign", f.name], input=head, capture_output=True, check=True).stdout
    return (head + b"." + enc(sig)).decode()


log_token = os.environ["LOG_TOKEN"]
app = jwt()
s, inst = call(app, "GET", f"/repos/{REPO}/installation")
show("installation", [s, inst.get("permissions")])
s, t = call(app, "POST", f"/app/installations/{inst['id']}/access_tokens", {})
read = t.get("token", "")

QUEUE = """query($owner:String!,$name:String!,$branch:String){rateLimit{cost remaining} repository(owner:$owner,name:$name){id
 mergeQueue(branch:$branch){configuration{mergingStrategy maximumEntriesToMerge maximumEntriesToBuild checkResponseTimeout}
 entries(first:30){totalCount pageInfo{hasNextPage} nodes{position state jump solo enqueuedAt baseCommit{oid} headCommit{oid parents(first:3){nodes{oid}}} pullRequest{number headRefOid baseRefName state}}}}}}"""


def queue(token, repo, branch):
    owner, name = repo.split("/")
    return call(token, "POST", "/graphql", {"query": QUEUE, "variables": {"owner": owner, "name": name, "branch": branch}})


show("own repository, no queue, job token", queue(log_token, REPO, "main"))
show("own repository, no queue, App token", queue(read, REPO, "main"))
show("own repository, no such branch", queue(read, REPO, "no-such-branch"))
busy = None
for repo in ("NixOS/nixpkgs", "home-assistant/core", "microsoft/vscode", "vercel/next.js", "grafana/grafana", "apache/datafusion", "elastic/kibana", "astral-sh/uv", "Homebrew/homebrew-core", "dotnet/runtime", "rust-lang/rust-clippy", "rust-lang/cargo", "bevyengine/bevy", "llvm/llvm-project", "zed-industries/zed"):
    s, r = call(log_token, "GET", f"/repos/{repo}")
    branch = r.get("default_branch")
    s, q = queue(log_token, repo, branch)
    m = ((q.get("data") or {}).get("repository") or {}).get("mergeQueue")
    n = m and m["entries"]["totalCount"]
    show(f"{repo} {branch}", [s, m and m["configuration"], n, q.get("errors")])
    if n and (busy is None or n > busy[2]):
        busy = (repo, branch, n)
if busy:
    repo, branch, _ = busy
    for i in range(6):
        show(f"queue of {repo} at {time.strftime('%H:%M:%S')}", queue(log_token, repo, branch))
        if i == 0:
            show("the same with the App token", queue(read, repo, branch))
            s, refs = call(log_token, "GET", f"/repos/{repo}/git/matching-refs/heads/gh-readonly-queue/")
            show("refs", [s, [[x["ref"], x["object"]["sha"]] for x in refs] if s == 200 else refs])
            s, rules = call(log_token, "GET", f"/repos/{repo}/rules/branches/{branch}")
            show("rules", [s, [x for x in rules if x["type"] in ("merge_queue", "required_status_checks")] if s == 200 else rules])
            s, rules = call(log_token, "POST", "/graphql", {"query": "query($o:String!,$n:String!,$r:String!){repository(owner:$o,name:$n){ref(qualifiedName:$r){rules(first:50){nodes{type}}}}}", "variables": {"o": repo.split("/")[0], "n": repo.split("/")[1], "r": "refs/heads/" + branch}})
            show("rules in GraphQL", [s, rules])
        time.sleep(40)
text = "\n".join(log)
for secret in (app, read):
    text = text.replace(secret, "[token]") if secret else text
print(text)
parts = [text[i:i + 60000] for i in range(0, len(text), 60000)]
call(log_token, "POST", f"/repos/{REPO}/check-runs", {"name": "probe-log queue", "head_sha": SHA, "status": "completed", "conclusion": "neutral",
     "output": {"title": "log", "summary": parts[0], "text": parts[1] if len(parts) > 1 else ""}})
