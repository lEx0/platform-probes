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
rev = ask("draft", START, pr=p["id"], commit=head)["addPullRequestReview"]["pullRequestReview"]["id"]
ask("second draft", START, pr=p["id"], commit=head)
ask("empty draft submitted", SUBMIT, id=rev)
d = ask("state with an empty draft", STATE, repo=node, number=number)
left = d["node"]["pullRequest"]["reviews"]["nodes"]
if not left:
    rev = ask("draft again", START, pr=p["id"], commit=head)["addPullRequestReview"]["pullRequestReview"]["id"]

f = {"pullRequestReviewId": rev, "path": "fixture/draft.txt"}
mark = "\n\n<!-- probe {\"key\":\"%s\"} -->"
fence = "````suggestion\nchanged line 5\n\tand `code` @nobody-xyz\n````"
add("threads in one request", [
    {**f, "side": "RIGHT", "line": 5, "body": "one line\n\n" + fence + mark % "a"},
    {**f, "side": "RIGHT", "line": 5000, "body": "bad line" + mark % "b"},
    {**f, "side": "RIGHT", "startSide": "RIGHT", "startLine": 7, "line": 9, "body": "range\r\nwith trailing space  \n" + mark % "c"},
    {**f, "subjectType": "FILE", "body": "file" + mark % "d"},
    {**f, "path": "no/such.txt", "subjectType": "FILE", "body": "bad file" + mark % "e"},
    {**f, "path": "README.md", "subjectType": "FILE", "body": "unchanged file" + mark % "f"},
    {**f, "side": "RIGHT", "line": 6, "body": "double" + mark % "a"},
])
add("too long", [{**f, "side": "RIGHT", "line": 10, "body": "x" * 65537}, {**f, "side": "RIGHT", "line": 11, "body": "after the long one" + mark % "g"}])
add("empty body", [{**f, "side": "RIGHT", "line": 12, "body": ""}])
d = ask("state with a draft", STATE, repo=node, number=number)
threads = d["node"]["pullRequest"]["reviewThreads"]["nodes"]
double = [t for t in threads if t["comments"]["nodes"][0]["body"].startswith("double")]
if double:
    ask("delete a drafted comment", DROP_COMMENT, id=double[-1]["comments"]["nodes"][0]["id"])
ask("submit", SUBMIT, id=rev)
ask("submit twice", SUBMIT, id=rev)
add("thread on a submitted review", [{**f, "side": "RIGHT", "line": 13, "body": "late" + mark % "h"}])
ask("state after", STATE, repo=node, number=number)
s, r = call("GET", f"/repositories/{rid}/pulls/{number}/reviews?per_page=100")
show("reviews by REST", [s, [[x["id"], x["state"], x["body"], x["user"]["login"], x["commit_id"] == head] for x in r]])

s, c = call("POST", f"/repositories/{rid}/issues/{number}/comments", {"body": "card" + mark % "card"})
show("card", [s, c.get("id"), c.get("html_url"), c.get("body"), c.get("message"), (c.get("user") or {}).get("id"), (c.get("performed_via_github_app") or {}).get("id")])
if s == 201:
    s, r = call("PATCH", f"/repositories/{rid}/issues/comments/{c['id']}", {"body": "card 2" + mark % "card"})
    show("card edited", [s, r.get("body"), r.get("message")])
    s, r = call("GET", f"/repositories/{rid}/issues/comments/{c['id']}")
    show("card read", [s, r.get("body")])
    s, r = call("DELETE", f"/repositories/{rid}/issues/comments/{c['id']}")
    show("card deleted", [s, r])
    s, r = call("PATCH", f"/repositories/{rid}/issues/comments/{c['id']}", {"body": "card 3"})
    show("a deleted card edited", [s, r])

text = "\n".join(log).replace(APP, "[token]")
print(text)
parts = [text[i:i + 60000] for i in range(0, len(text), 60000)]
call("POST", f"/repos/{REPO}/check-runs", {"name": "probe-log publish", "head_sha": SHA, "status": "completed", "conclusion": "neutral",
     "output": {"title": "log", "summary": parts[0], "text": parts[1] if len(parts) > 1 else ""}}, token=LOG)
