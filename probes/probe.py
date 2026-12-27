"""Small live checks of GitHub API behaviour, run with a job token."""
import json, os, sys, time, urllib.request, urllib.error

API = "https://api.github.com"
REPO = os.environ["GITHUB_REPOSITORY"]
SHA = os.environ["GITHUB_SHA"]
BRANCH = os.environ["GITHUB_REF_NAME"]
TOKEN = os.environ["PROBE_TOKEN"]
LABEL = os.environ["PROBE_LABEL"]
OUT = []
HDR = ("retry-after", "x-ratelimit-remaining", "x-ratelimit-resource", "x-accepted-github-permissions")


def log(name, value):
    OUT.append({"step": name, "result": value})
    print(name, json.dumps(value), flush=True)


def call(method, path, body=None, base=API):
    req = urllib.request.Request(base + path, method=method,
                                 data=None if body is None else json.dumps(body).encode())
    req.add_header("Authorization", "Bearer " + TOKEN)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    req.add_header("User-Agent", "platform-probes")
    try:
        with urllib.request.urlopen(req) as r:
            raw, code, h = r.read(), r.status, r.headers
    except urllib.error.HTTPError as e:
        raw, code, h = e.read(), e.code, e.headers
    try:
        data = json.loads(raw) if raw else None
    except ValueError:
        data = raw.decode(errors="replace")[:500]
    return code, data, {k: h[k] for k in HDR if h.get(k)}


def rest(method, path, body=None):
    return call(method, f"/repos/{REPO}{path}", body)


def gql(query, **v):
    code, data, h = call("POST", "/graphql", {"query": query, "variables": v})
    return code, data, h


def short(res):
    code, data, h = res
    if isinstance(data, dict) and ("message" in data or data.get("errors")):
        return {"http": code, "message": data.get("message"), "errors": data.get("errors"),
                "data": data.get("data"), "headers": h}
    return {"http": code, "headers": h}


def find_pr():
    owner = REPO.split("/")[0]
    _, prs, _ = rest("GET", f"/pulls?state=open&head={owner}:{BRANCH}")
    if not prs:
        sys.exit(0)
    return prs[0]


THREADS = """query($o:String!,$r:String!,$n:Int!){viewer{login} repository(owner:$o,name:$r){pullRequest(number:$n){
 id reviewDecision mergeStateStatus mergeable
 latestReviews(first:20){nodes{author{login} state authorCanPushToRepository}}
 reviewThreads(first:100){nodes{id isResolved viewerCanResolve viewerCanUnresolve viewerCanReply path line
  comments(first:1){nodes{id databaseId body author{login}}}}}}}}"""
ADD = """mutation($i:AddPullRequestReviewThreadInput!){addPullRequestReviewThread(input:$i){thread{id line path subjectType}}}"""


def state(pr):
    o, r = REPO.split("/")
    return gql(THREADS, o=o, r=r, n=pr["number"])


def own_and_other_threads(pr):
    _, d, _ = state(pr)
    me = d["data"]["viewer"]["login"].replace("[bot]", "")
    nodes = d["data"]["repository"]["pullRequest"]["reviewThreads"]["nodes"]
    own = [t for t in nodes if t["comments"]["nodes"][0]["author"]["login"] == me]
    other = [t for t in nodes if t["comments"]["nodes"][0]["author"]["login"] != me]
    return own, other


