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


def find_pr(base="main"):
    owner = REPO.split("/")[0]
    _, prs, _ = rest("GET", f"/pulls?state=open&base={base}&head={owner}:{BRANCH}")
    if not prs:
        raise LookupError("no pull request into " + base)
    return prs[0]


def merge_state(pr):
    """Merge state is computed in the background, so read it until it settles."""
    seen = []
    for _ in range(10):
        time.sleep(2)
        _, d, _ = state(pr)
        p = d["data"]["repository"]["pullRequest"]
        seen.append((p["mergeStateStatus"], p["reviewDecision"]))
        if len(seen) > 2 and p["mergeable"] != "UNKNOWN" and seen[-1] == seen[-2] == seen[-3]:
            break
    return {"mergeStateStatus": seen[-1][0], "reviewDecision": seen[-1][1]}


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
    nodes = [t for t in nodes if t and t["comments"]["nodes"] and t["comments"]["nodes"][0]["author"]]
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


def draft(pr, n, keep=False):
    """A draft review with n comments. Nobody is notified."""
    path = f"/pulls/{pr['number']}/reviews"
    one = {"path": "fixture/added.txt", "side": "RIGHT", "line": 30, "body": "probe: draft"}
    t = time.time()
    c, d, h = rest("POST", path, {"commit_id": pr["head"]["sha"], "comments": [one] * n})
    res = {**short((c, d, h)), "seconds": round(time.time() - t, 1)}
    if c == 200 and not keep:
        rest("DELETE", f"{path}/{d['id']}")
    return c, res, d


def p_rate_batches(pr):
    """Do comments inside one REST review count one by one."""
    for i in range(8):
        c, res, _ = draft(pr, 30)
        log(f"REST draft with 30 comments #{i + 1}", res)
        if c != 200:
            break


def p_rate_hour(pr):
    """Below 80 a minute, past 500 an hour. A refused thread comes back as null, without an error."""
    time.sleep(30)  # start from a clean minute
    c, res, d = draft(pr, 1, keep=True)
    log("draft", res)
    if c != 200:
        return
    i = {"pullRequestReviewId": d["node_id"], "path": "fixture/added.txt", "side": "RIGHT", "line": 30, "body": "probe: draft"}
    made, t0 = 0, time.time()
    for k in range(300):
        t = time.time()
        c, r, h = gql(ADD, i=i)
        if c != 200 or r.get("errors") or not r["data"]["addPullRequestReviewThread"]["thread"]:
            log("refused", {"http": c, "answer": r, "headers": h})
            break
        made += 1
        time.sleep(max(0, 0.85 - (time.time() - t)))
    log("threads made", {"made": made, "seconds": round(time.time() - t0)})
    log("delete draft", short(rest("DELETE", f"/pulls/{pr['number']}/reviews/{d['id']}")))
    log("REST draft right after", draft(pr, 1)[1])


def p_rate_publish(pr):
    """Over the limit: can a review still be published through GraphQL."""
    _, reviews, _ = rest("GET", f"/pulls/{pr['number']}/reviews?per_page=100")
    for old in reviews:
        if old["state"] == "PENDING":
            log("delete old draft", short(rest("DELETE", f"/pulls/{pr['number']}/reviews/{old['id']}")))
    time.sleep(45)  # start from a clean minute
    for _ in range(4):
        c, res, _d = draft(pr, 30)
        log("REST draft with 30 comments", res)
        if c != 200:
            break
    else:
        return
    i = {"path": "fixture/added.txt", "side": "RIGHT", "line": 30, "body": "probe: draft"}
    c, r, h = state(pr)
    log("GraphQL read", short((c, r, h)) if r.get("errors") else c)
    cid = 5068532665
    log("REST edit of a comment", short(rest("PATCH", f"/pulls/comments/{cid}", {"body": "probe: edited"})))
    c, r, h = gql("mutation($p:ID!,$c:GitObjectID!){addPullRequestReview(input:{pullRequestId:$p,commitOID:$c}){pullRequestReview{id}}}",
                  p=pr["node_id"], c=pr["head"]["sha"])
    log("GraphQL new draft", short((c, r, h)))
    if r.get("errors") or c != 200:
        return
    rid = r["data"]["addPullRequestReview"]["pullRequestReview"]["id"]
    for k in range(2):
        log("GraphQL thread while limited", gql(ADD, i={**i, "pullRequestReviewId": rid})[:2])
    time.sleep(30)
    log("GraphQL thread 30 s later", gql(ADD, i={**i, "pullRequestReviewId": rid})[:2])
    log("GraphQL submit", short(gql("mutation($r:ID!){submitPullRequestReview(input:{pullRequestReviewId:$r,event:COMMENT,body:\"probe: late\"}){pullRequestReview{state}}}", r=rid)))


