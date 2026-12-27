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


def burst(n, gap, fn):
    """Call fn up to n times, stop at the first refusal."""
    t0 = time.time()
    for k in range(1, n + 1):
        t = time.time()
        code, data, h = fn(k)
        errs = data.get("errors") if isinstance(data, dict) else None
        if code >= 400 or errs:
            return {"ok": k - 1, "seconds": round(time.time() - t0, 1), "refused": short((code, data, h))}
        time.sleep(max(0, gap - (time.time() - t)))
    return {"ok": n, "seconds": round(time.time() - t0, 1), "refused": None}


def check_run(pr, name):
    return rest("POST", "/check-runs", {"name": name, "head_sha": SHA, "status": "completed", "conclusion": "neutral"})


def p_rate_checks(pr):
    """More than 80 check runs within a minute."""
    log("check runs", burst(130, 0.4, lambda k: check_run(pr, "probe-burst")))


def p_rate_pending(pr):
    """Draft review comments: nobody is notified, the draft is deleted at the end."""
    path = f"/pulls/{pr['number']}/reviews"
    one = {"path": "fixture/added.txt", "side": "RIGHT", "line": 30, "body": "probe: draft"}

    def draft(n):
        return rest("POST", path, {"commit_id": pr["head"]["sha"], "comments": [one] * n})

    c, d, h = draft(1)
    log("draft review", short((c, d, h)))
    if c != 200:
        return
    rid = d["node_id"]
    log("draft threads, one mutation each", burst(130, 0.4, lambda k: gql(ADD, i={**{"pullRequestReviewId": rid}, **one})))
    log("check run right after", short(check_run(pr, "probe-burst")))
    log("delete draft", short(rest("DELETE", f"{path}/{d['id']}")))
    for i in range(6):
        t = time.time()
        c, d, h = draft(100)
        log(f"REST draft with 100 comments #{i + 1}", {**short((c, d, h)), "seconds": round(time.time() - t, 1)})
        if c != 200:
            break
        c, d, h = rest("DELETE", f"{path}/{d['id']}")
        if c != 200:
            log("delete draft", short((c, d, h)))
            break


PROBES = {k[2:]: v for k, v in globals().items() if k.startswith("p_")}

if __name__ == "__main__":
    pr = find_pr()
    for name in json.load(open("probes/select.json")).get(LABEL, []):
        try:
            PROBES[name](pr)
        except Exception as e:  # keep the job green, the log is the result
            log(name + " crashed", repr(e))
    text = json.dumps(OUT, indent=1)
    c, d, _ = rest("POST", "/check-runs", {"name": "probe-log " + LABEL, "head_sha": SHA, "status": "completed",
                   "conclusion": "neutral", "output": {"title": LABEL, "summary": "Probe log", "text": "```json\n" + text[:60000] + "\n```"}})
    print("log check run", c)
