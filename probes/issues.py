"""What GraphQL says about the issues that a pull request is linked with.

Of repositories that are not ours it prints counts and shapes only, no texts and no names.
"""
import json, os, urllib.error, urllib.request

LINKED = "query($repo:ID!,$number:Int!){node(id:$repo){... on Repository{databaseId pullRequest(number:$number){closingIssuesReferences(first:20){nodes{number repository{databaseId}}}}}}}"
ISSUE = "query($repo:ID!,$number:Int!){node(id:$repo){... on Repository{databaseId nameWithOwner issue(number:$number){number url title body state stateReason updatedAt}}}}"
SEARCH = "query($repo:ID!){rateLimit{cost remaining} node(id:$repo){... on Repository{pullRequests(states:MERGED,first:50,orderBy:{field:UPDATED_AT,direction:DESC}){nodes{number closingIssuesReferences(first:5){nodes{number repository{databaseId}}}}}}}}"


def call(path, body=None):
    req = urllib.request.Request("https://api.github.com" + path, data=None if body is None else json.dumps(body).encode())
    req.add_header("Authorization", "Bearer " + os.environ["TOKEN"])
    req.add_header("Accept", "application/vnd.github+json")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def ask(query, **v):
    return call("/graphql", {"query": query, "variables": v})


def shape(v):
    if isinstance(v, dict):
        return {k: shape(x) for k, x in v.items()}
    if isinstance(v, list):
        return [shape(x) for x in v[:2]]
    return type(v).__name__


s, repo = call("/repos/cli/cli")
node = repo["node_id"]
s, r = ask(SEARCH, repo=node)
print("search", s, r.get("errors"), r["data"]["rateLimit"])
prs = r["data"]["node"]["pullRequests"]["nodes"]
with_links = [p for p in prs if p["closingIssuesReferences"]["nodes"]]
print("merged pull requests", len(prs), "with links", len(with_links), "to another repository",
      sum(any(n and n["repository"]["databaseId"] != repo["id"] for n in p["closingIssuesReferences"]["nodes"]) for p in with_links))
pr = with_links[0]
s, r = ask(LINKED, repo=node, number=pr["number"])
print("linked", s, r.get("errors"), shape(r["data"]))
n = r["data"]["node"]["pullRequest"]["closingIssuesReferences"]["nodes"][0]["number"]
s, r = ask(ISSUE, repo=node, number=n)
x = r["data"]["node"]["issue"]
print("issue", s, r.get("errors"), shape(r["data"]), x["state"], x["stateReason"], x["updatedAt"], x["url"].endswith("/issues/%d" % n))
for name, number in (("number of a pull request", pr["number"]), ("number that is not there", 999999999)):
    s, r = ask(ISSUE, repo=node, number=number)
    print(name, s, [(e.get("type"), e.get("path")) for e in r.get("errors") or []], shape(r.get("data")))
# A title longer than what we expect, and how long a text can be.
s, r = ask("query($q:String!){search(query:$q,type:ISSUE,first:20){nodes{... on Issue{body stateReason state}}}}", q="repo:cli/cli is:issue is:closed reason:\"not planned\"")
print("not planned", s, r.get("errors"), {(y["state"], y["stateReason"]) for y in r["data"]["search"]["nodes"]})