def p_rate_scope(pr):
    """Which other writes are closed once review comments are."""
    time.sleep(30)  # start from a clean minute
    for _ in range(4):
        c, res, _d = draft(pr, 30)
        log("REST draft with 30 comments", res)
        if c != 200:
            break
    else:
        return
    n = pr["number"]
    log("PR comment", short(rest("POST", f"/issues/{n}/comments", {"body": "probe: plain comment"})))
    log("REST reply", short(rest("POST", f"/pulls/{n}/comments", {"body": "probe: reply", "in_reply_to": 5068532665})))
    log("GraphQL reply", gql("mutation($t:ID!){addPullRequestReviewThreadReply(input:{pullRequestReviewThreadId:$t,body:\"probe: reply\"}){comment{id}}}",
                             t="PRRT_kwDOWkIKFM7JYv16")[:2])
    log("GraphQL PR comment", gql("mutation($s:ID!){addComment(input:{subjectId:$s,body:\"probe: plain comment\"}){commentEdge{node{id}}}}", s=pr["node_id"])[:2])
    log("review without comments", short(rest("POST", f"/pulls/{n}/reviews", {"event": "COMMENT", "body": "probe: body only"})))


def p_limit_state(pr):
    """Is comment creation open right now, through REST and through GraphQL."""
    log("time", time.strftime("%H:%M:%S", time.gmtime()))
    log("REST draft with 1 comment", draft(pr, 1)[1])
    _, r, _ = gql("mutation($p:ID!){addPullRequestReview(input:{pullRequestId:$p}){pullRequestReview{id databaseId}}}", p=pr["node_id"])
    if r.get("errors") or not r["data"]["addPullRequestReview"]:
        log("GraphQL draft", r)
        return
    rev = r["data"]["addPullRequestReview"]["pullRequestReview"]
    log("GraphQL thread", gql(ADD, i={"pullRequestReviewId": rev["id"], "path": "fixture/added.txt", "side": "RIGHT", "line": 30, "body": "probe: draft"})[:2])
    log("delete draft", short(rest("DELETE", f"/pulls/{pr['number']}/reviews/{rev['databaseId']}")))


def p_gate_foreign(_):
    """A check with the required name, but from an App the rule is not bound to."""
    pr = find_pr("base-status")
    log("gate before", merge_state(pr))
    log("foreign check run", short(rest("POST", "/check-runs", {"name": "probe-gate", "head_sha": SHA, "status": "completed", "conclusion": "success"})))
    log("gate with foreign success", merge_state(pr))


def p_gate(_):
    """The required check in every state it can have."""
    pr = find_pr("base-status")
    log("gate missing", merge_state(pr))
    cases = [("queued", None), ("in_progress", None)] + [("completed", c) for c in (
        "success", "failure", "neutral", "failure", "skipped", "action_required", "cancelled", "timed_out", "success")]
    for st, con in cases:
        body = {"name": "probe-gate", "head_sha": SHA, "status": st}
        if con:
            body["conclusion"] = con
        c, d, h = rest("POST", "/check-runs", body)
        log(f"gate {con or st}", merge_state(pr) if c == 201 else short((c, d, h)))
    log("same check seen by a second PR into another branch", merge_state(find_pr("base-status2")))


