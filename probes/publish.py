"""How a review with several comments is built as a draft, sent once and read back."""
import json, os, urllib.error, urllib.request

API, REPO, SHA = "https://api.github.com", os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_SHA"]
APP, LOG = os.environ["APP_TOKEN"], os.environ["LOG_TOKEN"]
log = []


def call(method, path, body=None, token=APP):
    req = urllib.request.Request(API + path, method=method, data=None if body is None else json.dumps(body).encode())
    req.add_header("Authorization", "Bearer " + token)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def show(name, value):
    log.append(f"## {name}\n{json.dumps(value, indent=1)[:9000]}")


def ask(name, query, **v):
    s, r = call("POST", "/graphql", {"query": query, "variables": v})
    show(name, [s, r])
    return (r or {}).get("data") or {}


STATE = """query($repo:ID!,$number:Int!,$after:String){viewer{login} node(id:$repo){... on Repository{pullRequest(number:$number){id state headRefOid baseRefName
 reviews(first:10,states:PENDING){nodes{id body viewerDidAuthor commit{oid} author{__typename login ... on Bot{databaseId}} comments(first:3){totalCount}}}
 reviewThreads(first:100,after:$after){pageInfo{hasNextPage endCursor} nodes{id path line startLine originalLine originalStartLine subjectType
  comments(first:1){nodes{id fullDatabaseId url body state viewerDidAuthor pullRequestReview{id state} author{__typename login ... on Bot{databaseId}}}}}}}}}}"""
START = "mutation($pr:ID!,$commit:GitObjectID!){addPullRequestReview(input:{pullRequestId:$pr,commitOID:$commit}){pullRequestReview{id state}}}"
SUBMIT = "mutation($id:ID!){submitPullRequestReview(input:{pullRequestReviewId:$id,event:COMMENT}){pullRequestReview{id state body url}}}"
DROP = "mutation($id:ID!){deletePullRequestReview(input:{pullRequestReviewId:$id}){pullRequestReview{id}}}"
DROP_COMMENT = "mutation($id:ID!){deletePullRequestReviewComment(input:{id:$id}){pullRequestReview{id}}}"


def add(name, rev, inputs):
    head = "".join(f"$i{n}:AddPullRequestReviewThreadInput!" for n in range(len(inputs)))
    body = "".join(f" t{n}:addPullRequestReviewThread(input:$i{n}){{thread{{id}}}}" for n in range(len(inputs)))
    return ask(name, f"mutation({head}){{{body}}}", **{f"i{n}": dict(i, pullRequestReviewId=rev) for n, i in enumerate(inputs)})


def main():
    q = json.load(open("fixture/final.json"))
    s, repo = call("GET", f"/repos/{REPO}")
    rid, node = repo["id"], repo["node_id"]
    s, prs = call("GET", f"/repositories/{rid}/pulls?state=open&head={REPO.split('/')[0]}:claude/project-thread-be6tpc")
    number, head = prs[0]["number"], prs[0]["head"]["sha"]
    where = dict(repo=node, number=number, after=None)

    def quiet(name, query, pick, **v):
        d = ask(name, query, **v)
        s = log.pop()
        if '"errors"' in s or not d:
            log.append(s)
        else:
            show(name, pick(d["node"]["pullRequest"]))
        return d

    def state(name):
        def pick(p):
            t = p["reviewThreads"]
            return [p["reviews"]["nodes"], t["pageInfo"], [[x["subjectType"], x["originalStartLine"], x["comments"]["nodes"][0]["state"], x["comments"]["nodes"][0]["body"][-60:]] for x in t["nodes"][-3:]]]
        return quiet(name, q["state"], pick, **where)["node"]["pullRequest"]

    p = state("before")
    for r in p["reviews"]["nodes"]:
        ask("drop", q["drop"], review=r["id"])
    rev = ask("draft", q["draft"], pull=p["id"], commit=head)["addPullRequestReview"]["pullRequestReview"]["id"]
    add("first tries", rev, [t[0] for t in q["tries"]])
    state("after the first")
    add("last tries", rev, [t[-1] for t in q["tries"][1:]])
    state("after the last")
    st, files = call("GET", f"/repositories/{rid}/pulls/{number}/files?per_page=100&page=1")
    show("files", [st, [[f["filename"], f["status"], [l for l in f.get("patch", "none").split("\n") if l.startswith("@@")]] for f in files]])
    ask("submit", q["submit"], review=rev)
    after = state("after submit")
    mine = [x for x in after["reviewThreads"]["nodes"] if x["comments"]["nodes"]][-1]
    show("answers", mine["comments"]["totalCount"])
    path = f"/repositories/{rid}/pulls/comments/{mine['comments']['nodes'][0]['fullDatabaseId']}"
    show("delete a published comment", [call("DELETE", path), call("DELETE", path)])
    state("after the deletion")
    quiet("threads", q["threads"], lambda p: [p["reviewThreads"]["pageInfo"], p["reviewThreads"]["nodes"][-1:]], **where)
    d = ask("last thread", "query($repo:ID!,$number:Int!){node(id:$repo){... on Repository{pullRequest(number:$number){reviewThreads(last:3){nodes{id comments(first:1){nodes{bodyHTML}}}}}}}}", repo=node, number=number)
    t = d["node"]["pullRequest"]["reviewThreads"]["nodes"][0]["id"]
    ask("rest of a thread", q["rest"], thread=t, after=None)
    s, c = call("POST", f"/repositories/{rid}/issues/{number}/comments", {"body": q["tries"][0][0]["body"]})
    show("card", [s, c.get("id")])
    quiet("talk", q["talk"], lambda p: [p["comments"]["pageInfo"], p["comments"]["nodes"][-1:]], **where)
    show("delete the card", call("DELETE", f"/repositories/{rid}/issues/comments/{c['id']}"))
    show("title", call_text("/markdown", {"text": q["title"], "mode": "gfm", "context": REPO}))


def call_text(path, body):
    req = urllib.request.Request(API + path, method="POST", data=json.dumps(body).encode())
    req.add_header("Authorization", "Bearer " + APP)
    with urllib.request.urlopen(req) as r:
        return r.read().decode()


try:
    main()
except Exception as e:
    show("broken", repr(e))
text = "\n".join(log).replace(APP, "[token]")
print(text)
parts = [text[i:i + 60000] for i in range(0, len(text), 60000)]
call("POST", f"/repos/{REPO}/check-runs", {"name": "probe-log publish", "head_sha": SHA, "status": "completed", "conclusion": "neutral",
     "output": {"title": "log", "summary": parts[0], "text": parts[1] if len(parts) > 1 else ""}}, token=LOG)
