"""What GraphQL gives about pull requests that have ended, and what it costs.

Of repositories that are not ours it prints counts and shapes only, no texts and no names.
"""
import base64, collections, json, os, subprocess, tempfile, time, urllib.error, urllib.request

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
        with urllib.request.urlopen(req, timeout=90) as r:
            return r.status, dict(r.headers), json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        b = e.read()
        try:
            return e.code, dict(e.headers), json.loads(b or b"null")
        except ValueError:
            return e.code, dict(e.headers), b.decode(errors="replace")[:300]


def show(name, value):
    log.append(f"## {name}\n{json.dumps(value, indent=1)[:6000]}")


def jwt():
    enc = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=")
    now = int(time.time())
    head = enc(b'{"alg":"RS256","typ":"JWT"}') + b"." + enc(json.dumps({"iat": now - 60, "exp": now + 540, "iss": os.environ["APP_ID"]}).encode())
    with tempfile.NamedTemporaryFile("w") as f:
        f.write(os.environ["APP_KEY"])
        f.flush()
        sig = subprocess.run(["openssl", "dgst", "-sha256", "-sign", f.name], input=head, capture_output=True, check=True).stdout
    return (head + b"." + enc(sig)).decode()


Q = json.load(open("probes/queries.json"))


def ask(token, name, **v):
    t = time.time()
    s, h, r = call(token, "POST", "/graphql", {"query": Q[name], "variables": v})
    return s, round(time.time() - t, 1), (r.get("errors") if isinstance(r, dict) else r), ((r.get("data") or {}).get("node") or {}) if isinstance(r, dict) else {}


ours = os.environ["LOG_TOKEN"]
s, h, other = call(ours, "GET", "/repos/kubernetes/kubernetes")
repo = other["node_id"]
s, took, errs, node = ask(ours, "past", repo=repo, first=25, after=None)
show("page", [s, took, errs, len(node["pullRequests"]["nodes"]), node["pullRequests"]["pageInfo"]["hasNextPage"]])
# The parts one by one for a pull request with many of each, from the start and then from a cursor.
for number in (136792, 130000, 105126):
    for part in ("files", "reviews", "comments", "reviewThreads"):
        after, sizes = None, []
        for _ in range(3):
            s, took, errs, node = ask(ours, part, repo=repo, number=number, after=after)
            if errs or not node.get("pullRequest"):
                sizes.append([s, took, errs])
                break
            conn = node["pullRequest"][part]
            sizes.append([s, took, len(conn["nodes"])])
            if part == "reviewThreads" and conn["nodes"]:
                big = max(conn["nodes"], key=lambda x: len(x["comments"]["nodes"]))
                s, took, errs, t = ask(ours, "thread", thread=big["id"], after=None)
                sizes[-1].append(["thread", s, errs, len(t["comments"]["nodes"]), sorted(t["comments"]["nodes"][0])])
            after = conn["pageInfo"]["endCursor"]
            if not conn["pageInfo"]["hasNextPage"]:
                break
        show(f"{number} {part}", sizes)
s, h, lim = call(ours, "GET", "/rate_limit")
before = lim["resources"]["graphql"]["remaining"]
s, h, lim = call(ours, "GET", "/rate_limit")
show("rate_limit costs", [before, lim["resources"]["graphql"]["remaining"]])
s, took, errs, node = ask(ours, "past", repo=repo, first=25, after="zzz")
show("bad cursor", [s, errs])

text = "\n\n".join(log)
call(ours, "POST", f"/repos/{REPO}/check-runs", {"name": "probe-log past", "head_sha": SHA, "status": "completed", "conclusion": "neutral", "output": {"title": "past", "summary": text[:60000]}})
