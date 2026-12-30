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
    log.append(f"## {name}\n{json.dumps(value, indent=1)[:6000]}")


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


def add(name, inputs):
    head = ",".join(f"$i{n}:AddPullRequestReviewThreadInput!" for n in range(len(inputs)))
    body = " ".join(f"t{n}:addPullRequestReviewThread(input:$i{n}){{thread{{id}}}}" for n in range(len(inputs)))
    return ask(name, f"mutation({head}){{{body}}}", **{f"i{n}": i for n, i in enumerate(inputs)})


def main():
    global p, head, node, number
    s, repo = call("GET", f"/repos/{REPO}")
    rid, node = repo["id"], repo["node_id"]
    s, prs = call("GET", f"/repositories/{rid}/pulls?state=open&head={REPO.split('/')[0]}:claude/project-thread-be6tpc")
    pr = prs[0]
    number, head = pr["number"], pr["head"]["sha"]
    show("pull request", [number, head == SHA])

    d = ask("state before", STATE, repo=node, number=number)
    p = d["node"]["pullRequest"]
    for r in p["reviews"]["nodes"]:
        ask("drop an old draft", DROP, id=r["id"])
    ask("draft for an unknown commit", START, pr=p["id"], commit="1" * 40)


    def draft():
        return ask("draft", START, pr=p["id"], commit=head)["addPullRequestReview"]["pullRequestReview"]["id"]


    def state(name):
        d = ask(name, STATE.replace("url body state", "url state"), repo=node, number=number)["node"]["pullRequest"]
        log.pop()
        show(name, [[r["id"][-6:], r["comments"]["totalCount"]] for r in d["reviews"]["nodes"]] + [[t["path"], t["line"], t["subjectType"], t["comments"]["nodes"][0]["state"], ((t["comments"]["nodes"] or [{}])[0].get("pullRequestReview") or {}).get("id", "none")[-6:], t["comments"]["nodes"][0]["fullDatabaseId"]] for t in d["reviewThreads"]["nodes"]])


    mark = "\n\n<!-- probe {\"key\":\"%s\"} -->"
    fence = "````suggestion\nchanged line 5\n\tand `code` @nobody-xyz\n````"
    line = lambda rev, n, body: {"pullRequestReviewId": rev, "path": "fixture/draft.txt", "side": "RIGHT", "line": n, "body": body}
    for name, body in (("65536 letters", "x" * 65536), ("65537 letters", "x" * 65537), ("40000 letters of two bytes", "\u044f" * 40000), ("empty body", "")):
        rev = draft()
        add(name, [line(rev, 20, body)])
        ask("submit " + name, SUBMIT, id=rev)
        state("after " + name)
        ask("drop " + name, DROP, id=rev)
    state("after all drops")
    rev = draft()
    add("bad place only", [line(rev, 5000, "x")])
    ask("submit without comments", SUBMIT, id=rev)
    ask("drop without comments", DROP, id=rev)
    rev = draft()
    add("good", [line(rev, 5, "one line\n\n" + fence + mark % "a"), {"pullRequestReviewId": rev, "path": "fixture/draft.txt", "subjectType": "FILE", "body": "file" + mark % "d"}])
    ask("submit good", SUBMIT, id=rev)
    ask("submit good twice", SUBMIT, id=rev)
    state("after good")
    add("thread on a submitted review", [line(rev, 13, "late" + mark % "h")])
    state("after late")
    ask("submit late", SUBMIT, id=rev)
    ask("drop a submitted review", DROP, id=rev)
    ask("html", "query($id:ID!){node(id:$id){... on PullRequestReview{state body comments(first:5){nodes{bodyHTML state}}}}}", id=rev)
    state("at the end")



try:
    main()
except Exception as e:
    show("broken", repr(e))
text = "\n".join(log).replace(APP, "[token]")
print(text)
parts = [text[i:i + 60000] for i in range(0, len(text), 60000)]
call("POST", f"/repos/{REPO}/check-runs", {"name": "probe-log publish", "head_sha": SHA, "status": "completed", "conclusion": "neutral",
     "output": {"title": "log", "summary": parts[0], "text": parts[1] if len(parts) > 1 else ""}}, token=LOG)