def p_seed(pr):
    """One review with two inline comments and a file comment, submitted once."""
    code, d, _ = gql("mutation($p:ID!,$c:GitObjectID!){addPullRequestReview(input:{pullRequestId:$p,commitOID:$c}){pullRequestReview{id}}}",
                     p=pr["node_id"], c=pr["head"]["sha"])
    log("pending review", {"http": code, "data": d})
    rid = d["data"]["addPullRequestReview"]["pullRequestReview"]["id"]
    good = {"pullRequestReviewId": rid, "path": "fixture/added.txt", "side": "RIGHT"}
    cases = {
        "line": {**good, "line": 5, "body": "probe: single line"},
        "range": {**good, "startLine": 10, "startSide": "RIGHT", "line": 12, "body": "probe: range"},
        "file": {"pullRequestReviewId": rid, "path": "fixture/added.txt", "subjectType": "FILE", "body": "probe: file level"},
        "line past end of file": {**good, "line": 5000, "body": "probe: bad line"},
        "file not in PR": {**good, "path": "no/such/file.txt", "line": 1, "body": "probe: bad path"},
    }
    for name, i in cases.items():
        c, d, _ = gql(ADD, i=i)
        log("graphql thread: " + name, {"http": c, "answer": d})
    c, d, _ = gql("mutation($r:ID!){submitPullRequestReview(input:{pullRequestReviewId:$r,event:COMMENT,body:\"probe: one review\"}){pullRequestReview{state comments{totalCount}}}}", r=rid)
    log("submit", {"http": c, "answer": d})


def p_rest_batch(pr):
    """One wrong position inside a REST batch. Nothing should be published."""
    good = {"path": "fixture/added.txt", "side": "RIGHT", "line": 20, "body": "probe: rest good"}
    bad = {**good, "line": 5000, "body": "probe: rest bad"}
    log("rest batch with one bad position", short(rest("POST", f"/pulls/{pr['number']}/reviews",
        {"commit_id": pr["head"]["sha"], "comments": [good, bad]})))


def p_resolve(pr):
    own, other = own_and_other_threads(pr)
    for who, lst in (("own", own), ("other", other)):
        if not lst:
            log(f"resolve {who}", "no thread")
            continue
        t = lst[0]
        log(f"{who} thread before", {k: t[k] for k in ("isResolved", "viewerCanResolve", "viewerCanUnresolve", "viewerCanReply")})
        for op in ("resolve", "unresolve"):
            f = f"{op}ReviewThread"
            c, d, h = gql("mutation($t:ID!){%s(input:{threadId:$t}){thread{isResolved resolvedBy{login}}}}" % f, t=t["id"])
            log(f"{op} {who}", {"http": c, "answer": d, "headers": h})


def p_minimize(pr):
    own, _ = own_and_other_threads(pr)
    cid = own[0]["comments"]["nodes"][0]["id"]
    for f, a in (("minimizeComment", ",classifier:OUTDATED"), ("unminimizeComment", "")):
        node = "minimizedComment" if f.startswith("min") else "unminimizedComment"
        c, d, _ = gql("mutation($s:ID!){%s(input:{subjectId:$s%s}){%s{isMinimized}}}" % (f, a, node), s=cid)
        log(f, {"http": c, "answer": d})


def p_approve(pr):
    for ev in ("APPROVE", "REQUEST_CHANGES"):
        res = rest("POST", f"/pulls/{pr['number']}/reviews", {"commit_id": pr["head"]["sha"], "event": ev, "body": "probe: " + ev})
        log(ev, short(res))
        _, d, _ = state(pr)
        p = d["data"]["repository"]["pullRequest"]
        log("PR after " + ev, {k: p[k] for k in ("reviewDecision", "mergeStateStatus", "latestReviews")})
        if res[0] == 200:
            log("dismiss " + ev, short(rest("PUT", f"/pulls/{pr['number']}/reviews/{res[1]['id']}/dismissals", {"message": "probe done"})))


PROBES = {k[2:]: v for k, v in globals().items() if k.startswith("p_")}

if __name__ == "__main__":
    pr = find_pr()
    for name in json.load(open("probes/select.json"))["probes"]:
        try:
            PROBES[name](pr)
        except Exception as e:  # keep the job green, the log is the result
            log(name + " crashed", repr(e))
    text = json.dumps(OUT, indent=1)
    c, d, _ = rest("POST", "/check-runs", {"name": "probe-log " + LABEL, "head_sha": SHA, "status": "completed",
                   "conclusion": "neutral", "output": {"title": LABEL, "summary": "Probe log", "text": "```json\n" + text[:60000] + "\n```"}})
    print("log check run", c)
