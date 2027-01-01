"""How the entries of a merge queue hang together while it moves. It reads queues of busy public repositories and changes nothing."""
import collections, json, os, time, urllib.error, urllib.request

API = "https://api.github.com"
REPO, SHA, TOKEN = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_SHA"], os.environ["LOG_TOKEN"]
REPOS = ["NixOS/nixpkgs", "home-assistant/core", "microsoft/vscode", "vercel/next.js", "grafana/grafana", "apache/datafusion", "elastic/kibana",
         "astral-sh/uv", "Homebrew/homebrew-core", "rust-lang/rust-clippy", "rust-lang/cargo", "bevyengine/bevy", "llvm/llvm-project",
         "zed-industries/zed", "pingcap/tidb", "apache/arrow-rs", "ray-project/ray", "sourcegraph/cody", "cockroachdb/cockroach", "MystenLabs/sui",
         "aptos-labs/aptos-core", "facebook/react-native", "stackabletech/operator-rs", "matrix-org/matrix-rust-sdk", "element-hq/element-web",
         "Azure/azure-sdk-for-net", "microsoft/playwright", "tokio-rs/tokio", "rust-lang/rust-analyzer", "rust-lang/miri", "leanprover/lean4",
         "dfinity/ic", "wasmerio/wasmer", "bytecodealliance/wasmtime", "MaterializeInc/materialize", "langchain-ai/langchain", "posthog/posthog",
         "getsentry/sentry", "hashicorp/vault", "WordPress/gutenberg", "flutter/flutter", "nrwl/nx", "trpc/trpc", "mui/material-ui"]


def call(method, path, body=None):
    req = urllib.request.Request(API + path, method=method, data=None if body is None else json.dumps(body).encode())
    req.add_header("Authorization", "Bearer " + TOKEN)
    req.add_header("Accept", "application/vnd.github+json")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


Q = """query($o:String!,$n:String!){repository(owner:$o,name:$n){defaultBranchRef{name target{oid}}
 mergeQueue{entries(first:100){totalCount nodes{position state baseCommit{oid} headCommit{oid parents(first:2){nodes{oid}}} pullRequest{number headRefOid state}}}}}}"""


def read(repo):
    o, n = repo.split("/")
    s, r = call("POST", "/graphql", {"query": Q, "variables": {"o": o, "n": n}})
    return ((r or {}).get("data") or {}).get("repository")


with_queue = [r for r in REPOS if (read(r) or {}).get("mergeQueue")]
seen, count, odd = {}, collections.Counter(), []
end, last = time.time() + 600, {}
while time.time() < end:
    for repo in with_queue:
        try:
            r = read(repo)
        except Exception as e:
            count["failed"] += 1
            continue
        if not r or not r.get("mergeQueue"):
            continue
        nodes = sorted(r["mergeQueue"]["entries"]["nodes"], key=lambda e: e["position"])
        if not nodes:
            count["empty"] += 1
            continue
        tip = r["defaultBranchRef"]["target"]["oid"]
        short = [(e["position"], e["state"], e["baseCommit"] and e["baseCommit"]["oid"][:7], e["headCommit"] and e["headCommit"]["oid"][:7],
                  e["pullRequest"] and (e["pullRequest"]["number"], e["pullRequest"]["headRefOid"][:7], e["pullRequest"]["state"])) for e in nodes]
        count["answers"] += 1
        if last.get(repo) != short:
            count["different answers"] += 1
        last[repo] = short
        why = []
        if [e["position"] for e in nodes] != list(range(1, len(nodes) + 1)):
            why.append("positions")
        made = [e for e in nodes if e["headCommit"]]
        if any(e["headCommit"] and not nodes[i - 1]["headCommit"] for i, e in enumerate(nodes) if i):
            why.append("commit after an entry without one")
        for i, e in enumerate(made):
            base = e["baseCommit"] and e["baseCommit"]["oid"]
            parents = [p["oid"] for p in e["headCommit"]["parents"]["nodes"]]
            if base not in parents:
                why.append(f"base of {e['position']} is no parent")
            if len(parents) == 2 and e["pullRequest"] and parents[1] != e["pullRequest"]["headRefOid"]:
                why.append(f"second parent of {e['position']} is not the head")
            count["two parents" if len(parents) == 2 else "one parent"] += 1
            if i and base != made[i - 1]["headCommit"]["oid"]:
                why.append(f"chain broken at {e['position']}" + (" base is the tip" if base == tip else ""))
            if i == 0 and base != tip:
                why.append("first does not stand on the tip" + (", tip is in the list" if tip in [x["headCommit"]["oid"] for x in made] else ""))
            now = tuple((x["pullRequest"]["number"], x["pullRequest"]["headRefOid"]) for x in made[:i + 1] if x["pullRequest"])
            was = seen.setdefault((repo, e["headCommit"]["oid"]), now)
            if was != now and now != was[len(was) - len(now):]:
                why.append(f"content of {e['position']} was {was}")
            elif was != now:
                count["same commit, front merged or gone"] += 1
        for w in {x.split(" at ")[0].split(" of ")[0] for x in why}:
            count[w] += 1
        if why:
            odd.append((repo, time.strftime("%H:%M:%S"), tip[:7], why, short[:12]))
    time.sleep(4)
text = json.dumps({"with a queue": with_queue, "count": count, "commits": len(seen)}, indent=1) + "\n" + "\n".join(json.dumps(x) for x in odd)
print(text)
parts = [text[i:i + 60000] for i in range(0, 120000, 60000)]
call("POST", f"/repos/{REPO}/check-runs", {"name": "probe-log chain", "head_sha": SHA, "status": "completed", "conclusion": "neutral",
     "output": {"title": "log", "summary": parts[0], "text": parts[1]}})
