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


ACCOUNT = "{__typename login ... on User{databaseId} ... on Bot{databaseId}}"
SAID = f"fullDatabaseId url body createdAt:publishedAt written:createdAt lastEditedAt viewerDidAuthor author{ACCOUNT} editor{ACCOUNT}"
PAST = f"""number url title body isDraft state createdAt closedAt updatedAt baseRefName baseRefOid headRefOid additions deletions changedFiles
 author{ACCOUNT} headRepository{{databaseId}} labels(first:100){{nodes{{name}}}} mergeCommit{{oid message}} commits{{totalCount}}
 timelineItems(first:1,itemTypes:[READY_FOR_REVIEW_EVENT,CONVERT_TO_DRAFT_EVENT]){{nodes{{__typename ... on ReadyForReviewEvent{{createdAt}}}}}}
 files(first:100){{totalCount pageInfo{{hasNextPage endCursor}} nodes{{path additions deletions changeType}}}}
 reviews(first:50){{pageInfo{{hasNextPage endCursor}} nodes{{state submittedAt body author{ACCOUNT}}}}}
 comments(first:50){{pageInfo{{hasNextPage endCursor}} nodes{{{SAID}}}}}
 reviewThreads(first:50){{pageInfo{{hasNextPage endCursor}} nodes{{id isResolved isOutdated path line originalLine originalStartLine diffSide subjectType resolvedBy{{login databaseId}}
  comments(first:20){{pageInfo{{hasNextPage endCursor}} nodes{{state originalCommit{{oid}} {SAID}}}}}}}}}"""
LIST = f"query($repo:ID!,$first:Int!,$after:String){{rateLimit{{cost remaining limit resetAt nodeCount}} node(id:$repo){{... on Repository{{databaseId nameWithOwner pullRequests(states:[MERGED,CLOSED],first:$first,after:$after,orderBy:{{field:UPDATED_AT,direction:DESC}}){{pageInfo{{hasNextPage endCursor}} nodes{{{PAST}}}}}}}}}}}"


def page(token, repo, first, after=None):
    t = time.time()
    s, h, r = call(token, "POST", "/graphql", {"query": LIST, "variables": {"repo": repo, "first": first, "after": after}})
    errs = r.get("errors") if isinstance(r, dict) else r
    return s, round(time.time() - t, 1), errs, (r.get("data") or {}) if isinstance(r, dict) else {}


app = jwt()
s, h, repo = call(os.environ["LOG_TOKEN"], "GET", f"/repos/{REPO}")
s, h, inst = call(app, "GET", f"/repositories/{repo['id']}/installation")
s, h, t = call(app, "POST", f"/app/installations/{inst['id']}/access_tokens", {"repository_ids": [repo["id"]], "permissions": {"contents": "read", "pull_requests": "read", "metadata": "read"}})
read = t["token"]
s, h, lim = call(read, "GET", "/rate_limit")
show("rate_limit of an installation token", [s, lim["resources"].get("core"), lim["resources"].get("graphql")])

s, took, errs, d = page(read, repo["node_id"], 10)
show("our repository, App", [s, took, errs, d.get("rateLimit"), d.get("node")])

ours = os.environ["LOG_TOKEN"]
for name in ["cli/cli", "golang/go", "prometheus/prometheus", "grafana/grafana"]:
    s, h, other = call(ours, "GET", f"/repos/{name}")
    after, rows, seen = None, [], collections.Counter()
    for first in (10, 10, 25):
        s, took, errs, d = page(ours, other["node_id"], first, after)
        node = d.get("node")
        rows.append([first, s, took, errs, d.get("rateLimit")])
        if not node:
            continue
        conn = node["pullRequests"]
        after = conn["pageInfo"]["endCursor"]
        for p in conn["nodes"]:
            seen["pulls"] += 1
            seen[p["state"]] += 1
            seen["no author"] += p["author"] is None
            seen["merged without mergeCommit"] += p["state"] == "MERGED" and p["mergeCommit"] is None
            seen["no head repository"] += p["headRepository"] is None
            for k in ("files", "reviews", "comments", "reviewThreads"):
                seen[k] += len(p[k]["nodes"] or [])
                seen[k + " has more"] += p[k]["pageInfo"]["hasNextPage"]
                seen[k + " null"] += any(x is None for x in p[k]["nodes"] or [])
            seen["files null list"] += p["files"]["nodes"] is None
            seen["files count differs"] += p["files"]["totalCount"] != p["changedFiles"]
            for x in p["timelineItems"]["nodes"]:
                seen[x["__typename"]] += 1
            for x in p["files"]["nodes"] or []:
                seen["change " + x["changeType"]] += 1
            for x in p["reviews"]["nodes"]:
                seen["review " + x["state"]] += 1
                seen["review without time"] += x["submittedAt"] is None
            for x in p["reviewThreads"]["nodes"]:
                seen["side " + str(x["diffSide"]) + " " + x["subjectType"]] += 1
                seen["thread without originalLine"] += x["originalLine"] is None
                seen["thread has more"] += x["comments"]["pageInfo"]["hasNextPage"]
                for c in x["comments"]["nodes"]:
                    seen["comment without originalCommit"] += c["originalCommit"] is None
                    seen["comment without publishedAt"] += c["createdAt"] is None
                    seen["comment published later"] += c["createdAt"] != c["written"]
            for x in p["comments"]["nodes"]:
                seen["talk without publishedAt"] += x["createdAt"] is None
            low = p["body"] + "\n" + ((p["mergeCommit"] or {}).get("message") or "")
            seen["names a revert"] += p["title"].startswith("Revert ") or "This reverts commit" in low or "Reverts " in low
    show(name, [rows, seen])

text = "\n\n".join(log)
call(ours, "POST", f"/repos/{REPO}/check-runs", {"name": "probe-log past", "head_sha": SHA, "status": "completed", "conclusion": "neutral", "output": {"title": "past", "summary": text[:60000]}})