def p_gate_update(_):
    """The required check updated in place, and an older run updated after a newer one."""
    pr = find_pr("base-status")

    def send(what, st, con=None, run=None):
        body = {"status": st, **({"conclusion": con} if con else {})}
        if run:
            res = rest("PATCH", f"/check-runs/{run}", body)
        else:
            res = rest("POST", "/check-runs", {"name": "probe-gate", "head_sha": SHA, **body})
        d = res[1] or {}
        log(f"{what}: {con or st}", {"http": res[0], "answer": [d.get("status"), d.get("conclusion"), d.get("message")], **merge_state(pr)})
        return d.get("id") or run

    a = send("create A", "in_progress")
    send("update A", "completed", "success", a)
    send("update A", "in_progress", None, a)
    send("update A", "completed", "failure", a)
    send("update A", "completed", "success", a)
    b = send("create B", "completed", "failure")
    send("update older A", "completed", "success", a)
    send("update B", "completed", "success", b)
    send("update older A", "completed", "failure", a)
    send("update older A", "in_progress", None, a)
    _, d, _ = rest("GET", f"/commits/{SHA}/check-runs?check_name=probe-gate&filter=latest")
    log("REST filter=latest", [[r["id"] == b and "B" or "A", r["status"], r["conclusion"]] for r in d["check_runs"]])


def p_approvals(_):
    """Does an approval by this token satisfy a rule that asks for one approval."""
    for base in ("base-approve", "base-classic"):
        pr = find_pr(base)
        log(base + " before", merge_state(pr))
        res = rest("POST", f"/pulls/{pr['number']}/reviews", {"commit_id": pr["head"]["sha"], "event": "APPROVE"})
        log(base + " approve", short(res))
        if res[0] == 200:
            _, d, _ = state(pr)
            log(base + " after", {**merge_state(pr), "reviews": d["data"]["repository"]["pullRequest"]["latestReviews"]["nodes"]})
            log(base + " dismiss", short(rest("PUT", f"/pulls/{pr['number']}/reviews/{res[1]['id']}/dismissals", {"message": "probe done"})))


def p_threads(_):
    """Rule that asks for resolved conversations: is hiding a comment enough."""
    pr = find_pr("base-threads")
    log("no threads", merge_state(pr))
    log("comment", short(rest("POST", f"/pulls/{pr['number']}/reviews", {"commit_id": pr["head"]["sha"], "event": "COMMENT", "body": "probe",
        "comments": [{"path": "fixture/long.txt", "side": "RIGHT", "line": 100, "body": "probe: thread"}]})))
    log("open thread", merge_state(pr))
    t = own_and_other_threads(pr)[0][-1]
    gql("mutation($s:ID!){minimizeComment(input:{subjectId:$s,classifier:RESOLVED}){clientMutationId}}", s=t["comments"]["nodes"][0]["id"])
    log("minimized", merge_state(pr))
    c, d, _ = gql("mutation($t:ID!){resolveReviewThread(input:{threadId:$t}){thread{isResolved}}}", t=t["id"])
    log("resolve", d)
    log("resolved", merge_state(pr))


def p_outside(_):
    """Comments in a changed file, away from the changed lines. The change is on line 100."""
    pr = find_pr("base-status")
    c, d, h = rest("POST", f"/pulls/{pr['number']}/reviews", {"commit_id": pr["head"]["sha"]})
    log("draft", short((c, d, h)))
    base = {"path": "fixture/long.txt", "body": "probe: outside", "pullRequestReviewId": d["node_id"]}
    for side in ("RIGHT", "LEFT"):
        for line in (100, 103, 104, 10):
            c, r, _ = gql(ADD, i={**base, "line": line, "side": side})
            log(f"graphql {side} {line}", {"http": c, "answer": r})
    log("delete draft", short(rest("DELETE", f"/pulls/{pr['number']}/reviews/{d['id']}")))
    for extra in ({"line": 104, "side": "RIGHT"}, {"line": 10, "side": "RIGHT"}):
        log(f"rest comment {extra['line']}", short(rest("POST", f"/pulls/{pr['number']}/comments",
            {"commit_id": pr["head"]["sha"], "path": "fixture/long.txt", "body": "probe: outside", **extra})))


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
